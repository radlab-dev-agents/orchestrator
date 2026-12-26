"""Definition versions: snapshots of agents and flows, diffed and rolled back.

Every save of an agent or a flow definition that actually *changes* it (see
`semantic_payload` — a dragged node is geometry, not a definition) appends a
row here: the whole definition as the API stores it, numbered per entity.
Every version is kept: the newest (the current definition), every version a
run was launched with — pinned while the run exists, because "what exactly
ran then?" is the question they exist to answer — and every intermediate
save along the way, so any earlier state can be viewed, diffed and rolled
back to.

A flow run is stamped at creation (`stamp_run`): the flow version and the
version of every agent its nodes use. The engine then executes the *snapshot*
graph, and an agent node queues its turn against the snapshot agent, so
editing a prompt mid-run cannot change the run under way. Rolling back never
rewrites history: it applies an old payload to the live definition, which is
itself recorded as the newest version.
"""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass

import sqlalchemy as sa

from ..models import Agent, AgentEnvSet, DefinitionVersion, Flow, FlowRun, Turn

# Agent columns that are identity/lifecycle, not definition: a rollback must
# not rename the slug another agent may have taken since, nor unarchive.
_AGENT_SKIP = ("id", "created_at", "updated_at", "slug", "is_archived")


# --------------------------------------------------------------------------- #
#  Payloads: what a version of each entity looks like
# --------------------------------------------------------------------------- #
async def agent_payload(db, agent: Agent) -> dict:
    """The editable definition of an agent, env-set attachments included."""
    payload = {column.name: copy.deepcopy(getattr(agent, column.name))
               for column in Agent.__table__.columns
               if column.name not in _AGENT_SKIP}
    env_ids = (await db.execute(
        sa.select(AgentEnvSet.env_set_id).where(AgentEnvSet.agent_id == agent.id)
        .order_by(AgentEnvSet.position))).scalars().all()
    payload["env_set_ids"] = list(env_ids)
    return payload


def flow_payload(flow: Flow) -> dict:
    """The editable definition of a flow: metadata, graph and files."""
    return {
        "name": flow.name,
        "description": flow.description or "",
        "project_id": flow.project_id,
        "graph": copy.deepcopy(flow.graph or {}),
        "files": copy.deepcopy(flow.files or []),
        "target_branch": flow.target_branch or "",
    }


async def payload_of(db, entity_type: str, entity) -> dict:
    if entity_type == "agent":
        return await agent_payload(db, entity)
    return flow_payload(entity)


def semantic_payload(entity_type: str, payload: dict) -> dict:
    """The payload with pure geometry removed — what a version *means*.

    A flow's node positions and edge ports only say how the canvas drew it;
    dragging a card and saving again must not burn one of the kept versions
    or show up in a diff. Everything else (prompts, conditions, structure)
    is definition.
    """
    semantic = copy.deepcopy(payload or {})
    if entity_type == "flow":
        graph = semantic.get("graph") or {}
        for node in graph.get("nodes") or []:
            if isinstance(node, dict):
                for geometry in ("position", "x", "y"):
                    node.pop(geometry, None)
        for edge in graph.get("edges") or []:
            if isinstance(edge, dict):
                for geometry in ("from_port", "to_port"):
                    edge.pop(geometry, None)
    return semantic


