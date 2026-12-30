"""Remote machines (workers): registration, secrets, revocation, engine installs."""
from __future__ import annotations

import asyncio
import contextlib
import logging

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query

from ...config import settings
from ...db import session_scope
from ...engines.registry import (
    INSTALL_MIN_WORKER_VERSION,
    INSTALL_TIMEOUT_DEFAULT,
    INSTALL_TIMEOUT_SLACK_S,
    check_version,
    install_methods,
    install_recipe,
    installable_names,
    resolve_install_spec,
    worker_supports_install,
)
from ...models import Agent, CommandDef, Runner, utcnow
from ...realtime import bus
from ...runners.hub import hub, new_secret
from ...runners.installs import install_jobs, trim_result
from ...services import versions
from ...services.marks import only_archived, with_marks
from .common import _log
from .schemas import EngineInstallIn, RunnerIn, RunnerPatchIn
from .tags import embed_many, embed_tags, filter_by_tags, purge_entity_tags, require_tag_ids, set_entity_tags

log = logging.getLogger("syqenza.runners")

# Background dispatch tasks of install jobs — referenced so the GC cannot drop one.
_install_tasks: set[asyncio.Task] = set()

router = APIRouter()


# --------------------------------------------------------------------------- #
#  Remote machines (workers)
# --------------------------------------------------------------------------- #
def _runner_out(row: Runner, online: dict) -> dict:
    live = online.get(row.id) or {}
    capabilities = live.get("capabilities") or row.capabilities or {}
    return {
        "id": row.id,
        "name": row.name,
        "host": capabilities.get("host") or row.host or "",
        "status": "revoked" if row.revoked_at else ("online" if live else "offline"),
        "online": bool(live),
        "busy": live.get("busy", 0),
        "max_concurrency": capabilities.get("max_concurrency") or row.max_concurrency or 1,
        "engines": capabilities.get("engines") or [],
        "platform": capabilities.get("platform", ""),
        "version": capabilities.get("version", ""),
        "scope": capabilities.get("scope", []),
        "last_seen": row.last_seen.isoformat() if row.last_seen else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "secret_hint": row.secret_hint,
    }


def _worker_command(runner_id: str, secret: str) -> str:
    return (f"./run-worker.sh --url http://<address-of-this-computer>:{settings.port} "
            f"--id {runner_id} --secret {secret}")


@router.get("/runners")
async def list_runners(tag_ids: list[str] | None = Query(default=None),
                       archived: bool | None = None):
    if not isinstance(tag_ids, list):
        tag_ids = None
    online = hub.snapshot()
    async with session_scope() as db:
        stmt = sa.select(Runner).order_by(Runner.created_at)
        if tag_ids is not None:
            stmt = await filter_by_tags(db, stmt, "machine", tag_ids)
        stmt = only_archived(stmt, "machine", archived)
        rows = (await db.execute(stmt)).scalars().all()
        counts = dict((await db.execute(
            sa.select(Agent.runner_id, sa.func.count()).where(Agent.runner_id.is_not(None))
            .group_by(Agent.runner_id))).all())
        command_counts = dict((await db.execute(
            sa.select(CommandDef.runner_id, sa.func.count())
            .where(CommandDef.runner_id.is_not(None))
            .group_by(CommandDef.runner_id))).all())
        tags_by_id = await embed_many(db, "machine", [row.id for row in rows])
        # The newest finished install per machine — one chip in the list says a
        # failure is worth opening the panel for.
        last_install = install_jobs.last_status()
        out = []
        for row in rows:
            item = _runner_out(row, online)
            item["agents"] = counts.get(row.id, 0)
            item["commands"] = command_counts.get(row.id, 0)
            item["tags"] = tags_by_id.get(row.id, [])
            item["install_last_status"] = last_install.get(row.id)
            out.append(item)
        return await with_marks(db, "machine", out)


