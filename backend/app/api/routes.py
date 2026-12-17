"""REST API of the application (FastAPI).

Deliberate decision: every endpoint opens its own database session (`async with session_scope()`)
instead of injecting it via `Depends`. Reasons:
  * `session_scope` commits on exit and rolls back on an exception — fewer places to get wrong;
  * no dependency-resolution issues in routes with path parameters;
  * it is obvious exactly which transaction performs the write.
"""
import asyncio
import contextlib
from datetime import UTC
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import session_scope
from ..engines.registry import discover, engine_names, presets
from ..flows.engine import supervisor
from ..flows.templates import build_context, referenced_nodes, render
from ..models import (Agent, AgentEnvSet, Approval, AuditLog, ChatSession, EnvSet, EnvVar,
                      Flow, FlowRun, NodeRun, Project, Runner, RunEvent, Turn, utcnow)
from ..realtime import bus
from ..runner import runner
from ..runners.hub import hub, new_secret
from ..services import worktrees
from ..services import approvals as approvals_svc
from ..services.envs import agent_env_summary
from ..services.secretbox import encrypt, preview

router = APIRouter(prefix="/api")


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
def _rows(obj: Any, fields: list[str] | None = None) -> dict:
    keys = fields or [c.name for c in obj.__table__.columns]
    out = {}
    for key in keys:
        value = getattr(obj, key, None)
        if hasattr(value, "isoformat"):
            value = value.isoformat()
        out[key] = value
    return out


def _log(db: AsyncSession, action: str, entity: str, entity_id: str,
         meta: dict | None = None) -> None:
    db.add(AuditLog(action=action, entity=entity, entity_id=entity_id, meta=meta or {}))


def _slugify(text: str) -> str:
    import re
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:50] or "agent"


# --------------------------------------------------------------------------- #
#  Input schemas
# --------------------------------------------------------------------------- #
class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    root_path: str = Field(min_length=1)
    description: str = ""


class AgentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    emoji: str = "🤖"
    color: str = "#6366f1"
    engine: str = "claude"
    model: str = ""
    system_prompt: str = ""
    skill_prompt: str = ""
    project_id: str | None = None
    working_dir: str = ""
    permission_preset: str = "safe-edit"
    isolate_worktree: bool = True
    max_turns: int = Field(default=40, ge=0, le=10000)   # 0 = unlimited
    max_budget_usd: float | None = None
    turn_timeout_s: int = 1800
    concurrency_limit: int = 1
    engine_opts: dict = Field(default_factory=dict)
    env_set_ids: list[str] = Field(default_factory=list)
    runner_id: str | None = None      # NULL = the local machine
    approval_bridge: bool = False     # ask a human to approve tool calls (Claude + MCP)


class ApprovalIn(BaseModel):
    tool_name: str = Field(min_length=1, max_length=120)
    tool_input: dict = Field(default_factory=dict)
    reason: str = ""


class MergeIn(BaseModel):
    message: str = ""
    squash: bool = False


class ToolDecisionIn(BaseModel):
    decision: str = Field(pattern="^(allow|deny)$")
    note: str = ""
    remember: bool = False


class RunnerIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = ""


class EnvSetIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = ""