def payload_hash(entity_type: str, payload: dict) -> str:
    canonical = json.dumps(semantic_payload(entity_type, payload), sort_keys=True,
                           ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


# --------------------------------------------------------------------------- #
#  Recording, retention
# --------------------------------------------------------------------------- #
async def latest_version(db, entity_type: str, entity_id: str) -> DefinitionVersion | None:
    return (await db.execute(
        sa.select(DefinitionVersion)
        .where(DefinitionVersion.entity_type == entity_type,
               DefinitionVersion.entity_id == entity_id)
        .order_by(DefinitionVersion.version_no.desc())
        .limit(1))).scalars().first()


def _run_agent_version_ids(agents: dict | None) -> list[str]:
    """Version ids out of a run's `{agent_id: version_id}` stamp."""
    ids = []
    for value in (agents or {}).values():
        if isinstance(value, str) and value:
            ids.append(value)
        elif isinstance(value, dict) and isinstance(value.get("version_id"), str):
            ids.append(value["version_id"])
    return ids


async def referenced_version_ids(db, entity_type: str, entity_id: str) -> set[str]:
    """Versions a run was launched with — these are never pruned."""
    if entity_type == "flow":
        rows = (await db.execute(
            sa.select(FlowRun.flow_version_id)
            .where(FlowRun.flow_id == entity_id,
                   FlowRun.flow_version_id.is_not(None)))).scalars().all()
        return set(rows)
    ids = set((await db.execute(
        sa.select(Turn.agent_version_id)
        .where(Turn.agent_version_id.is_not(None)))).scalars().all())
    for agents in (await db.execute(
            sa.select(FlowRun.agent_versions))).scalars().all():
        if isinstance(agents, dict) and entity_id in agents:
            ids.update(_run_agent_version_ids({entity_id: agents[entity_id]}))
    return ids


async def referenced_counts(db, entity_type: str, version_ids: set[str]) -> dict[str, int]:
    """How many runs launched with each version (for the list's badges)."""
    counts: dict[str, int] = {}
    if not version_ids:
        return counts
    if entity_type == "flow":
        rows = (await db.execute(
            sa.select(FlowRun.flow_version_id, sa.func.count())
            .where(FlowRun.flow_version_id.in_(version_ids))
            .group_by(FlowRun.flow_version_id))).all()
        return dict(rows)
    rows = (await db.execute(
        sa.select(Turn.agent_version_id, sa.func.count())
        .where(Turn.agent_version_id.in_(version_ids))
        .group_by(Turn.agent_version_id))).all()
    counts.update(dict(rows))
    for agents in (await db.execute(
            sa.select(FlowRun.agent_versions))).scalars().all():
        for version_id in _run_agent_version_ids(agents if isinstance(agents, dict) else {}):
            if version_id in version_ids:
                counts[version_id] = counts.get(version_id, 0) + 1
    return counts


async def record_version(db, entity_type: str, entity_id: str, payload: dict, *,
                         source: str = "save", label: str = "") -> tuple[DefinitionVersion, bool]:
    """Append `payload` as the next version — unless the newest already says
    the same thing semantically. A geometry-only resave refreshes the newest
    version's payload in place (its layout is the current drawing) and stays
    the same version. Returns (version, created)."""
    digest = payload_hash(entity_type, payload)
    latest = await latest_version(db, entity_type, entity_id)
    if latest is not None and latest.hash == digest:
        if latest.payload != payload:
            # A geometry-only resave refreshes the layout in place — unless a
            # run launched with this version: its snapshot must stay exactly
            # what ran, positions included.
            pinned = await referenced_version_ids(db, entity_type, entity_id)
            if latest.id not in pinned:
                latest.payload = copy.deepcopy(payload)
        return latest, False
    highest = (await db.execute(
        sa.select(sa.func.max(DefinitionVersion.version_no))
        .where(DefinitionVersion.entity_type == entity_type,
               DefinitionVersion.entity_id == entity_id))).scalar() or 0
    version = DefinitionVersion(
        entity_type=entity_type, entity_id=entity_id, version_no=int(highest) + 1,
        payload=copy.deepcopy(payload), hash=digest, source=source, label=label)
    db.add(version)
    await db.flush()
    return version, True


async def ensure_version(db, entity_type: str, entity, *,
                         source: str = "save", label: str = "") -> DefinitionVersion:
    """The current definition as a version, creating (or backfilling) it if
    the newest stored one is not already exactly this definition."""
    version, _ = await record_version(
        db, entity_type, entity.id, await payload_of(db, entity_type, entity),
        source=source, label=label)
    return version


def version_out(row: DefinitionVersion, *, current_no: int | None = None,
                runs: int = 0, payload: bool = False) -> dict:
    out = {
        "id": row.id, "entity_type": row.entity_type, "entity_id": row.entity_id,
        "version_no": row.version_no, "hash": (row.hash or "")[:12],
        "source": row.source, "label": row.label or "",
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "current": current_no is not None and row.version_no == current_no,
        "runs": runs,
    }
    if payload:
        out["payload"] = row.payload or {}
    return out


# --------------------------------------------------------------------------- #
#  Diffing two payloads
# --------------------------------------------------------------------------- #
def _keyed(items: list, field: str | None) -> dict[str, dict] | None:
    """`{identity: item}` when every item carries a unique identity — flow
    nodes by `key`, edges by `from→to` — so a moved node diffs as itself,
    not as a renumbering of the whole list."""
    if not items or not all(isinstance(item, dict) for item in items):
        return None
    out: dict[str, dict] = {}
    for item in items:
        if field:
            identity = item.get(field)
        elif item.get("from") and item.get("to"):
            identity = f"{item['from']}→{item['to']}"
        else:
            return None
        identity = str(identity or "")
        if not identity or identity in out:
            return None
        out[identity] = item
    return out


def _diff(path: str, before, after, out: list[dict]) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(set(before) | set(after), key=str):
            child = f"{path}.{key}" if path else str(key)
            if key not in before:
                out.append({"path": child, "op": "added", "before": None, "after": after[key]})
            elif key not in after:
                out.append({"path": child, "op": "removed", "before": before[key], "after": None})
            else:
                _diff(child, before[key], after[key], out)
        return
    if isinstance(before, list) and isinstance(after, list):
        for field in ("key", None):
            left, right = _keyed(before, field), _keyed(after, field)
            if left is not None and right is not None:
                for identity in sorted(set(left) | set(right)):
                    child = f"{path}[{identity}]"
                    if identity not in left:
                        out.append({"path": child, "op": "added",
                                    "before": None, "after": right[identity]})
                    elif identity not in right:
                        out.append({"path": child, "op": "removed",
                                    "before": left[identity], "after": None})
                    else:
                        _diff(child, left[identity], right[identity], out)
                return
        for index in range(max(len(before), len(after))):
            child = f"{path}[{index}]"
            if index >= len(before):
                out.append({"path": child, "op": "added", "before": None, "after": after[index]})
            elif index >= len(after):
                out.append({"path": child, "op": "removed", "before": before[index], "after": None})
            else:
                _diff(child, before[index], after[index], out)
        return
    if before != after:
        out.append({"path": path, "op": "changed", "before": before, "after": after})


def diff_payloads(entity_type: str, before: dict, after: dict) -> list[dict]:
    """Semantic changes between two definitions, leaf by leaf: geometry
    (positions, ports) is left out — see `semantic_payload`."""
    out: list[dict] = []
    _diff("", semantic_payload(entity_type, before), semantic_payload(entity_type, after), out)
    return out


# --------------------------------------------------------------------------- #
#  Runs: stamping and reading back the launched definitions
# --------------------------------------------------------------------------- #
async def stamp_run(db, run: FlowRun, flow: Flow | None = None) -> None:
    """Point a fresh run at the definitions it is about to launch with.

    Backfills a version for a definition saved before versioning existed (or
    changed behind the API's back), so every run can say which version ran.
    """
    if flow is None:
        flow = await db.get(Flow, run.flow_id)
    if flow is None:
        return
    label = f"run {run.id[:8]}" if run.id else ""
    flow_version = await ensure_version(db, "flow", flow, source="run", label=label)
    run.flow_version_id = flow_version.id
    graph = (flow_version.payload or {}).get("graph") or flow.graph or {}
    agents: dict[str, str] = {}
    for node in graph.get("nodes") or []:
        agent_id = node.get("agent_id") if isinstance(node, dict) else None
        if not agent_id or agent_id in agents or node.get("kind", "agent") != "agent":
            continue
        agent = await db.get(Agent, agent_id)
        if agent is not None:
            version = await ensure_version(db, "agent", agent, source="run", label=label)
            agents[agent_id] = version.id
    run.agent_versions = agents


async def graph_for_run(db, run: FlowRun, flow: Flow | None = None) -> dict:
    """The graph this run executes: its snapshot when it has one, else the
    flow's live graph (a run from before versioning, or a failed stamp)."""
    if run.flow_version_id:
        version = await db.get(DefinitionVersion, run.flow_version_id)
        graph = ((version.payload or {}).get("graph")
                 if version is not None and version.entity_type == "flow" else None)
        if isinstance(graph, dict):
            return copy.deepcopy(graph)
    if flow is None:
        flow = await db.get(Flow, run.flow_id)
    return copy.deepcopy((flow.graph or {}) if flow else {})


def _transient_agent(payload: dict, agent: Agent) -> Agent:
    fields = {column.name: copy.deepcopy(payload[column.name])
              for column in Agent.__table__.columns if column.name in payload}
    fields["id"] = agent.id
    if not fields.get("slug"):
        fields["slug"] = agent.slug
    return Agent(**fields)


async def agent_execution(db, agent: Agent, version_id: str) -> tuple[Agent, str | None]:
    """The agent as a stored version has it (a transient copy), for the queue
    runner. Falls back to the live agent when the version row is gone."""
    version = await db.get(DefinitionVersion, version_id)
    if version is None or version.entity_type != "agent" or not version.payload:
        return agent, None
    return _transient_agent(version.payload, agent), version_id


async def agent_for_run(db, run: FlowRun, agent: Agent) -> tuple[Agent, str | None]:
    """The agent as this run launched it: a transient copy of its version
    payload, or the live row when the run carries no version for it."""
    version_id = (run.agent_versions or {}).get(agent.id)
    if not version_id:
        return agent, None
    version = await db.get(DefinitionVersion, version_id)
    if version is None or version.entity_type != "agent":
        return agent, None
    return _transient_agent(version.payload or {}, agent), version_id


# --------------------------------------------------------------------------- #
#  Refreshing a run's agent stamp
# --------------------------------------------------------------------------- #
# A run only ever reads `agent_versions` when it queues a node, so re-stamping
# a finished run is enough for the next rerun to pick up the agent's current
# definition — the engine, `apply_rerun()` and the runner stay untouched.
# Refresh is only meaningful on a run that is over: refreshing mid-flight
# would queue some nodes on the old definition and some on the new one.
TERMINAL_RUN_STATUSES = {"succeeded", "failed", "cancelled"}


@dataclass
class RefreshResult:
    """One agent's outcome of a refresh. `version_id` is the stamp the run
    points at after the attempt (the previous one when nothing moved)."""
    agent_id: str
    status: str            # "updated" | "current" | "missing" | "archived" | "not_in_run"
    previous_version_id: str | None
    version_id: str | None
    name: str | None = None


async def refresh_run_agent(db, run: FlowRun, agent_id: str) -> RefreshResult:
    """Point `run.agent_versions[agent_id]` at the agent's current definition.

    A re-stamp, not an unpin: the run keeps a snapshot, only a newer one.
    Returns "current" (and writes nothing) when the stamp already points at
    the newest version, "missing"/"archived" when the live agent cannot be
    refreshed, and "not_in_run" when the stamp carries no version for it.
    Turns already queued keep the pin they were queued with (D4)."""
    stamped = (run.agent_versions or {}).get(agent_id)
    previous = stamped if isinstance(stamped, str) and stamped else None
    if previous is None:
        return RefreshResult(agent_id, "not_in_run", None, None)
    agent = await db.get(Agent, agent_id)
    if agent is None:
        return RefreshResult(agent_id, "missing", previous, previous)
    if agent.is_archived:
        return RefreshResult(agent_id, "archived", previous, previous, name=agent.name)
    label = f"run {run.id[:8]}" if run.id else ""
    version = await ensure_version(db, "agent", agent, source="run-refresh", label=label)
    if version.id == previous:
        return RefreshResult(agent_id, "current", previous, previous, name=agent.name)
    # JSON columns are not dirty-tracked on in-place mutation: assign a copy.
    run.agent_versions = {**(run.agent_versions or {}), agent_id: version.id}
    return RefreshResult(agent_id, "updated", previous, version.id, name=agent.name)


async def refresh_all_run_agents(db, run: FlowRun) -> list[RefreshResult]:
    """Refresh every agent the run was stamped with, in `agent_id` order.

    One bad agent (deleted, archived) never stops the rest — the caller gets a
    report per agent instead of an exception."""
    return [await refresh_run_agent(db, run, agent_id)
            for agent_id in sorted((run.agent_versions or {}).keys())]