@router.post("/runners")
async def create_runner(body: RunnerIn):
    secret, secret_hash, hint = new_secret()
    async with session_scope() as db:
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        row = Runner(name=body.name.strip(), secret_hash=secret_hash, secret_hint=hint)
        db.add(row)
        _log(db, "runner.created", "runner", row.id, {"name": row.name})
        await db.flush()
        if body.tag_ids is not None:
            await set_entity_tags(db, "machine", row.id, body.tag_ids)
        name = row.name
        runner_id = row.id
        out = {
            "id": runner_id,
            "name": name,
            "secret": secret,        # shown ONLY now — we never store it in plain text anywhere
            "command": _worker_command(runner_id, secret),
        }
        return await embed_tags(db, out, "machine", runner_id)


@router.get("/runners/{runner_id}")
async def get_runner(runner_id: str):
    """One machine in full: `_runner_out()` plus live engines, counts, tags,
    worker connection info and an install job in progress, if any."""
    snapshot = hub.snapshot()
    async with session_scope() as db:
        row = await db.get(Runner, runner_id)
        if row is None:
            raise HTTPException(404, "machine does not exist")
        live = snapshot.get(row.id) or {}
        out = _runner_out(row, snapshot)
        engines_live = bool(live)
        if not engines_live:
            # offline: fall back to what the worker reported on its last hello
            out["engines"] = (row.capabilities or {}).get("engines") or []
        out["engines_live"] = engines_live
        out["agents"] = (await db.execute(
            sa.select(sa.func.count()).where(Agent.runner_id == row.id))).scalar() or 0
        out["commands"] = (await db.execute(
            sa.select(sa.func.count()).where(CommandDef.runner_id == row.id))).scalar() or 0
        out = await embed_tags(db, out, "machine", row.id)
        caps = (live.get("capabilities") or row.capabilities or {})
        # An old worker does not send `allow_install` at all — missing key = false.
        out["worker"] = {"connected_at": live.get("connected_at"),
                         "allow_install": bool(caps.get("allow_install", False)),
                         # ...and an old one cannot run the resolved installer
                         # command at all, so say so instead of dispatching into
                         # an "unsupported install manager" failure.
                         "install_supported": worker_supports_install(caps.get("version") or "")}
        out["install_in_progress"] = _progress_out(install_jobs.progress_for(row.id))
        # The last finished job, so a failure is still readable after the panel
        # that showed it live was closed (or the backend restarted the view).
        out["install_last"] = _last_out(install_jobs.last_for(row.id))
        out["install_methods"] = install_methods()
        return out


@router.patch("/runners/{runner_id}")
async def rename_runner(runner_id: str, body: RunnerPatchIn):
    async with session_scope() as db:
        row = await db.get(Runner, runner_id)
        if row is None:
            raise HTTPException(404, "machine does not exist")
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        if body.name is not None:
            row.name = body.name.strip()
        if body.tag_ids is not None:
            await set_entity_tags(db, "machine", row.id, body.tag_ids)
        _log(db, "runner.renamed", "runner", runner_id)
        await db.flush()
        return await embed_tags(db, _runner_out(row, hub.snapshot()), "machine", row.id)


@router.post("/runners/{runner_id}/revoke")
async def revoke_runner(runner_id: str):
    """Revokes the client secret: the connection is dropped, the worker cannot return without a new one."""
    async with session_scope() as db:
        row = await db.get(Runner, runner_id)
        if row is None:
            raise HTTPException(404, "machine does not exist")
        row.revoked_at = utcnow()
        row.status = "revoked"
        row.secret_hash = "revoked:" + row.secret_hash[:16]
        _log(db, "runner.revoked", "runner", runner_id)
    conn = hub.get(runner_id)
    if conn is not None:
        with contextlib.suppress(Exception):
            await conn.ws.close(code=4403)
    return {"ok": True}


@router.post("/runners/{runner_id}/restore")
async def restore_runner(runner_id: str):
    """Lets a revoked machine back in, with its agents, commands and tags as they were.

    The old secret was destroyed on purpose (that is what revoking is for), so the machine
    gets a new one — shown once, in the answer, exactly like for a new machine."""
    secret, secret_hash, hint = new_secret()
    async with session_scope() as db:
        row = await db.get(Runner, runner_id)
        if row is None:
            raise HTTPException(404, "machine does not exist")
        if row.revoked_at is None:
            raise HTTPException(409, "this machine is not revoked")
        row.revoked_at = None
        row.status = "offline"
        row.secret_hash, row.secret_hint = secret_hash, hint
        _log(db, "runner.restored", "runner", runner_id)
        return {"id": row.id, "name": row.name, "secret": secret,
                "command": _worker_command(row.id, secret)}


