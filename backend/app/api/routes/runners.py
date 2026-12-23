"""Remote machines (workers): registration, secrets, revocation."""
from __future__ import annotations

import contextlib

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...models import Agent, CommandDef, Runner, utcnow
from ...runners.hub import hub, new_secret
from ...services import versions
from .common import _log
from .schemas import RunnerIn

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


@router.get("/runners")
async def list_runners():
    online = hub.snapshot()
    async with session_scope() as db:
        rows = (await db.execute(sa.select(Runner).order_by(Runner.created_at))).scalars().all()
        counts = dict((await db.execute(
            sa.select(Agent.runner_id, sa.func.count()).where(Agent.runner_id.is_not(None))
            .group_by(Agent.runner_id))).all())
        command_counts = dict((await db.execute(
            sa.select(CommandDef.runner_id, sa.func.count())
            .where(CommandDef.runner_id.is_not(None))
            .group_by(CommandDef.runner_id))).all())
        out = []
        for row in rows:
            item = _runner_out(row, online)
            item["agents"] = counts.get(row.id, 0)
            item["commands"] = command_counts.get(row.id, 0)
            out.append(item)
        return out


@router.post("/runners")
async def create_runner(body: RunnerIn):
    secret, secret_hash, hint = new_secret()
    async with session_scope() as db:
        row = Runner(name=body.name.strip(), secret_hash=secret_hash, secret_hint=hint)
        db.add(row)
        _log(db, "runner.created", "runner", row.id, {"name": row.name})
        await db.flush()
        name = row.name
        runner_id = row.id
    return {
        "id": runner_id,
        "name": name,
        "secret": secret,        # shown ONLY now — we never store it in plain text anywhere
        "command": (f"./run-worker.sh --url http://<address-of-this-computer>:8080 "
                    f"--id {runner_id} --secret {secret}"),
    }


@router.patch("/runners/{runner_id}")
async def rename_runner(runner_id: str, body: RunnerIn):
    async with session_scope() as db:
        row = await db.get(Runner, runner_id)
        if row is None:
            raise HTTPException(404, "machine does not exist")
        row.name = body.name.strip()
        _log(db, "runner.renamed", "runner", runner_id)
        await db.flush()
        return _runner_out(row, hub.snapshot())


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
        await db.delete(row)
        _log(db, "runner.deleted", "runner", runner_id)
    return {"ok": True}