class EnvVarIn(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    value: str = ""
    is_secret: bool = True


class SessionIn(BaseModel):
    agent_id: str
    title: str = "New chat"
    isolate_worktree: bool | None = None
    working_dir: str = ""


class TurnIn(BaseModel):
    prompt: str = Field(min_length=1)


class FlowIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    project_id: str | None = None
    nodes: list[dict] = Field(default_factory=list)
    edges: list[dict] = Field(default_factory=list)


class FlowRunIn(BaseModel):
    inputs: dict = Field(default_factory=dict)
    isolate: bool = True


class DecisionIn(BaseModel):
    decision: str = "approved"
    note: str = ""


# --------------------------------------------------------------------------- #
#  System
# --------------------------------------------------------------------------- #
@router.get("/fs/browse")
async def browse_dirs(path: str = "", show_hidden: bool = False):
    """Directory browser for picking an agent working directory.

    Returns directories (not files) sorted alphabetically, with a flag telling whether
    they are a git repository — then worktree isolation simply works.
    """
    home = Path.home()
    raw = (path or "").strip()
    target = Path(raw).expanduser() if raw else home
    if not target.is_absolute():
        target = (home / target)
    try:
        target = target.resolve()
    except OSError as exc:
        raise HTTPException(400, f"invalid path: {exc}") from exc
    if not target.exists():
        raise HTTPException(404, f"directory does not exist: {target}")
    if not target.is_dir():
        raise HTTPException(400, f"this is not a directory: {target}")

    entries = []
    try:
        for child in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if child.name.startswith(".") and not show_hidden:
                continue
            if not child.is_dir() or child.is_symlink() and not child.exists():
                continue
            if child.name == "node_modules":     # noise, never a working directory
                continue
            entries.append({"name": child.name, "path": str(child),
                            "is_git": (child / ".git").exists()})
    except PermissionError as exc:
        raise HTTPException(403, f"no access to {target}") from exc

    parent = str(target.parent) if target.parent != target else None
    return {
        "path": str(target),
        "parent": parent,
        "home": str(home),
        "shortcuts": [
            {"label": "Home directory", "path": str(home)},
            {"label": "Application repository", "path": str(Path(__file__).resolve().parents[3])},
            {"label": "Data directory", "path": str(settings.data_dir)},
        ],
        "is_git": (target / ".git").exists(),
        "writable": _is_writable(target),
        "entries": entries,
    }


def _is_writable(path: Path) -> bool:
    import os
    return os.access(path, os.W_OK)


@router.get("/system")
async def system_info():
    return {
        "app": "Agent Orchestrator",
        "version": "0.1.0",
        "database": settings.database_url.split("@")[-1],
        "is_sqlite": settings.is_sqlite,
        "data_dir": str(settings.data_dir),
        "max_concurrent_turns": settings.max_concurrent_turns,
        "allow_yolo": settings.allow_yolo,
        "engines": engine_names(),
        "presets": presets(),
        "auth_required": bool(settings.auth_token),
    }


@router.get("/system/engines")
async def system_engines():
    return {"engines": [s.__dict__ for s in await discover()]}


@router.get("/system/audit")
async def system_audit(limit: int = 100):
    async with session_scope() as db:
        rows = (await db.execute(sa.select(AuditLog)
                                 .order_by(AuditLog.id.desc()).limit(limit))).scalars().all()
        return [_rows(r) for r in rows]


# --------------------------------------------------------------------------- #
#  Projects
# --------------------------------------------------------------------------- #
@router.get("/projects")
async def list_projects():
    async with session_scope() as db:
        rows = (await db.execute(sa.select(Project).order_by(Project.created_at))).scalars().all()
        out = []
        for project in rows:
            item = _rows(project)
            item["is_git"] = await worktrees.is_git_repo(project.root_path)
            item["exists"] = Path(project.root_path).is_dir()
            out.append(item)
        return out


@router.post("/projects")
async def create_project(body: ProjectIn):
    path = Path(body.root_path).expanduser()
    async with session_scope() as db:
        project = Project(name=body.name, root_path=str(path.resolve()),
                          description=body.description)
        db.add(project)
        _log(db, "project.created", "project", project.id, {"path": str(path)})
        await db.flush()
        item = _rows(project)
    item["is_git"] = await worktrees.is_git_repo(item["root_path"])
    item["exists"] = Path(item["root_path"]).is_dir()
    return item


@router.delete("/projects/{project_id}")
async def delete_project(project_id: str):
    async with session_scope() as db:
        project = await db.get(Project, project_id)
        if not project:
            raise HTTPException(404, "project does not exist")
        await db.delete(project)
        return {"ok": True}


# --------------------------------------------------------------------------- #
#  Agents
# --------------------------------------------------------------------------- #
@router.get("/agents")
async def list_agents():
    async with session_scope() as db:
        agents = (await db.execute(sa.select(Agent).order_by(Agent.created_at))).scalars().all()
        counts = dict((await db.execute(
            sa.select(ChatSession.agent_id, sa.func.count())
            .group_by(ChatSession.agent_id))).all())
        by_agent: dict[str, list[dict]] = {}
        rows = (await db.execute(
            sa.select(AgentEnvSet.agent_id, EnvSet.id, EnvSet.name, AgentEnvSet.position)
            .join(EnvSet, EnvSet.id == AgentEnvSet.env_set_id)
            .order_by(AgentEnvSet.position))).all()
        for agent_id, env_id, name, position in rows:
            by_agent.setdefault(agent_id, []).append(
                {"id": env_id, "name": name, "position": position})
        out = []
        for agent in agents:
            item = _rows(agent)
            item["sessions"] = counts.get(agent.id, 0)
            item["env_sets"] = by_agent.get(agent.id, [])
            out.append(item)
        return out


@router.post("/agents")
async def create_agent(body: AgentIn):
    if body.engine not in engine_names():
        raise HTTPException(400, f"nieznany silnik: {body.engine}")
    async with session_scope() as db:
        slug = _slugify(body.name)
        taken = (await db.execute(sa.select(Agent).where(Agent.slug == slug))).scalars().first()
        if taken:
            slug = f"{slug}-{int(utcnow().timestamp()) % 10000}"
        payload = body.model_dump()
        env_ids = payload.pop("env_set_ids", [])
        if payload.get("runner_id") and await db.get(Runner, payload["runner_id"]) is None:
            raise HTTPException(400, "the selected machine does not exist")
        agent = Agent(**payload, slug=slug)
        db.add(agent)
        await db.flush()
        await _apply_env_sets(db, agent.id, env_ids)
        _log(db, "agent.created", "agent", agent.id, {"engine": agent.engine})
        await db.flush()
        return _rows(agent)


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: str):
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        item = _rows(agent)
        item["env_sets"] = await agent_env_summary(db, agent.id)
        return item