# --------------------------------------------------------------------------- #
#  Remote engine installation (docs/worker-engines-api.md §2-3)
# --------------------------------------------------------------------------- #
def _progress_out(job) -> dict | None:
    """`install_in_progress` on the machine details — a compact snapshot."""
    if job is None:
        return None
    return {"job_id": job.job_id, "engines": list(job.engines), "started_at": job.started_at}


def _last_out(job) -> dict | None:
    """`install_last` on the machine details — the newest finished job."""
    return job.last_out() if job is not None else None


async def _run_install_job(runner_id: str, job_id: str) -> None:
    """One `engine_install` dispatch: worker progress → the job record + the
    global WS, the final result → the job's status.

    Both the record and the broadcast carry the *reason* on failure: the panel
    that closed, the list behind it and a later reopen all have to be able to say
    why the install did not work."""
    job = install_jobs.get(runner_id, job_id)
    if job is None or job.done:
        return
    # The worker executes what it is given: the resolved installer command, its
    # environment and the verify argv, all from the server-side allowlist
    # (WORKER_SPEC §1) — the worker never builds a command itself.
    payload = {
        "kind": "engine_install",
        "turn_id": job_id,
        "engines": job.specs or [
            resolve_install_spec(name, job.version) or {"name": name, "method": "",
                                                        "command": "", "verify": [], "dirs": []}
            for name in job.engines],
        "timeout_s": job.timeout_s,
    }

    async def on_event(event: dict) -> None:
        install_jobs.on_progress(job, event)
        with contextlib.suppress(Exception):       # a dead global socket is no error
            await bus.publish("global", {
                "kind": "runner.engine_install", "job_id": job_id, "runner_id": runner_id,
                "engine": event.get("engine"), "phase": event.get("phase"),
                "message": event.get("message") or "", "at": event.get("at") or job.started_at,
                "status": job.status})

    try:
        result = await hub.dispatch(runner_id, payload, on_event,
                                    job.timeout_s + INSTALL_TIMEOUT_SLACK_S)
    except TimeoutError:
        result = {"status": "timeout", "error": f"timeout exceeded "
                                                f"({int(job.timeout_s)} s)", "engines_out": []}
        status_out = "timeout"
    except RuntimeError as exc:                    # offline, dropped connection, ...
        result = {"status": "failed", "error": str(exc), "engines_out": []}
        status_out = "unknown_job"
    else:
        result = result if isinstance(result, dict) else {"result": result}
        worker_status = str(result.get("status") or "failed")
        status_out = worker_status if worker_status in (
            "succeeded", "partial", "failed", "refused", "cancelled", "timeout") else "failed"
        if status_out == "failed" and not result.get("error"):
            # The worker reported a failure without a reason — say what we know.
            result["error"] = "the worker reported a failure without a message"
    install_jobs.finish(job, result, status_out)
    log.info("engine install %s on %s -> %s%s", job_id, runner_id, status_out,
             f" ({job.error()})" if job.error() else "")
    with contextlib.suppress(Exception):
        await bus.publish("global", {
            "kind": "runner.engine_install", "job_id": job_id, "runner_id": runner_id,
            "status": status_out, "finished": True, "finished_at": job.finished_at,
            "error": job.error(), "result": trim_result(result)})


