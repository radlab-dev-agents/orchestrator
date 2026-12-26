"""Definition versions of agents and flows: list, view, diff, rollback —
and the definitions a flow run was launched with."""
from __future__ import annotations

import copy

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...models import Agent, DefinitionVersion, Flow, FlowRun, Project, Runner
from ...services import versions
from .agents import _apply_env_sets
from .common import _log, _rows

router = APIRouter()

_TYPES = {"agent": (Agent, "agent"), "flow": (Flow, "flow")}


async def _entity(db, entity_type: str, entity_id: str):
    model, label = _TYPES[entity_type]
    entity = await db.get(model, entity_id)
    if entity is None:
        raise HTTPException(404, f"{label} does not exist")
    return entity


async def _ensure_current(db, entity_type: str, entity) -> DefinitionVersion:
    """Backfill a first version for a definition saved before versioning
    existed, so the history never opens empty."""
    latest = await versions.latest_version(db, entity_type, entity.id)
    source = "save" if latest is not None else "backfill"
    return await versions.ensure_version(db, entity_type, entity, source=source)


async def _version(db, entity_type: str, entity_id: str, version_id: str) -> DefinitionVersion:
    version = await db.get(DefinitionVersion, version_id)
    if (version is None or version.entity_type != entity_type
            or version.entity_id != entity_id):
        raise HTTPException(404, "this version does not exist")
    return version


async def _list(db, entity_type: str, entity_id: str) -> dict:
    entity = await _entity(db, entity_type, entity_id)
    current = await _ensure_current(db, entity_type, entity)
    rows = (await db.execute(
        sa.select(DefinitionVersion)
        .where(DefinitionVersion.entity_type == entity_type,
               DefinitionVersion.entity_id == entity_id)
        .order_by(DefinitionVersion.version_no.desc()))).scalars().all()
    # A mere layout resave may have refreshed the newest payload in place;
    # make sure the current row is written before its number is reported.
    await db.flush()
    counts = await versions.referenced_counts(db, entity_type, {row.id for row in rows})
    return {
        "entity_type": entity_type, "entity_id": entity_id,
        "current_version_no": current.version_no,
        "versions": [versions.version_out(row, current_no=current.version_no,
                                          runs=counts.get(row.id, 0))
                     for row in rows],
    }


async def _get(db, entity_type: str, entity_id: str, version_id: str) -> dict:
    await _entity(db, entity_type, entity_id)
    version = await _version(db, entity_type, entity_id, version_id)
    current = await versions.latest_version(db, entity_type, entity_id)
    counts = await versions.referenced_counts(db, entity_type, {version.id})
    return versions.version_out(
        version, current_no=current.version_no if current else None,
        runs=counts.get(version.id, 0), payload=True)


async def _diff(db, entity_type: str, entity_id: str, version_id: str,
                against_id: str) -> dict:
    await _entity(db, entity_type, entity_id)
    before = await _version(db, entity_type, entity_id, version_id)
    after = await _version(db, entity_type, entity_id, against_id)
    return {
        "before": versions.version_out(before),
        "after": versions.version_out(after),
        "changes": versions.diff_payloads(entity_type, before.payload or {},
                                          after.payload or {}),
    }


async def _rollback_agent(db, agent: Agent, version: DefinitionVersion) -> dict:
    payload = copy.deepcopy(version.payload or {})
    env_ids = payload.pop("env_set_ids", None)
    # Pointers the payload holds may have died since it was saved (a machine
    # unregistered, a project deleted) — a rollback must not resurrect them.
    if payload.get("runner_id") and await db.get(Runner, payload["runner_id"]) is None:
        payload["runner_id"] = None
    if payload.get("project_id") and await db.get(Project, payload["project_id"]) is None:
        payload["project_id"] = None
    columns = {column.name for column in Agent.__table__.columns}
    for key, value in payload.items():
        if key in columns:
            setattr(agent, key, value)
    if agent.engine == "custom" and not str(
            (agent.engine_opts or {}).get("command") or "").strip():
        raise HTTPException(422, "this version's custom engine has no command — "
                                 "it cannot be rolled back to as it stands")
    if env_ids is not None:
        await _apply_env_sets(db, agent.id, env_ids)
    _log(db, "agent.version_rollback", "agent", agent.id,
         {"version_no": version.version_no})
    await db.flush()
    restored, _ = await versions.record_version(
        db, "agent", agent.id, await versions.agent_payload(db, agent),
        source="rollback", label=f"rollback to v{version.version_no}")
    item = _rows(agent)
    item["version"] = versions.version_out(restored)
    return item