@router.patch("/agents/{agent_id}")
async def update_agent(agent_id: str, body: AgentIn):
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        payload = body.model_dump()
        env_ids = payload.pop("env_set_ids", None)
        if payload.get("runner_id") and await db.get(Runner, payload["runner_id"]) is None:
            raise HTTPException(400, "the selected machine does not exist")
        for key, value in payload.items():
            setattr(agent, key, value)
        if env_ids is not None:
            await _apply_env_sets(db, agent.id, env_ids)
        _log(db, "agent.updated", "agent", agent.id)
        await db.flush()
        return _rows(agent)


@router.delete("/agents/{agent_id}")
async def archive_agent(agent_id: str):
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        agent.is_archived = True
        _log(db, "agent.archived", "agent", agent.id)
        return {"ok": True}


@router.post("/agents/{agent_id}/smoke")
async def smoke_test(agent_id: str):
    """Smoke test: a single turn checking whether the CLI answers at all."""
    async with session_scope() as db:
        agent = await db.get(Agent, agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        session = ChatSession(agent_id=agent.id, project_id=agent.project_id,
                              title="smoke-test", isolate_worktree=False,
                              working_dir=agent.working_dir or "")
        db.add(session)
        await db.flush()
        turn = Turn(session_id=session.id, seq=1, status="queued",
                    prompt="Answer in one sentence: what is your version and model? "
                           "Do not change any files.")
        db.add(turn)
        await db.flush()
        ids = (session.id, turn.id)
    await runner.enqueue_turn(ids[1], priority=10)
    return {"session_id": ids[0], "turn_id": ids[1]}


async def _apply_env_sets(db: AsyncSession, agent_id: str, env_ids: list[str]) -> None:
    """Sets the attached env sets (order = order in the list)."""
    await db.execute(sa.delete(AgentEnvSet).where(AgentEnvSet.agent_id == agent_id))
    for position, env_id in enumerate(env_ids):
        if not env_id:
            continue
        if await db.get(EnvSet, env_id) is None:
            continue
        db.add(AgentEnvSet(agent_id=agent_id, env_set_id=env_id, position=position))


# --------------------------------------------------------------------------- #
#  Approvals of individual tool calls (MCP bridge)
# --------------------------------------------------------------------------- #
def _approval_out(row: Approval) -> dict:
    return {"id": row.id, "turn_id": row.turn_id, "tool_name": row.tool_name,
            "tool_input": row.tool_input, "status": row.status, "note": row.note,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "decided_at": row.decided_at.isoformat() if row.decided_at else None}


@router.post("/turns/{turn_id}/approvals")
async def create_approval(turn_id: str, body: ApprovalIn):
    """Called by the MCP bridge during a turn. May answer immediately (a rule matched)."""
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        session = await db.get(ChatSession, turn.session_id)
        rule = (await approvals_svc.rule_for(db, turn.session_id, body.tool_name)
                if session else None)
        row = Approval(turn_id=turn_id, tool_name=body.tool_name,
                       tool_input=body.tool_input, status="pending",
                       note=body.reason)
        db.add(row)
        await db.flush()
        if rule:
            row.status = "approved" if rule == "allow" else "denied"
            row.note = f"{rule} automatically (session rule)"
            row.decided_at = utcnow()
        _log(db, "approval.requested", "turn", turn_id,
             {"tool": body.tool_name, "auto": bool(rule)})
        payload = _approval_out(row)
    if not rule:
        await bus.publish(f"turn:{turn_id}", {
            "kind": "approval.requested", "approval": payload})
        await bus.publish("global", {"kind": "approval.requested", "turn_id": turn_id,
                                     "approval": payload})
    return payload


@router.get("/approvals/{approval_id}")
async def get_approval(approval_id: str):
    async with session_scope() as db:
        row = await db.get(Approval, approval_id)
        if row is None:
            raise HTTPException(404, "approval request does not exist")
        return _approval_out(row)


@router.get("/approvals/{approval_id}/wait")
async def wait_approval(approval_id: str, timeout: float = 25):
    """Long-poll for the MCP bridge — returns once a human makes a decision."""
    deadline = asyncio.get_running_loop().time() + max(1.0, min(timeout, 60))
    while True:
        async with session_scope() as db:
            row = await db.get(Approval, approval_id)
            if row is None:
                raise HTTPException(404, "approval request does not exist")
            if row.status != "pending":
                return _approval_out(row)
            if row.created_at is not None:
                age = (utcnow() - row.created_at.replace(tzinfo=UTC)).total_seconds()
                if age > settings.approval_timeout_s:
                    row.status = "expired"
                    row.note = "expired without a decision"
                    row.decided_at = utcnow()
                    await db.flush()
                    payload = _approval_out(row)
                    return payload
        if asyncio.get_running_loop().time() > deadline:
            async with session_scope() as db:
                row = await db.get(Approval, approval_id)
                return _approval_out(row) if row else {"status": "pending"}
        await asyncio.sleep(0.4)


@router.post("/approvals/{approval_id}/decide")
async def decide_approval(approval_id: str, body: ToolDecisionIn):
    async with session_scope() as db:
        row = await db.get(Approval, approval_id)
        if row is None:
            raise HTTPException(404, "approval request does not exist")
        if row.status != "pending":
            return _approval_out(row)
        row.status = "approved" if body.decision == "allow" else "denied"
        row.note = body.note
        row.decided_at = utcnow()
        if body.remember and row.turn_id:
            turn = await db.get(Turn, row.turn_id)
            if turn is not None:
                await approvals_svc.remember(db, turn.session_id, row.tool_name,
                                             body.decision)
        _log(db, f"approval.{row.status}", "approval", row.id, {"tool": row.tool_name})
        payload = _approval_out(row)
    await bus.publish(f"turn:{payload['turn_id']}", {
        "kind": "approval.decided", "approval": payload})
    await bus.publish("global", {"kind": "approval.decided", "approval": payload})
    return payload


@router.get("/approvals")
async def list_approvals(turn_id: str | None = None, status: str | None = None,
                         limit: int = 50):
    async with session_scope() as db:
        query = sa.select(Approval).order_by(Approval.created_at.desc()).limit(limit)
        if turn_id:
            query = query.where(Approval.turn_id == turn_id)
        if status:
            query = query.where(Approval.status == status)
        rows = (await db.execute(query)).scalars().all()
        return [_approval_out(r) for r in rows]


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
        out = []
        for row in rows:
            item = _runner_out(row, online)
            item["agents"] = counts.get(row.id, 0)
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
        # Archived agents do not block the cleanup — we detach them from the machine being deleted.
        for agent in linked:
            agent.runner_id = None
        await db.delete(row)
        _log(db, "runner.deleted", "runner", runner_id)
    return {"ok": True}


# --------------------------------------------------------------------------- #
#  Environment variable library
# --------------------------------------------------------------------------- #
RESERVED_PREFIXES = ("ORCH_",)


def _is_reserved(key: str) -> bool:
    return key.startswith(RESERVED_PREFIXES) or key in {
        "APP_TOKEN", "DATABASE_URL", "DATA_DIR", "APP_HOST", "APP_PORT",
        "ALLOW_YOLO", "DEMO_ENGINE"}


def _var_out(var: EnvVar) -> dict:
    out = {"id": var.id, "key": var.key, "is_secret": var.is_secret,
           "reserved": _is_reserved(var.key),
           "preview": var.preview, "updated_at": var.updated_at.isoformat()
           if var.updated_at else None}
    if not var.is_secret:
        from ..services.secretbox import decrypt as _dec
        try:
            out["value"] = _dec(var.value_enc)
        except ValueError:
            out["value"] = ""
    return out


@router.get("/env-sets")
async def list_env_sets():
    async with session_scope() as db:
        sets = (await db.execute(sa.select(EnvSet).order_by(EnvSet.name))).scalars().all()
        out = []
        for env_set in sets:
            variables = (await db.execute(
                sa.select(EnvVar).where(EnvVar.env_set_id == env_set.id)
                .order_by(EnvVar.key))).scalars().all()
            used = (await db.execute(
                sa.select(sa.func.count()).select_from(AgentEnvSet)
                .where(AgentEnvSet.env_set_id == env_set.id))).scalar_one()
            item = _rows(env_set)
            item["vars"] = [_var_out(v) for v in variables]
            item["agents"] = used
            out.append(item)
        return out


@router.post("/env-sets")
async def create_env_set(body: EnvSetIn):
    async with session_scope() as db:
        exists = (await db.execute(sa.select(EnvSet).where(EnvSet.name == body.name))).scalars().first()
        if exists:
            raise HTTPException(409, "a set with this name already exists")
        env_set = EnvSet(name=body.name.strip(), description=body.description)
        db.add(env_set)
        _log(db, "env_set.created", "env_set", env_set.id, {"name": env_set.name})
        await db.flush()
        return _rows(env_set)


@router.patch("/env-sets/{set_id}")
async def update_env_set(set_id: str, body: EnvSetIn):
    async with session_scope() as db:
        env_set = await db.get(EnvSet, set_id)
        if not env_set:
            raise HTTPException(404, "the set does not exist")
        env_set.name = body.name.strip()
        env_set.description = body.description
        _log(db, "env_set.updated", "env_set", env_set.id)
        await db.flush()
        return _rows(env_set)


@router.delete("/env-sets/{set_id}")
async def delete_env_set(set_id: str):
    async with session_scope() as db:
        env_set = await db.get(EnvSet, set_id)
        if not env_set:
            raise HTTPException(404, "the set does not exist")
        await db.execute(sa.delete(AgentEnvSet).where(AgentEnvSet.env_set_id == set_id))
        await db.delete(env_set)
        _log(db, "env_set.deleted", "env_set", set_id)
        return {"ok": True}


@router.post("/env-sets/{set_id}/vars")
async def upsert_env_var(set_id: str, body: EnvVarIn):
    """Adds or overrides a variable (the key is unique within a set)."""
    import re
    key = body.key.strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
        raise HTTPException(400, "a variable name may contain only letters, digits and _")
    async with session_scope() as db:
        env_set = await db.get(EnvSet, set_id)
        if not env_set:
            raise HTTPException(404, "the set does not exist")
        var = (await db.execute(sa.select(EnvVar).where(
            EnvVar.env_set_id == set_id, EnvVar.key == key))).scalars().first()
        value = body.value
        if value == "" and var is not None:
            value = None  # empty field = keep the current value (it cannot be read back)
        if var is None:
            if not value:
                raise HTTPException(400, "provide a value")
            var = EnvVar(env_set_id=set_id, key=key)
            db.add(var)
        if value is not None:
            var.value_enc = encrypt(value)
            var.preview = preview(value)
        var.is_secret = body.is_secret
        _log(db, "env_var.saved", "env_set", set_id, {"key": key})
        await db.flush()
        return _var_out(var)


@router.delete("/env-vars/{var_id}")
async def delete_env_var(var_id: str):
    async with session_scope() as db:
        var = await db.get(EnvVar, var_id)
        if not var:
            raise HTTPException(404, "variable does not exist")
        await db.delete(var)
        _log(db, "env_var.deleted", "env_var", var_id, {"key": var.key})
        return {"ok": True}


# --------------------------------------------------------------------------- #
#  Sessions and turns
# --------------------------------------------------------------------------- #
@router.get("/sessions")
async def list_sessions(agent_id: str | None = None, limit: int = 100,
                        origin: str = "chat"):
    async with session_scope() as db:
        stmt = sa.select(ChatSession).order_by(ChatSession.updated_at.desc()).limit(limit)
        if origin and origin != "all":
            stmt = stmt.where(ChatSession.origin == origin)
        if agent_id:
            stmt = stmt.where(ChatSession.agent_id == agent_id)
        rows = (await db.execute(stmt)).scalars().all()
        return [_rows(s) for s in rows]


@router.post("/sessions")
async def create_session(body: SessionIn):
    async with session_scope() as db:
        agent = await db.get(Agent, body.agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        isolate = agent.isolate_worktree if body.isolate_worktree is None else body.isolate_worktree
        session = ChatSession(agent_id=agent.id, project_id=agent.project_id,
                              title=body.title, isolate_worktree=isolate,
                              working_dir=body.working_dir or agent.working_dir or "")
        db.add(session)
        _log(db, "session.created", "session", session.id, {"agent": agent.name})
        await db.flush()
        return _rows(session)


@router.get("/sessions/{session_id}")
async def get_session(session_id: str):
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        agent = await db.get(Agent, session.agent_id)
        turns = (await db.execute(sa.select(Turn).where(Turn.session_id == session_id)
                                  .order_by(Turn.seq))).scalars().all()
        return {
            "session": _rows(session),
            "agent": _rows(agent) if agent else None,
            "turns": [_rows(t) for t in turns],
        }


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str):
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        await db.delete(session)
        return {"ok": True}


@router.post("/sessions/{session_id}/turns")
async def create_turn(session_id: str, body: TurnIn):
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        running = (await db.execute(sa.select(Turn).where(
            Turn.session_id == session_id,
            Turn.status.in_(("queued", "running", "waiting_approval"))))).scalars().all()
        if running:
            raise HTTPException(409, "this session already has a running turn — wait or cancel it")
        last = (await db.execute(sa.select(Turn.seq).where(Turn.session_id == session_id)
                                 .order_by(Turn.seq.desc()).limit(1))).scalar()
        turn = Turn(session_id=session_id, seq=(last or 0) + 1, prompt=body.prompt,
                    status="queued", working_dir=session.working_dir)
        db.add(turn)
        await db.flush()
        turn_row = _rows(turn)
    await runner.enqueue_turn(turn_row["id"])
    await bus.publish("global", {"kind": "turn.queued", "turn_id": turn_row["id"],
                                 "session_id": session_id})
    return turn_row


@router.get("/turns/{turn_id}")
async def get_turn(turn_id: str):
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if not turn:
            raise HTTPException(404, "turn does not exist")
        return _rows(turn)


@router.get("/turns/{turn_id}/events")
async def get_events(turn_id: str, since: int = 0, limit: int = 5000):
    async with session_scope() as db:
        rows = (await db.execute(sa.select(RunEvent)
                                 .where(RunEvent.turn_id == turn_id, RunEvent.seq > since)
                                 .order_by(RunEvent.seq).limit(limit))).scalars().all()
        return [_rows(e) for e in rows]


@router.post("/turns/{turn_id}/retry")
async def retry_turn(turn_id: str):
    """Retries a turn (e.g. after the connection to a remote machine dropped)."""
    async with session_scope() as s:
        turn = await s.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        if turn.status in ("queued", "running", "waiting"):
            raise HTTPException(409, "the turn is already running")
        turn.status = "queued"
        turn.error = ""
        turn.started_at = None
        turn.finished_at = None
        _log(s, "turn.retry", "turn", turn_id)
    await runner.enqueue_turn(turn_id)
    return {"ok": True, "turn_id": turn_id}


@router.post("/turns/{turn_id}/merge")
async def merge_turn(turn_id: str, body: MergeIn | None = None):
    """Merges the worktree branch of this turn into the project repository."""
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        branch = turn.worktree_branch
        base_root = (turn.output or {}).get("base_root")
        if not branch or branch == "(detached)":
            raise HTTPException(400, "this turn has no branch to merge "
                                    "(work without isolation, a remote machine, or no worktree was created)")
        if not base_root:
            session = await db.get(ChatSession, turn.session_id)
            project = await db.get(Project, session.project_id) if session and \
                session.project_id else None
            base_root = project.root_path if project else ""
        if not base_root:
            raise HTTPException(400, "cannot tell which repository to merge into")
        payload = body or MergeIn()
        worktree_path = turn.worktree_path
    message = payload.message or f"Orchestrator: changes from turn {turn_id[:8]}"
    committed = None
    if worktree_path and Path(worktree_path).is_dir():
        # The agent usually leaves changes uncommitted — save them on the branch first.
        committed = await worktrees.commit_all(worktree_path, message)
    try:
        output = await worktrees.merge_branch(base_root, branch, message,
                                              squash=payload.squash)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    async with session_scope() as db:
        _log(db, "turn.merged", "turn", turn_id, {"branch": branch, "commit": committed})
    return {"ok": True, "branch": branch, "repo": base_root, "commit": committed,
            "output": output[:2000]}


@router.post("/turns/{turn_id}/cancel")
async def cancel_turn(turn_id: str):
    live = await runner.request_cancel(turn_id)
    return {"ok": True, "signalled_process": live}


@router.get("/turns/{turn_id}/diff")
async def turn_diff(turn_id: str):
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if not turn:
            raise HTTPException(404, "turn does not exist")
        patch = ""
        if turn.diff_patch_path and Path(turn.diff_patch_path).exists():
            patch = Path(turn.diff_patch_path).read_text(encoding="utf-8", errors="replace")
        return {"stat": turn.diff_stat, "patch": patch,
                "worktree": turn.worktree_path, "log": turn.log_path}


@router.get("/turns/{turn_id}/log")
async def turn_log(turn_id: str):
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if not turn or not turn.log_path or not Path(turn.log_path).exists():
            raise HTTPException(404, "no log found")
        text = Path(turn.log_path).read_text(encoding="utf-8", errors="replace")
        return {"path": turn.log_path, "content": text[-200_000:]}


# --------------------------------------------------------------------------- #
#  Zatwierdzenia (human-in-the-loop)
# --------------------------------------------------------------------------- #
@router.get("/approvals")
async def list_approvals(status: str = "pending"):
    async with session_scope() as db:
        rows = (await db.execute(sa.select(Approval).where(Approval.status == status)
                                 .order_by(Approval.created_at.desc()).limit(50))).scalars().all()
        return [_rows(a) for a in rows]


@router.post("/approvals/{approval_id}")
async def decide_approval(approval_id: str, body: ToolDecisionIn):
    async with session_scope() as db:
        approval = await db.get(Approval, approval_id)
        if not approval:
            raise HTTPException(404, "no approval request found")
        approval.status = "approved" if body.decision == "approved" else "denied"
        approval.note = body.note
        approval.decided_at = utcnow()
        _log(db, f"approval.{approval.status}", "approval", approval.id,
             {"tool": approval.tool_name})
        await db.flush()
        row = _rows(approval)
    await bus.publish("global", {"kind": "approval.decided", "approval_id": row["id"],
                                 "status": row["status"]})
    return row


# --------------------------------------------------------------------------- #
#  Flow
# --------------------------------------------------------------------------- #
def _graph(nodes: list[dict], edges: list[dict]) -> dict:
    clean_nodes = []
    for node in nodes:
        key = (node.get("key") or "").strip()
        if not key:
            continue
        clean_nodes.append({
            "key": key,
            "kind": node.get("kind", "agent"),
            "label": node.get("label") or key,
            "agent_id": node.get("agent_id"),
            "prompt": node.get("prompt", ""),
            "command": node.get("command", ""),
            "message": node.get("message", ""),
            "output_schema": node.get("output_schema"),
            "timeout_s": node.get("timeout_s"),
            "position": node.get("position") or {"x": 0, "y": 0},
        })
    keys = {n["key"] for n in clean_nodes}
    clean_edges = []
    for edge in edges:
        src = edge.get("from") or edge.get("source")
        dst = edge.get("to") or edge.get("target")
        if src in keys and dst in keys and src != dst:
            clean_edges.append({"from": src, "to": dst,
                                "condition": (edge.get("condition") or "always").strip()})
    return {"nodes": clean_nodes, "edges": clean_edges}


@router.get("/flows")
async def list_flows():
    async with session_scope() as db:
        rows = (await db.execute(sa.select(Flow).order_by(Flow.created_at))).scalars().all()
        return [_rows(f) for f in rows]


@router.post("/flows")
async def create_flow(body: FlowIn):
    async with session_scope() as db:
        flow = Flow(name=body.name, description=body.description, project_id=body.project_id,
                    graph=_graph(body.nodes, body.edges))
        db.add(flow)
        _log(db, "flow.created", "flow", flow.id, {"name": body.name})
        await db.flush()
        return _rows(flow)


@router.get("/flows/{flow_id}")
async def get_flow(flow_id: str):
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        return _rows(flow)


@router.patch("/flows/{flow_id}")
async def update_flow(flow_id: str, body: FlowIn):
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        flow.name = body.name
        flow.description = body.description
        flow.project_id = body.project_id
        flow.graph = _graph(body.nodes, body.edges)
        _log(db, "flow.updated", "flow", flow.id)
        await db.flush()
        return _rows(flow)


@router.delete("/flows/{flow_id}")
async def delete_flow(flow_id: str):
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        await db.delete(flow)
        return {"ok": True}


@router.post("/flows/{flow_id}/validate")
async def validate_flow(flow_id: str):
    """Graph consistency: cycles, missing agent, empty prompts, template typos."""
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        graph = flow.graph or {}
        nodes = {n["key"]: n for n in graph.get("nodes", [])}
        edges = graph.get("edges", [])
        problems: list[str] = []

        adjacency: dict[str, list[str]] = {k: [] for k in nodes}
        for edge in edges:
            adjacency.setdefault(edge["from"], []).append(edge["to"])
        state: dict[str, int] = {}

        def dfs(node: str, path: list[str]) -> None:
            state[node] = 1
            for nxt in adjacency.get(node, []):
                if state.get(nxt) == 1:
                    problems.append(f"cykl: {' -> '.join(path + [node, nxt])}")
                elif not state.get(nxt):
                    dfs(nxt, path + [node])
            state[node] = 2

        for key in nodes:
            if not state.get(key):
                dfs(key, [])

        agent_ids = {a.id for a in (await db.execute(sa.select(Agent))).scalars().all()}
        for key, node in nodes.items():
            if node["kind"] == "agent":
                if not node.get("agent_id"):
                    problems.append(f"node '{key}': no agent assigned")
                elif node["agent_id"] not in agent_ids:
                    problems.append(f"node '{key}': the referenced agent does not exist")
                if not (node.get("prompt") or "").strip():
                    problems.append(f"node '{key}': empty prompt template")
            if node["kind"] == "script" and not (node.get("command") or "").strip():
                problems.append(f"node '{key}': no command")

        ctx = build_context({}, {}, {"id": "test"})
        for key, node in nodes.items():
            prompt = node.get("prompt") or ""
            if node["kind"] != "agent" or not prompt:
                continue
            try:
                render(prompt, ctx, strict=False)      # syntax only
            except Exception as exc:  # noqa: BLE001
                problems.append(f"node '{key}': {exc}")
                continue
            for referenced in referenced_nodes(prompt):
                if referenced not in nodes:
                    problems.append(
                        f"node '{key}': the template references a non-existent "
                        f"node '{referenced}'")
        return {"ok": not problems, "problems": problems}


@router.post("/flows/{flow_id}/runs")
async def run_flow(flow_id: str, body: FlowRunIn):
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        flow_run = FlowRun(flow_id=flow.id, project_id=flow.project_id, status="pending",
                           inputs=body.inputs, context={"isolate": body.isolate},
                           started_at=utcnow())
        db.add(flow_run)
        _log(db, "flow_run.started", "flow_run", flow_run.id, {"flow": flow.name})
        await db.flush()
        row = _rows(flow_run)
    supervisor.launch(row["id"])
    return row


@router.get("/flow-runs")
async def list_flow_runs(flow_id: str | None = None, limit: int = 50):
    async with session_scope() as db:
        stmt = sa.select(FlowRun).order_by(FlowRun.created_at.desc()).limit(limit)
        if flow_id:
            stmt = stmt.where(FlowRun.flow_id == flow_id)
        rows = (await db.execute(stmt)).scalars().all()
        return [_rows(r) for r in rows]


@router.get("/flow-runs/{flow_run_id}")
async def get_flow_run(flow_run_id: str):
    async with session_scope() as db:
        flow_run = await db.get(FlowRun, flow_run_id)
        if not flow_run:
            raise HTTPException(404, "run does not exist")
        nodes = (await db.execute(sa.select(NodeRun).where(NodeRun.flow_run_id == flow_run_id)
                                  .order_by(NodeRun.created_at))).scalars().all()
        flow = await db.get(Flow, flow_run.flow_id)
        return {"flow_run": _rows(flow_run), "node_runs": [_rows(n) for n in nodes],
                "flow": _rows(flow) if flow else None}


@router.get("/flow-runs/{flow_run_id}/diff")
async def flow_run_diff(flow_run_id: str):
    async with session_scope() as db:
        flow_run = await db.get(FlowRun, flow_run_id)
        if not flow_run:
            raise HTTPException(404, "run does not exist")
        context = flow_run.context or {}
        patch_path = context.get("diff_patch_path")
        patch = ""
        if patch_path and Path(patch_path).exists():
            patch = Path(patch_path).read_text(encoding="utf-8", errors="replace")
        return {"stat": context.get("diff_stat", ""), "patch": patch,
                "worktree": context.get("worktree_path")}


@router.post("/node-runs/{node_run_id}/approve")
async def approve_node(node_run_id: str, body: DecisionIn):
    async with session_scope() as db:
        node_run = await db.get(NodeRun, node_run_id)
        if not node_run:
            raise HTTPException(404, "node does not exist")
        approved = body.decision == "approved"
        node_run.status = "succeeded" if approved else "failed"
        node_run.finished_at = utcnow()
        node_run.outputs = {**(node_run.outputs or {}), "structured": {
            "decision": "approved" if approved else "rejected", "note": body.note}}
        node_run.error = "" if approved else (body.note or "rejected by a human")
        _log(db, f"node.{node_run.status}", "node_run", node_run.id, {"note": body.note})
        await db.flush()
        row = _rows(node_run)
    await bus.publish(f"flow:{node_run.flow_run_id}",
                      {"kind": "node.approved", "node": node_run.node_key})
    return row


@router.post("/node-runs/{node_run_id}/retry")
async def retry_node(node_run_id: str):
    async with session_scope() as db:
        node_run = await db.get(NodeRun, node_run_id)
        if not node_run:
            raise HTTPException(404, "node does not exist")
        node_run.status = "pending"
        node_run.error = ""
        node_run.finished_at = None
        await db.flush()
        flow_run_id = node_run.flow_run_id
    supervisor.launch(flow_run_id)
    return {"ok": True, "flow_run_id": flow_run_id}


@router.post("/flow-runs/{flow_run_id}/merge")
async def merge_flow_run(flow_run_id: str, body: MergeIn | None = None):
    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if run is None:
            raise HTTPException(404, "run does not exist")
        ctx = run.context or {}
        branch = ctx.get("worktree_branch")
        base_root = ctx.get("base_root")
        if not branch or branch == "(detached)" or not base_root:
            raise HTTPException(400, "this run has no worktree to merge")
        payload = body or MergeIn()
        worktree_path = ctx.get("worktree_path")
    message = payload.message or f"Orchestrator: flow {flow_run_id[:8]}"
    committed = None
    if worktree_path and Path(worktree_path).is_dir():
        committed = await worktrees.commit_all(worktree_path, message)
    try:
        output = await worktrees.merge_branch(base_root, branch, message,
                                              squash=payload.squash)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    async with session_scope() as db:
        _log(db, "flow_run.merged", "flow_run", flow_run_id,
             {"branch": branch, "commit": committed})
    return {"ok": True, "branch": branch, "repo": base_root, "commit": committed,
            "output": output[:2000]}


@router.post("/flow-runs/{flow_run_id}/cancel")
async def cancel_flow_run(flow_run_id: str):
    async with session_scope() as db:
        flow_run = await db.get(FlowRun, flow_run_id)
        if not flow_run:
            raise HTTPException(404, "run does not exist")
        flow_run.status = "cancelled"
        flow_run.finished_at = utcnow()
        running = (await db.execute(sa.select(Turn).join(
            NodeRun, NodeRun.turn_id == Turn.id).where(
            NodeRun.flow_run_id == flow_run_id,
            Turn.status.in_(("queued", "running", "waiting_approval"))))).scalars().all()
        turn_ids = [t.id for t in running]
    for turn_id in turn_ids:
        with contextlib.suppress(Exception):
            await runner.request_cancel(turn_id)
    await bus.publish(f"flow:{flow_run_id}", {"kind": "flow.cancelled"})
    return {"ok": True, "cancelled_turns": len(turn_ids)}