@router.post("/runners/{runner_id}/engines/install", status_code=202)
async def install_runners_engines(runner_id: str, body: EngineInstallIn):
    """Asks an online machine to install CLIs with the vendor's own installer
    script (allowlist only, resolved here — the worker runs what it is given)."""
    async with session_scope() as db:
        row = await db.get(Runner, runner_id)
        if row is None:
            raise HTTPException(404, "machine does not exist")
        requested = [str(name).strip() for name in body.engines]
        unknown = [name for name in dict.fromkeys(requested) if install_recipe(name) is None]
        if unknown:
            raise HTTPException(400, f"unknown engine(s): {', '.join(unknown)} "
                                     f"(installable: {', '.join(installable_names())})")
        if len(set(requested)) != len(requested):          # API spec: duplicates rejected
            raise HTTPException(400, f"duplicate engine(s): "
                                     f"{', '.join(n for n in dict.fromkeys(requested) if requested.count(n) > 1)}")
        try:
            version = check_version(body.version or "")
        except ValueError as exc:                          # it goes into a shell line
            raise HTTPException(400, str(exc)) from None
        conn = hub.get(runner_id)
        if conn is None:
            raise HTTPException(409, "machine is offline — start run-worker.sh on it")
        if not worker_supports_install(conn.capabilities.get("version") or ""):
            raise HTTPException(
                409, f"this machine runs worker {conn.capabilities.get('version') or '?'} — "
                     f"update it on that machine (git pull + restart run-worker.sh) to install "
                     f"engines from {INSTALL_MIN_WORKER_VERSION} on")
        if install_jobs.progress_for(runner_id) is not None:
            raise HTTPException(409, "an install job is already running on this machine")
        timeout_s = float(body.timeout_s if body.timeout_s is not None
                          else INSTALL_TIMEOUT_DEFAULT)
        specs = [resolve_install_spec(name, version) for name in requested]
        job = install_jobs.new(runner_id, requested, version or None, timeout_s,
                               specs=[spec for spec in specs if spec])
        _log(db, "runner.engine_install", "runner", runner_id,
             {"job_id": job.job_id, "engines": job.engines, "version": job.version,
              "timeout_s": job.timeout_s,
              "commands": [spec.get("command", "") for spec in job.specs]})
    task = asyncio.get_running_loop().create_task(_run_install_job(runner_id, job.job_id))
    _install_tasks.add(task)                    # keep a reference (the loop holds none)
    task.add_done_callback(_install_tasks.discard)
    return {"job_id": job.job_id, "runner_id": runner_id, "status": "dispatched",
            "engines": list(job.engines), "version": job.version, "timeout_s": job.timeout_s,
            "specs": [dict(spec) for spec in job.specs]}


@router.get("/runners/{runner_id}/engines/install/{job_id}")
async def get_runner_install_job(runner_id: str, job_id: str):
    """Polls an install job's progress and result (in-memory; 404 once it is
    forgotten — a restart or the ring pushing it out)."""
    job = install_jobs.get(runner_id, job_id)
    if job is None:
        raise HTTPException(404, "unknown install job")
    return job.out()


@router.delete("/runners/{runner_id}")
async def delete_runner(runner_id: str):
    async with session_scope() as db:
        row = await db.get(Runner, runner_id)
        if row is None:
            raise HTTPException(404, "machine does not exist")
        linked = (await db.execute(sa.select(Agent).where(Agent.runner_id == runner_id))
                  ).scalars().all()
        active = [agent for agent in linked if not agent.is_archived]
        if active:
            raise HTTPException(409, f"this machine has {len(active)} linked agent(s) — "
                                    f"reassign them locally first")
        # Commands have no archive — a dangling command_id would break a flow node,
        # so they block the deletion until they are reassigned.
        linked_commands = (await db.execute(
            sa.select(CommandDef).where(CommandDef.runner_id == runner_id))).scalars().all()
        if linked_commands:
            raise HTTPException(409, f"this machine has {len(linked_commands)} "
                                    f"command(s) assigned — reassign them first")
        # Archived agents do not block the cleanup — we detach them from the machine being deleted.
        for agent in linked:
            agent.runner_id = None
        await db.flush()
        for agent in linked:      # the detachment is a definition change — version it
            await versions.record_version(db, "agent", agent.id,
                                          await versions.agent_payload(db, agent),
                                          label="machine removed")
        await purge_entity_tags(db, "machine", runner_id)
        await db.delete(row)
        _log(db, "runner.deleted", "runner", runner_id)
    return {"ok": True}