async def _rollback_flow(db, flow: Flow, version: DefinitionVersion) -> dict:
    payload = copy.deepcopy(version.payload or {})
    if payload.get("project_id") and await db.get(Project, payload["project_id"]) is None:
        payload["project_id"] = None
    flow.name = str(payload.get("name") or flow.name)[:160]
    flow.description = str(payload.get("description") or "")
    flow.project_id = payload.get("project_id")
    if isinstance(payload.get("graph"), dict):
        flow.graph = payload["graph"]
    if isinstance(payload.get("files"), list):
        flow.files = payload["files"]
    _log(db, "flow.version_rollback", "flow", flow.id,
         {"version_no": version.version_no})
    await db.flush()
    restored, _ = await versions.record_version(
        db, "flow", flow.id, versions.flow_payload(flow),
        source="rollback", label=f"rollback to v{version.version_no}")
    item = _rows(flow)
    item["version"] = versions.version_out(restored)
    return item


@router.get("/agents/{agent_id}/versions")
async def list_agent_versions(agent_id: str):
    async with session_scope() as db:
        return await _list(db, "agent", agent_id)


@router.get("/agents/{agent_id}/versions/{version_id}")
async def get_agent_version(agent_id: str, version_id: str):
    async with session_scope() as db:
        return await _get(db, "agent", agent_id, version_id)


@router.get("/agents/{agent_id}/versions/{version_id}/diff")
async def diff_agent_versions(agent_id: str, version_id: str, against: str | None = None):
    if not against:
        raise HTTPException(400, "diff needs ?against=<version_id>")
    async with session_scope() as db:
        return await _diff(db, "agent", agent_id, version_id, against)


@router.post("/agents/{agent_id}/versions/{version_id}/rollback")
async def rollback_agent(agent_id: str, version_id: str):
    async with session_scope() as db:
        agent = await _entity(db, "agent", agent_id)
        version = await _version(db, "agent", agent_id, version_id)
        return await _rollback_agent(db, agent, version)


@router.get("/flows/{flow_id}/versions")
async def list_flow_versions(flow_id: str):
    async with session_scope() as db:
        return await _list(db, "flow", flow_id)


@router.get("/flows/{flow_id}/versions/{version_id}")
async def get_flow_version(flow_id: str, version_id: str):
    async with session_scope() as db:
        return await _get(db, "flow", flow_id, version_id)


@router.get("/flows/{flow_id}/versions/{version_id}/diff")
async def diff_flow_versions(flow_id: str, version_id: str, against: str | None = None):
    if not against:
        raise HTTPException(400, "diff needs ?against=<version_id>")
    async with session_scope() as db:
        return await _diff(db, "flow", flow_id, version_id, against)


@router.post("/flows/{flow_id}/versions/{version_id}/rollback")
async def rollback_flow(flow_id: str, version_id: str):
    async with session_scope() as db:
        flow = await _entity(db, "flow", flow_id)
        version = await _version(db, "flow", flow_id, version_id)
        return await _rollback_flow(db, flow, version)


async def _run_entry(db, entity_type: str, entity_id: str | None,
                     version_id: str | None) -> dict:
    entry: dict = {"entity_type": entity_type, "entity_id": entity_id,
                   "version": None, "current_version": None,
                   "stale": False, "current_version_no": None}
    if not entity_id:
        return entry
    current = await versions.latest_version(db, entity_type, entity_id)
    if current is not None:
        entry["current_version"] = versions.version_out(current, payload=True)
        entry["current_version_no"] = current.version_no
    if version_id:
        version = await db.get(DefinitionVersion, version_id)
        if version is not None and version.entity_type == entity_type:
            entry["version"] = versions.version_out(version, payload=True)
    # Stale = the definition moved since the run launched. No stamp (a run from
    # before versioning) or no current version (a deleted definition) is not stale.
    entry["stale"] = bool(entry["version"] and entry["current_version"]
                          and entry["version"]["id"] != entry["current_version"]["id"])
    return entry


@router.get("/flow-runs/{flow_run_id}/definition")
async def flow_run_definition(flow_run_id: str):
    """What exactly was launched: the flow version of this run and the agent
    version of every agent node in it (payloads included, so the run view can
    show — and diff against the current definitions — what ran then)."""
    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if run is None:
            raise HTTPException(404, "run does not exist")
        flow_entry = await _run_entry(db, "flow", run.flow_id, run.flow_version_id)
        agents = []
        for agent_id, version_id in sorted((run.agent_versions or {}).items()):
            agents.append(await _run_entry(db, "agent", agent_id,
                                           version_id if isinstance(version_id, str)
                                           else None))
        return {"run_id": run.id, "flow": flow_entry, "agents": agents}
