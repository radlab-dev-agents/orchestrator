"""Flows (DAGs), flow runs and node runs."""
from __future__ import annotations

import contextlib
import copy
import json
import re
import shutil
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query
from starlette.datastructures import UploadFile

from ...config import settings
from ...db import session_scope
from ...engines.base import clean_effort
from ...engines.registry import engine_names
from ...flows.engine import RerunError, apply_rerun, leave_out, supervisor
from ...flows.order import (
    conditional_cycle_problems,
    decision_problems,
    execution_order,
    max_iterations_problems,
    rivals_problems,
    step_agents,
    undecided,
    until_problems,
)
from ...flows.order import steps as node_steps
from ...flows.templates import build_context, referenced_nodes, render
from ...flows.validate import (
    dropped_items,
    item_limit_problems,
    layout_problems,
    lint_graph,
    validate_draft,
    validate_graph_structure,
)
from ...models import (
    GIT_STATUSES,
    MARK_STATUSES,
    Agent,
    AgentEnvSet,
    ChatSession,
    CommandDef,
    DefinitionVersion,
    EnvSet,
    EnvVar,
    Flow,
    FlowRun,
    NodeRun,
    PlanRun,
    PlanStepRun,
    Project,
    Runner,
    SharedMap,
    Turn,
    normalize_git_status,
    normalize_mark_status,
    utcnow,
)
from ...realtime import bus
from ...runner import runner
from ...services import (
    agent_files,
    budgets,
    commit_msg,
    env_match,
    helper,
    flow_draft,
    merge_conflict,
    notify_rules,
    pull_requests,
    run_check,
    run_cleanup,
    run_files,
    versions,
    worktrees,
)
from ...services import (
    tags as tag_svc,
)
from ...services.costs import run_cost
from ...services.marks import only_archived, with_marks
from ...services.secretbox import encrypt, preview
from .common import _log, _rows, _slugify, copy_name, require_writable
from .merge_stream import MergeHelp, merge_help_stream
from .schemas import (
    DecisionIn,
    DraftApplyIn,
    FlowIn,
    FlowRerunIn,
    FlowRunIn,
    FlowRunPatchIn,
    MergeCompleteIn,
    MergeIn,
    MergeHelpIn,
    MergeResolveFileIn,
    MergeSideIn,
    PickIn,
    ProjectMoveIn,
    PullRequestIn,
    RunFormIn,
    RunGitStatusIn,
    RunMarkStatusIn,
)
from .tags import embed_many, embed_tags, filter_by_tags, purge_entity_tags, require_tag_ids, set_entity_tags

router = APIRouter()


async def _checked_project(db, body_project: str | None) -> str | None:
    """The project a flow (or a run) is put in; None = global, without a project."""
    project_id = (body_project or "").strip()
    if not project_id:
        return None
    if await db.get(Project, project_id) is None:
        raise HTTPException(422, "the project does not exist")
    return project_id


# --------------------------------------------------------------------------- #
#  Flow
# --------------------------------------------------------------------------- #
def _position(node: dict) -> dict:
    """Node coordinates on the canvas. The editor keeps them in `position`; a flat
    `x`/`y` pair is accepted as well, so whatever the client sends is remembered."""
    stored = node.get("position")
    stored = stored if isinstance(stored, dict) else {}
    x = stored.get("x") if stored.get("x") is not None else node.get("x")
    y = stored.get("y") if stored.get("y") is not None else node.get("y")
    return {"x": x or 0, "y": y or 0}


def _layout_consistency_problems(nodes: list[dict]) -> list[str]:
    """Client-supplied geometry that `layout_problems` cannot see.

    `layout_problems` judges the positions it understands; the rest of the
    geometry is normalised away by `_position` without a word. A `position`
    that is not an object (a `[x, y]` pair, a string) reads as unplaced there
    and is then stored as (0, 0) — possibly on top of another card. A flat
    `x`/`y` pair that disagrees with `position` is read first by the diagram
    (`coord()`) and stored second by the server, so the two sides draw
    different pictures. Negative coordinates draw off the canvas, which
    starts at (0, 0) — the editor clamps its own drags there, so a stored
    negative is never a picture anyone arranged. Ports are covered by
    `layout_problems`; this helper is the position half of the check.
    """
    problems: list[str] = []
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        key = str(node.get("key") or "").strip()
        stored = node.get("position")
        if stored is not None and not isinstance(stored, dict):
            problems.append(f"node '{key}': position must be an object with x and y")
            continue
        forms = []
        if isinstance(stored, dict) and ("x" in stored or "y" in stored):
            forms.append(stored)
        if "x" in node or "y" in node:
            forms.append(node)
        for form in forms:
            for axis in ("x", "y"):
                value = form.get(axis)
                if isinstance(value, (int, float)) and not isinstance(value, bool) \
                        and value < 0:
                    problems.append(
                        f"node '{key}': position must be on the canvas "
                        f"(x and y at least 0, got {axis}={value:g})")
                    break
        if isinstance(stored, dict) and ("x" in node or "y" in node):
            for axis in ("x", "y"):
                if axis in stored and axis in node and stored[axis] != node[axis]:
                    problems.append(
                        f"node '{key}': position and x/y disagree on {axis} "
                        f"({stored[axis]!r} vs {node[axis]!r}) — send one form")
    return problems


def _groups(groups: list[dict], keys: set[str]) -> list[dict]:
    """Named groups of nodes — frames on the canvas, nothing more.

    Cleaned here rather than in the client, so a graph written by hand (an import, an
    API call, an older record) cannot carry a group that points at a node which no
    longer exists, or two groups claiming the same node.
    """
    clean: list[dict] = []
    taken_ids: set[str] = set()
    claimed: set[str] = set()
    for group in groups or []:
        if not isinstance(group, dict):
            continue
        members = []
        for key in group.get("nodes") or []:
            if isinstance(key, str) and key in keys and key not in claimed:
                members.append(key)
                claimed.add(key)
        if not members:
            continue
        name = str(group.get("name") or "").strip()[:120] or "Group"
        group_id = str(group.get("id") or "").strip()[:80]
        if not group_id or group_id in taken_ids:
            group_id = _slugify(name)
            base, index = group_id, 2
            while group_id in taken_ids:
                group_id = f"{base}_{index}"
                index += 1
        taken_ids.add(group_id)
        clean.append({"id": group_id, "name": name, "nodes": members,
                      "collapsed": bool(group.get("collapsed"))})
    return clean


def _node_effort(node: dict) -> str | None:
    """The effort pinned on an agent node, or None (not pinned — follow the agent).

    `"__agent__"` is the editor's "from the agent" marker, a level pins it on the
    node, `""` pins the CLI default. Anything else is dropped.
    """
    value = node.get("effort")
    if not isinstance(value, str):
        return None
    if value in ("", "__agent__"):
        return value
    return clean_effort(value) or None


def _clean_inputs(inputs: list | None) -> list[dict]:
    """Draft input declarations ([{name, description}]) as stored in the graph.

    Only entries with a non-empty name survive — a declaration without a
    name cannot be asked for or referenced as `{{ inputs.<name> }}`.
    """
    clean: list[dict] = []
    for item in inputs or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        clean.append({"name": name,
                      "description": str(item.get("description") or "").strip()})
    return clean


def _graph(nodes: list[dict], edges: list[dict], groups: list[dict] | None = None,
           inputs: list | None = None) -> dict:
    clean_nodes = []
    for node in nodes:
        key = (node.get("key") or "").strip()
        if not key:
            continue
        effort = _node_effort(node)
        clean = {
            "key": key,
            "kind": node.get("kind", "agent"),
            "label": node.get("label") or key,
            "agent_id": node.get("agent_id"),
            "prompt": node.get("prompt", ""),
            **({"effort": effort} if effort is not None else {}),
            "command": node.get("command", ""),
            "command_id": node.get("command_id"),
            "message": node.get("message", ""),
            "note": node.get("note", ""),
            "join": node.get("join") or "all",
            "output_schema": node.get("output_schema"),
            "timeout_s": node.get("timeout_s"),
            "position": _position(node),
        }
        # Per-kind fields the editor stores — without this pass-through the
        # whitelist above dropped sub-flow/fan-out targets (flow_id, inputs,
        # items, max_parallel) and the agent capabilities on every save.
        for extra in ("flow_id", "inputs", "items", "max_parallel", "max_items", "capabilities", "map_keys",
                      "cases", "max_iterations", "isolate", "draft", "until", "until_tries", "rivals",
                      "notify"):
            if node.get(extra) is not None:
                clean[extra] = node[extra]
        clean_nodes.append(clean)
    keys = {n["key"] for n in clean_nodes}
    # A note is a sticky note: it never runs, so an edge touching one is only a dashed
    # annotation — it carries no condition and no flow (see flows/order.py).
    kinds = {n["key"]: n["kind"] for n in clean_nodes}
    runnable = {key for key, kind in kinds.items() if kind != "note"}
    clean_edges = []
    for edge in edges:
        src = edge.get("from") or edge.get("source")
        dst = edge.get("to") or edge.get("target")
        if src in keys and dst in keys and src != dst:
            annotation = src not in runnable or dst not in runnable
            clean = {"from": src, "to": dst,
                     "condition": "always" if annotation
                     else (edge.get("condition") or "always").strip()}
            # The canvas side each end connects to — pure geometry, kept so the
            # editor and the run preview draw the edge the way it was drawn.
            for field in ("from_port", "to_port"):
                if edge.get(field) in ("top", "right", "bottom", "left"):
                    clean[field] = edge[field]
            clean_edges.append(clean)
    return {"nodes": clean_nodes, "edges": clean_edges, "groups": _groups(groups or [], keys),
            "inputs": _clean_inputs(inputs)}


@router.get("/flows")
async def list_flows(project_id: str | None = None, strict: bool = False,
                     tag_ids: list[str] | None = Query(default=None),
                     archived: bool | None = None):
    # A direct coroutine call sees the Query default, not None.
    if not isinstance(tag_ids, list):
        tag_ids = None
    """`project_id` — a project id = that project's flows plus the global ones;
    the literal `global` = only flows without a project; absent = every flow.
    `strict` (the Flows tab) lists only the scope's own flows: a project gets
    its own, no `project_id` means the global library only. The editor keeps
    the loose form, where a flow's project and the global library meet."""
    async with session_scope() as db:
        stmt = sa.select(Flow).order_by(Flow.created_at)
        if strict:
            if project_id and project_id != "global":
                stmt = stmt.where(Flow.project_id == project_id)
            else:
                stmt = stmt.where(Flow.project_id.is_(None))
        elif project_id == "global":
            stmt = stmt.where(Flow.project_id.is_(None))
        elif project_id:
            stmt = stmt.where(sa.or_(Flow.project_id == project_id,
                                     Flow.project_id.is_(None)))
        if tag_ids is not None:
            stmt = await filter_by_tags(db, stmt, "flow", tag_ids)
        stmt = only_archived(stmt, "flow", archived)
        rows = (await db.execute(stmt)).scalars().all()
        tags_by_id = await embed_many(db, "flow", [flow.id for flow in rows])
        out = []
        for flow in rows:
            item = _rows(flow)
            item["tags"] = tags_by_id.get(flow.id, [])
            out.append(item)
        return await with_marks(db, "flow", out)


async def _insert_flow(db, body: FlowIn, *, source_session_id: str | None = None) -> dict:
    """Insert one flow inside the caller's transaction (create route, draft apply).
    `source_session_id` = the chat it was made in."""
    project_id = await _checked_project(db, body.project_id)
    if body.tag_ids is not None:
        await tag_svc.require_tags_exist(db, body.tag_ids)   # 404 before any insert
        await require_tag_ids(db, body.tag_ids)
    # Files pinned to single steps (an inserted group, an older client) go
    # to the flow.
    files, nodes = agent_files.flow_files(body.files, body.nodes)
    flow = Flow(name=body.name, description=body.description, project_id=project_id,
                graph=_graph(nodes, body.edges, body.groups, body.inputs), files=files,
                target_branch=(body.target_branch or "").strip()[:200],
                max_cost_usd=body.max_cost_usd, source_session_id=source_session_id)
    db.add(flow)
    await db.flush()
    if body.tag_ids is not None:
        await tag_svc.set_entity_tags(db, "flow", flow.id, body.tag_ids)
        await set_entity_tags(db, "flow", flow.id, body.tag_ids)
    _log(db, "flow.created", "flow", flow.id, {"name": body.name, "project": project_id})
    await db.flush()
    await versions.record_version(
        db, "flow", flow.id, versions.flow_payload(flow), source="create")
    return (await with_marks(db, "flow", [await tag_svc.with_tags(
        db, _rows(flow), "flow", flow.id)]))[0]
    return await embed_tags(db, _rows(flow), "flow", flow.id)


@router.post("/flows")
async def create_flow(body: FlowIn):
    async with session_scope() as db:
        return await _insert_flow(db, body)


@router.get("/flow-draft/catalog")
async def flow_draft_catalog(scope: str = "global", project_id: str | None = None):
    """Slim id+name catalog for resolving draft-card references in the chat UI.

    Same scope rules as the prompt catalog (`services/flow_draft.py`): global
    sees the global library only; project sees the project plus the globals.
    """
    if scope not in ("project", "global"):
        raise HTTPException(400, "scope must be 'project' or 'global'")
    async with session_scope() as db:
        if scope == "project":
            if not project_id:
                raise HTTPException(400, "project_id is required for a project catalog")
            project_id = await _checked_project(db, project_id)
        cat = await flow_draft.catalog(db, scope=scope, project_id=project_id)

    def slim(rows: list[dict]) -> list[dict]:
        return [{"id": r["id"], "name": r["name"], "project_id": r["project_id"]} for r in rows]

    return {"scope": cat["scope"], "project_id": cat["project_id"],
            "agents": [{**row, "effort": a["effort"]}
                       for row, a in zip(slim(cat["agents"]), cat["agents"], strict=True)],
            "commands": slim(cat["commands"]),
            "flows": slim(cat["flows"]),
            "engines": cat.get("engines") or [], "runners": cat.get("runners") or [],
            "env_sets": cat.get("env_sets") or [],
            "permission_presets": cat.get("permission_presets") or [],
            "maps": [{"id": m["id"], "key": m["key"], "path": m["path"],
                      "project_id": m["project_id"]} for m in cat.get("maps") or []]}


_MAX_DRAFT_FILE_BYTES = 200_000
_MAX_DRAFT_TOTAL_BYTES = 1_000_000


def _draft_map_section(rec: dict) -> str:
    """The rendered section of one shared map (skill prompts / step prompts)."""
    lines = [f'Shared map "{rec["key"]}" ({rec["path"]}):']
    if rec["entries"]:
        lines += [f"- {name} -> {dest}" for name, dest in sorted(rec["entries"].items())]
    else:
        lines.append(f"See the attached file {rec['path']}.")
    return "\n".join(lines)


def _append_section(text: str, section: str) -> str:
    return (text.rstrip() + "\n\n" + section) if text.strip() else section


async def _draft_stage(path: str, content: str, batch: str) -> dict:
    return await agent_files.stage(
        batch, UploadFile(BytesIO(content.encode()), filename=Path(path).name), path=path)


async def _draft_find_agent(db, name: str, target_pid: str | None):
    """Reuse precedence: the target scope's own member first, then global."""
    rows = (await db.execute(
        sa.select(Agent).where(Agent.name == name, Agent.is_archived.is_(False)))).scalars().all()
    if target_pid:
        for row in rows:
            if row.project_id == target_pid:
                return row
    for row in rows:
        if row.project_id is None:
            return row
    return None


async def _draft_find_command(db, name: str, target_pid: str | None):
    rows = (await db.execute(
        sa.select(CommandDef).where(CommandDef.name == name))).scalars().all()
    if target_pid:
        for row in rows:
            if row.project_id == target_pid:
                return row
    for row in rows:
        if row.project_id is None:
            return row
    return None


async def _draft_find_map(db, key: str, target_pid: str | None):
    """Stored-map lookup: the target scope's own map first, then the global one."""
    rows = (await db.execute(
        sa.select(SharedMap).where(SharedMap.key == key))).scalars().all()
    if target_pid:
        for row in rows:
            if row.project_id == target_pid:
                return row
    for row in rows:
        if row.project_id is None:
            return row
    return None


@router.post("/flow-draft/apply")
async def flow_draft_apply(body: DraftApplyIn):
    """Create the drafted definitions and save their flow, in one transaction.

    Definitions reuse an existing member of the same name in scope; shared maps
    are staged once and referenced by every agent that uses them; the flow is
    then rewired (agent_key/command_key -> real ids) and inserted through the
    same path as POST /flows after a targeted graph check. Any failure rolls
    the whole thing back.
    """
    if body.scope not in ("project", "global"):
        raise HTTPException(400, "scope must be 'project' or 'global'")
    defs = body.definitions
    warnings: list[str] = []
    async with session_scope() as db:
        target_pid = None
        if body.scope == "project":
            target_pid = body.project_id or body.flow.project_id
            if not target_pid:
                raise HTTPException(400, "a project draft needs a target project")
            target_pid = await _checked_project(db, target_pid)
        existing = (await db.execute(sa.select(Flow).where(
            Flow.name == body.flow.name,
            Flow.project_id.is_(None) if target_pid is None else Flow.project_id == target_pid
        ))).scalars().first()
        if existing is not None:
            await require_writable(db, "flow", existing.id)

        total_bytes = 0

        def bill(content: str, what: str) -> None:
            nonlocal total_bytes
            size = len(content.encode())
            if size > _MAX_DRAFT_FILE_BYTES:
                raise HTTPException(400, f"{what} is larger than 200 KB")
            total_bytes += size
            if total_bytes > _MAX_DRAFT_TOTAL_BYTES:
                raise HTTPException(400, "the draft definitions carry over 1 MB of file content")

        # -- shared maps: staged once, referenced by key from here on
        maps_by_key: dict[str, dict] = {}
        for m in defs.maps:
            stored = await _draft_find_map(db, m.key, target_pid)
            if stored is not None:
                if (m.entries and dict(m.entries) != dict(stored.entries or {})) or m.content:
                    warnings.append(f"map '{m.key}' already exists in this scope — "
                                    "the stored map was used; this draft's version was ignored")
                maps_by_key[m.key] = {"key": m.key, "path": stored.path,
                                      "ref": stored.file_ref,
                                      "entries": dict(stored.entries or {}), "used_by": [],
                                      "reused": True}
                continue
            targets = list(m.entries.values())
            if len(targets) != len(set(targets)):
                warnings.append(f"map '{m.key}': several entry names point at the same "
                                "target — fine if intentional, otherwise fix the entries")
            content = m.content or "\n".join(
                f"{k}: {v}" for k, v in sorted(m.entries.items()))
            bill(content, f"map '{m.key}'")
            ref = await _draft_stage(m.path, content, "att-" + uuid4().hex[:10])
            db.add(SharedMap(key=m.key, path=ref["path"], entries=dict(m.entries),
                             file_ref=ref, project_id=target_pid))
            maps_by_key[m.key] = {"key": m.key, "path": ref["path"], "ref": ref,
                                  "entries": dict(m.entries), "used_by": [], "reused": False}

        # Keys referenced but not (re)defined here resolve to the stored registry.
        referenced = {mk for a in defs.agents for mk in a.map_keys}
        referenced |= {str(mk) for n in body.flow.nodes for mk in (n.get("map_keys") or [])}
        for key in sorted(referenced - set(maps_by_key)):
            stored = await _draft_find_map(db, key, target_pid)
            if stored is not None:
                maps_by_key[key] = {"key": key, "path": stored.path, "ref": stored.file_ref,
                                    "entries": dict(stored.entries or {}), "used_by": [],
                                    "reused": True}

        def map_rec(key: str, who: str) -> dict:
            rec = maps_by_key.get(key)
            if rec is None:
                raise HTTPException(400, f"{who} references unknown map '{key}'")
            return rec

        # -- commands: reuse by name in scope, else create
        command_ids: dict[str, str] = {}
        created_commands: list[dict] = []
        for c in defs.commands:
            existing = await _draft_find_command(db, c.name, target_pid)
            if existing is not None:
                command_ids[c.key] = existing.id
                created_commands.append({"key": c.key, "id": existing.id,
                                         "name": existing.name, "reused": True})
                continue
            _runner = await db.get(Runner, c.runner_id) if c.runner_id else None
            if c.runner_id and (_runner is None or _runner.revoked_at is not None
                                or _runner.status == "revoked"):
                raise HTTPException(400, f"command '{c.key}': the selected machine does not exist or is revoked")
            row = CommandDef(name=c.name.strip(), description=c.description, command=c.command,
                             timeout_s=c.timeout_s, runner_id=c.runner_id, project_id=target_pid)
            db.add(row)
            await db.flush()
            command_ids[c.key] = row.id
            created_commands.append({"key": c.key, "id": row.id, "name": row.name, "reused": False})
            _log(db, "command.created", "command", row.id,
                 {"name": row.name, "via": "flow-draft"})

        # -- agents: reuse by name in scope, else create with the full option set
        agent_ids: dict[str, str] = {}
        created_agents: list[dict] = []
        new_agent_ids: set[str] = set()
        asked_effort = {a.key: a.effort for a in defs.agents}
        env_sets = (await db.execute(sa.select(EnvSet).where(flow_draft.shown(EnvSet, "env"))
                                     .order_by(EnvSet.name))).scalars().all()
        for a in defs.agents:
            existing = await _draft_find_agent(db, a.name, target_pid)
            if existing is not None:
                if a.attach_maps and a.map_keys:
                    skill = existing.skill_prompt or ""
                    files = agent_files.clean_refs(existing.files)
                    present = {(f["batch"], f["path"]) for f in files}
                    changed = False
                    for mk in a.map_keys:
                        rec = map_rec(mk, f"agent '{a.key}'")
                        section = _draft_map_section(rec)
                        if section not in skill:
                            skill = _append_section(skill, section)
                            changed = True
                        if (rec["ref"]["batch"], rec["ref"]["path"]) not in present:
                            files.append(rec["ref"])
                            present.add((rec["ref"]["batch"], rec["ref"]["path"]))
                            changed = True
                        if a.name not in rec["used_by"]:
                            rec["used_by"].append(a.name)
                    if changed:
                        caps = dict(existing.capabilities or {})
                        if files and not caps.get("ingest"):
                            caps["ingest"] = {"folder": ""}
                        existing.skill_prompt = skill
                        existing.files = files
                        existing.capabilities = caps
                        db.add(existing)
                        await db.flush()
                        _log(db, "agent.updated", "agent", existing.id,
                             {"via": "flow-draft", "maps": list(a.map_keys)})
                        await db.flush()
                        await versions.record_version(
                            db, "agent", existing.id,
                            await versions.agent_payload(db, existing), source="update")
                        warnings.append(f"agent '{a.name}': maps {', '.join(a.map_keys)} "
                                        "were appended to the existing definition")
                else:
                    for mk in a.map_keys:
                        map_rec(mk, f"agent '{a.key}'")
                        warnings.append(
                            f"agent '{a.name}' already exists — map '{mk}' was not added "
                            "to its definition (reference it on the node instead)")
                agent_ids[a.key] = existing.id
                created_agents.append({"key": a.key, "id": existing.id,
                                       "name": existing.name, "reused": True})
                continue
            if a.engine not in engine_names():
                raise HTTPException(400, f"agent '{a.key}': unknown engine: {a.engine}")
            if a.engine == "custom" and not str((a.engine_opts or {}).get("command") or "").strip():
                raise HTTPException(422, f"agent '{a.key}': the custom engine needs a command")
            _runner = await db.get(Runner, a.runner_id) if a.runner_id else None
            if a.runner_id and (_runner is None or _runner.revoked_at is not None
                                or _runner.status == "revoked"):
                raise HTTPException(400, f"agent '{a.key}': the selected machine does not exist or is revoked")
            preset = a.permission_preset
            if preset == "autonomous" and not settings.allow_yolo:
                preset = "safe-edit"
                warnings.append(f"agent '{a.name}': \"No limits\" is not allowed (Settings → "
                                "Risky options) — created as 'safe-edit'")
            refs: list[dict] = []
            seen_refs: set[tuple[str, str]] = set()

            def add_ref(ref: dict, _refs=refs, _seen=seen_refs) -> None:
                sig = (ref["batch"], ref["path"])
                if sig not in _seen:
                    _seen.add(sig)
                    _refs.append(ref)

            batch = "att-" + uuid4().hex[:10]
            for f in a.files:
                bill(f.content, f"file '{f.path}'")
                add_ref(await _draft_stage(f.path, f.content, batch))
            skill = a.skill_prompt
            for mk in a.map_keys:
                rec = map_rec(mk, f"agent '{a.key}'")
                add_ref(rec["ref"])
                rec["used_by"].append(a.name)
                skill = _append_section(skill, _draft_map_section(rec))
            caps = dict(a.capabilities or {})
            if refs and not caps.get("ingest"):
                caps["ingest"] = {"folder": ""}
            # The ones found by name first: a later set wins, so what was asked for
            # by id, or comes with the draft, has the last word.
            env_ids = env_match.matching(env_sets, a.engine, a.name) if a.auto_env else []
            for asked in dict.fromkeys(a.env_set_ids):
                eid = env_match.find(env_sets, asked)
                if eid is None:
                    warnings.append(f"agent '{a.name}': env set '{asked}' does not exist or is "
                                    "archived — it was skipped")
                    continue
                if eid in env_ids:
                    env_ids.remove(eid)
                env_ids.append(eid)
            for es in a.env_sets:
                eset = (await db.execute(sa.select(EnvSet).where(
                    sa.func.lower(EnvSet.name) == es.name.strip().lower()))).scalars().first()
                if eset is None:
                    eset = EnvSet(name=es.name.strip(), description=es.description)
                    db.add(eset)
                    await db.flush()
                has_values, kept = False, []
                for v in es.vars:
                    vkey = v.key.strip()
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", vkey):
                        raise HTTPException(
                            400, f"agent '{a.key}': invalid env var name {vkey!r}")
                    var = (await db.execute(
                        sa.select(EnvVar).where(EnvVar.env_set_id == eset.id,
                                                EnvVar.key == vkey))).scalars().first()
                    if var is not None and var.value_enc:   # a saved key is the user's
                        if v.value:
                            kept.append(vkey)
                        continue
                    if var is None:
                        var = EnvVar(env_set_id=eset.id, key=vkey)
                        db.add(var)
                    if v.value:
                        var.value_enc = encrypt(v.value)
                        var.preview = preview(v.value)
                        has_values = True
                    var.is_secret = v.is_secret
                await db.flush()
                if has_values:
                    warnings.append(f"env set '{es.name}' was created with values from the draft")
                if kept:
                    warnings.append(f"env set '{es.name}' already has {', '.join(kept)} — "
                                    "the saved values were kept")
                if eset.id not in env_ids:
                    env_ids.append(eset.id)
            slug = _slugify(a.name)
            if (await db.execute(sa.select(Agent).where(Agent.slug == slug))).scalars().first():
                slug = f"{slug}-{int(utcnow().timestamp()) % 10000}"
            agent = Agent(
                name=a.name, slug=slug, description=a.description, emoji=a.emoji,
                color=a.color, engine=a.engine, model=a.model, effort=a.effort or body.effort,
                system_prompt=a.system_prompt, skill_prompt=skill,
                project_id=target_pid, working_dir=a.working_dir, permission_preset=preset,
                isolate_worktree=a.isolate_worktree, max_turns=a.max_turns,
                max_budget_usd=a.max_budget_usd, turn_timeout_s=a.turn_timeout_s,
                concurrency_limit=a.concurrency_limit, engine_opts=a.engine_opts or {},
                runner_id=a.runner_id, approval_bridge=a.approval_bridge,
                capabilities=caps, files=refs)
            db.add(agent)
            await db.flush()
            for position, eid in enumerate(env_ids):
                db.add(AgentEnvSet(agent_id=agent.id, env_set_id=eid, position=position))
            _log(db, "agent.created", "agent", agent.id,
                 {"engine": agent.engine, "via": "flow-draft"})
            await db.flush()
            await versions.record_version(
                db, "agent", agent.id, await versions.agent_payload(db, agent), source="create")
            agent_ids[a.key] = agent.id
            new_agent_ids.add(agent.id)
            created_agents.append({"key": a.key, "id": agent.id, "name": agent.name, "reused": False})

        # -- rewrite node references; node-level maps render into step prompts
        rewritten: list[dict] = []
        for raw in body.flow.nodes:
            node = dict(raw)
            key = str(node.get("key") or "").strip()
            if not key:
                continue
            if node.get("agent_key"):
                aid = agent_ids.get(str(node["agent_key"]))
                if not aid:
                    raise HTTPException(
                        400, f"node '{key}': unknown agent_key {node['agent_key']!r}")
                node["agent_id"] = aid
            # Effort: the step's own, else what was asked for its agent, else for the whole
            # flow. A new agent carries it itself and the step follows; one that was there
            # before is not changed, so the step holds the level.
            own = clean_effort(node.pop("effort", None))
            if (node.get("kind") or "agent") == "agent":
                if not own and node.get("agent_id") not in new_agent_ids:
                    own = asked_effort.get(str(node.get("agent_key") or ""), "") or body.effort
                if own:
                    node["effort"] = own
            node.pop("agent_key", None)
            if node.get("command_key"):
                cid = command_ids.get(str(node["command_key"]))
                if not cid:
                    raise HTTPException(
                        400, f"node '{key}': unknown command_key {node['command_key']!r}")
                node["command_id"] = cid
                node.pop("command_key", None)
            node_maps = [str(mk) for mk in (node.get("map_keys") or [])]
            for mk in node_maps:
                map_rec(mk, f"node '{key}'")
            if node_maps and node.get("agent_id") and node["agent_id"] not in new_agent_ids:
                # Existing agent (catalog member or reused): the definition stays
                # untouched; this step's prompt carries the map instead.
                extra = "\n\n".join(_draft_map_section(maps_by_key[mk]) for mk in node_maps)
                node["prompt"] = _append_section(str(node.get("prompt") or ""), extra)
                ag = await db.get(Agent, node["agent_id"])
                for mk in node_maps:
                    if ag and ag.name not in maps_by_key[mk]["used_by"]:
                        maps_by_key[mk]["used_by"].append(ag.name)
            rewritten.append(node)

        # -- targeted graph validation (the apply is atomic: fail before insert)
        # What normalisation is about to drop is reported, never hidden.
        dropped = dropped_items(rewritten, body.flow.edges)
        graph = _graph(rewritten, body.flow.edges, body.flow.groups, body.flow.inputs)
        problems: list[str] = []
        agent_rows: dict[str, Agent] = {}
        aids = {n["agent_id"] for n in graph["nodes"] if n.get("agent_id")}
        if aids:
            for ag in (await db.execute(
                    sa.select(Agent).where(Agent.id.in_(aids)))).scalars().all():
                agent_rows[ag.id] = ag
        command_rows: dict[str, CommandDef] = {}
        cids = {n["command_id"] for n in graph["nodes"] if n.get("command_id")}
        if cids:
            for cmd in (await db.execute(
                    sa.select(CommandDef).where(CommandDef.id.in_(cids)))).scalars().all():
                command_rows[cmd.id] = cmd
        owners: set[str] = set()
        for n in graph["nodes"]:
            kind = n.get("kind") or "agent"
            if kind == "agent":
                ag = agent_rows.get(n.get("agent_id") or "")
                if n.get("agent_id") and ag is None:
                    problems.append(f"node '{n['key']}': the referenced agent does not exist")
                elif ag is not None:
                    if ag.project_id:
                        owners.add(ag.project_id)
                    if target_pid and ag.project_id and ag.project_id != target_pid:
                        problems.append(f"node '{n['key']}': the agent belongs to another project")
            elif kind == "script":
                if n.get("command_id"):
                    cmd = command_rows.get(n["command_id"])
                    if cmd is None:
                        problems.append(f"node '{n['key']}': the referenced command does not exist")
                    elif target_pid and cmd.project_id and cmd.project_id != target_pid:
                        problems.append(f"node '{n['key']}': the command belongs to another project")
            elif kind in ("subflow", "foreach") and n.get("flow_id") \
                    and await db.get(Flow, n["flow_id"]) is None:
                problems.append(f"node '{n['key']}': the referenced flow does not exist")
        if not target_pid and len(owners) > 1:
            problems.append("this global flow uses agents of different projects — "
                            "one run works in one project; use global agents")
        # The pure structural core (flows/validate.py) — presence, unknown
        # kinds, cycles, decision cases, max_iterations — shared with the
        # read-only validate endpoint and mirrored in the JS draft card.
        problems.extend(validate_graph_structure(graph))
        # Explicit geometry: a degenerate or overlapping layout is refused
        # here, not stored (unplaced drafts are laid out by the editor).
        problems.extend(layout_problems(body.flow.nodes, body.flow.edges))
        # ... and the geometry normalisation would silently rewrite: a
        # non-object position, disagreeing position/x-y forms, off-canvas
        # coordinates — the server recomputes nothing, it refuses to store
        # a picture the client did not actually send.
        problems.extend(_layout_consistency_problems(body.flow.nodes))
        if problems:
            raise HTTPException(400, "; ".join(problems))

        source = await db.get(ChatSession, body.session_id) if body.session_id else None
        flow = await _insert_flow(db, FlowIn(
            name=body.flow.name, description=body.flow.description, project_id=target_pid,
            nodes=rewritten, edges=body.flow.edges, groups=body.flow.groups,
            inputs=body.flow.inputs,
            files=body.flow.files, target_branch=body.flow.target_branch,
            max_cost_usd=body.flow.max_cost_usd), source_session_id=source.id if source else None)
        # Quality telemetry: only the whitelisted numbers/labels the client
        # measured (layout strategy, L4 metrics, repair rounds) — no text.
        quality = {key: body.draft_quality[key] for key in
                   ("strategy", "layout", "crossings", "overlaps", "fit_zoom",
                    "repair_rounds", "first_attempt")
                   if key in (body.draft_quality or {})}
        _log(db, "flow_draft.applied", "flow", flow["id"],
             {"agents": len(created_agents), "commands": len(created_commands),
              "maps": len(maps_by_key), "nodes": len(graph["nodes"]),
              "edges": len(graph["edges"]), "dropped": len(dropped),
              "lint_warnings": len(lint_graph(graph)), "quality": quality})
        return {"flow": flow,
                "created": {"agents": created_agents, "commands": created_commands,
                            "maps": [{"key": r["key"], "path": r["path"],
                                      "reused": bool(r.get("reused")),
                                      "used_by": r["used_by"]} for r in maps_by_key.values()]},
                "warnings": warnings, "dropped": dropped}


@router.post("/flow-draft/validate")
async def flow_draft_validate(body: DraftApplyIn):
    """Read-only draft check: the same blocking rules as apply, no writes.

    The card in the chat validates client-side first; this is the server's
    answer for the repair loop (and for drafts saved through other clients).
    `agent_key`/`command_key` resolve against the draft's own definitions;
    catalog ids are checked against the database. Definitions are not
    created, reused or staged.
    """
    if body.scope not in ("project", "global"):
        raise HTTPException(400, "scope must be 'project' or 'global'")
    draft = {"nodes": body.flow.nodes, "edges": body.flow.edges,
             "inputs": getattr(body.flow, "inputs", None),
             "definitions": {"agents": [a.model_dump() for a in body.definitions.agents],
                             "commands": [c.model_dump() for c in body.definitions.commands],
                             "maps": [m.model_dump() for m in body.definitions.maps]}}
    result = validate_draft(draft)
    errors = list(result["errors"])
    # The same explicit-geometry rules as apply: the repair loop must see an
    # overlapping or badly-ported layout before anything is written.
    errors.extend(layout_problems(body.flow.nodes, body.flow.edges))
    errors.extend(_layout_consistency_problems(body.flow.nodes))
    async with session_scope() as db:
        target_pid = None
        if body.scope == "project":
            target_pid = body.project_id or body.flow.project_id
            if not target_pid:
                raise HTTPException(400, "a project draft needs a target project")
            target_pid = await _checked_project(db, target_pid)
        agent_ids = {n.get("agent_id") for n in body.flow.nodes if n.get("agent_id")}
        command_ids = {n.get("command_id") for n in body.flow.nodes if n.get("command_id")}
        agents = {}
        if agent_ids:
            agents = {a.id: a for a in (await db.execute(
                sa.select(Agent).where(Agent.id.in_(agent_ids)))).scalars().all()}
        commands = {}
        if command_ids:
            commands = {c.id: c for c in (await db.execute(
                sa.select(CommandDef).where(CommandDef.id.in_(command_ids)))).scalars().all()}
        for node in body.flow.nodes:
            if not isinstance(node, dict) or not str(node.get("key") or "").strip():
                continue
            key = str(node["key"]).strip()
            if node.get("agent_id") and node["agent_id"] not in agents:
                errors.append(f"node '{key}': the referenced agent does not exist")
            elif node.get("agent_id") and target_pid and agents[node["agent_id"]].project_id \
                    and agents[node["agent_id"]].project_id != target_pid:
                errors.append(f"node '{key}': the agent belongs to another project")
            if node.get("command_id") and node["command_id"] not in commands:
                errors.append(f"node '{key}': the referenced command does not exist")
            elif node.get("command_id") and target_pid and commands[node["command_id"]].project_id \
                    and commands[node["command_id"]].project_id != target_pid:
                errors.append(f"node '{key}': the command belongs to another project")
            if node.get("kind") in ("subflow", "foreach") and node.get("flow_id") \
                    and await db.get(Flow, node["flow_id"]) is None:
                errors.append(f"node '{key}': the referenced flow does not exist")
    return {"ok": not errors, "errors": errors, "warnings": result["warnings"],
            "dropped": dropped_items(body.flow.nodes, body.flow.edges)}


@router.post("/flow-draft/skeleton-validate")
async def flow_draft_skeleton_validate(body: dict):
    """Read-only phase-1 check for a two-phase draft: shape only, no writes.

    The chat validates the skeleton between the two phases so a bad shape
    never reaches the fill turn. `flow_draft.validate_skeleton` is the same
    check `create_turn` runs on a `draft_phase: "fill"` turn, so a skeleton
    accepted here is accepted there. Accepts `{skeleton: <draft>}` (the
    `draft_skeleton` shape) or a bare draft object.
    """
    skeleton = body.get("skeleton") if isinstance(body, dict) and "skeleton" in body else body
    problems = flow_draft.validate_skeleton(skeleton)
    nodes = skeleton.get("nodes") if isinstance(skeleton, dict) else None
    node_count = len(nodes) if isinstance(nodes, list) else 0
    return {"ok": not problems, "errors": problems, "node_count": node_count,
            "needs_two_phase": flow_draft.needs_two_phase(node_count)}


@router.get("/flows/{flow_id}")
async def get_flow(flow_id: str):
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        row = (await with_marks(db, "flow", [await tag_svc.with_tags(
            db, _rows(flow), "flow", flow.id)]))[0]
        chat = await db.get(ChatSession, flow.source_session_id) if flow.source_session_id else None
        row["source_chat"] = {"id": chat.id, "title": chat.title} if chat else None
        return row


@router.patch("/flows/{flow_id}")
async def update_flow(flow_id: str, body: FlowIn):
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        await require_writable(db, "flow", flow_id)
        if body.tag_ids is not None:
            await tag_svc.require_tags_exist(db, body.tag_ids)   # 404 before any mutation
            await require_tag_ids(db, body.tag_ids)
        flow.name = body.name
        flow.description = body.description
        flow.target_branch = (body.target_branch or "").strip()[:200]
        if "max_cost_usd" in body.model_fields_set:
            flow.max_cost_usd = body.max_cost_usd
        # An explicit null makes the flow global; a body without the key keeps it.
        if "project_id" in body.model_fields_set:
            flow.project_id = await _checked_project(db, body.project_id)
        flow.files, nodes = agent_files.flow_files(
            flow.files if body.files is None else body.files, body.nodes)
        # An omitted `inputs` key keeps the declarations the flow already has.
        flow.graph = _graph(nodes, body.edges, body.groups,
                            body.inputs if "inputs" in body.model_fields_set
                            else (flow.graph or {}).get("inputs"))
        if body.tag_ids is not None:
            await tag_svc.set_entity_tags(db, "flow", flow.id, body.tag_ids)
        _log(db, "flow.updated", "flow", flow.id)
        await db.flush()
        # A tag-only PATCH never changes the payload, so record_version's
        # hash check keeps it from burning a DefinitionVersion.
        await versions.record_version(db, "flow", flow.id, versions.flow_payload(flow))
        return (await with_marks(db, "flow", [await tag_svc.with_tags(
            db, _rows(flow), "flow", flow.id)]))[0]
        if body.tag_ids is not None:
            await set_entity_tags(db, "flow", flow.id, body.tag_ids)
        # A tag-only PATCH leaves the payload unchanged, so record_version
        # dedupes it away instead of burning a version.
        await versions.record_version(db, "flow", flow.id, versions.flow_payload(flow))
        return await embed_tags(db, _rows(flow), "flow", flow.id)


@router.patch("/flows/{flow_id}/project")
async def move_flow(flow_id: str, body: ProjectMoveIn):
    """Move a flow to another project (or to Global with a null project) —
    the bulk-selection action; the graph itself is untouched."""
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        await require_writable(db, "flow", flow_id)
        flow.project_id = await _checked_project(db, body.project_id)
        _log(db, "flow.moved", "flow", flow.id, {"project_id": flow.project_id})
        await db.flush()
        await versions.record_version(db, "flow", flow.id, versions.flow_payload(flow))
        return (await with_marks(db, "flow", [await tag_svc.with_tags(
            db, _rows(flow), "flow", flow.id)]))[0]


# --------------------------------------------------------------------------- #
#  Delete impact / purge (shared helper: services/run_cleanup.py)
# --------------------------------------------------------------------------- #
async def _subtree_run_ids(db, root_id: str) -> list[str]:
    """A run plus every descendant spawned via `parent_run_id` (sub-flows)."""
    seen: list[str] = []
    frontier = [root_id]
    while frontier:
        nxt = (await db.execute(sa.select(FlowRun.id).where(
            FlowRun.parent_run_id.in_(frontier)))).scalars().all()
        frontier = [r for r in nxt if r not in seen and r not in frontier]
        seen.extend(frontier)
    return [root_id, *seen]


async def _flow_run_ids(db, flow_id: str) -> list[str]:
    """Every run of a flow, with the sub-flow runs its runs spawned."""
    roots = (await db.execute(sa.select(FlowRun.id).where(
        FlowRun.flow_id == flow_id))).scalars().all()
    ids: list[str] = []
    for root in roots:
        for rid in await _subtree_run_ids(db, root):
            if rid not in ids:
                ids.append(rid)
    return ids


async def _db_counts(db, run_ids: list[str]) -> dict:
    if not run_ids:
        return {"flow_runs": 0, "node_runs": 0, "turns": 0, "sessions": 0}
    nodes = (await db.execute(sa.select(NodeRun).where(
        NodeRun.flow_run_id.in_(run_ids)))).scalars().all()
    node_ids = [n.id for n in nodes]
    turns = (await db.execute(sa.select(Turn).where(
        Turn.node_run_id.in_(node_ids)))).scalars().all() if node_ids else []
    sessions = {n.session_id for n in nodes if n.session_id}
    sessions |= {t.session_id for t in turns if t.session_id}
    return {"flow_runs": len(run_ids), "node_runs": len(nodes),
            "turns": len(turns), "sessions": len(sessions)}


def _merge_impacts(impacts: list[dict]) -> dict:
    merged: dict = {"worktrees": [], "branches": [], "files": [],
                    "merge_conflicts": [], "shared_with": [], "warnings": [],
                    "skipped": []}
    by_path, by_name = {}, {}
    for impact in impacts:
        for entry in impact.get("worktrees") or []:
            cur = by_path.setdefault(entry["path"], dict(entry))
            if entry.get("skipped"):
                cur["skipped"] = True
            for key in ("sources", "owners", "shared_with"):
                for value in entry.get(key) or []:
                    if value not in cur[key]:
                        cur[key].append(value)
        for entry in impact.get("branches") or []:
            cur = by_name.setdefault(entry["name"], dict(entry))
            if entry.get("skipped"):
                cur["skipped"] = True
            for key in ("sources", "owners", "shared_with"):
                for value in entry.get(key) or []:
                    if value not in cur[key]:
                        cur[key].append(value)
        for entry in impact.get("files") or []:
            if entry["path"] not in {f["path"] for f in merged["files"]}:
                merged["files"].append(dict(entry))
        for conflict in impact.get("merge_conflicts") or []:
            if conflict not in merged["merge_conflicts"]:
                merged["merge_conflicts"].append(conflict)
        for value in impact.get("shared_with") or []:
            if value not in merged["shared_with"]:
                merged["shared_with"].append(value)
        for warning in impact.get("warnings") or []:
            if warning not in merged["warnings"]:
                merged["warnings"].append(warning)
    merged["worktrees"] = list(by_path.values())
    merged["branches"] = list(by_name.values())
    for entry in merged["worktrees"]:
        if entry["skipped"] and not any(s.get("path") == entry["path"]
                                        for s in merged["skipped"]):
            merged["skipped"].append({"kind": "worktree", "path": entry["path"],
                                      "reason": "shared-with-live-run",
                                      "shared_with": list(entry["shared_with"])})
    for entry in merged["branches"]:
        if entry["skipped"] and not any(s.get("name") == entry["name"]
                                        for s in merged["skipped"]):
            merged["skipped"].append({"kind": "branch", "name": entry["name"],
                                      "reason": "shared-with-live-run",
                                      "shared_with": list(entry["shared_with"])})
    return merged


async def _mark_plan_shared(db, impact: dict, run_ids: list[str]) -> dict:
    """Worktrees/branches a plan owns stay put when one of its steps is deleted.

    The helper only blocks *live* sharers; a finished plan's other steps still
    point at the same worktree, so a plan-referenced path/branch is always
    skipped here, with a warning.
    """
    plans: dict[str, dict] = {}
    for run_id in run_ids:
        run = await db.get(FlowRun, run_id)
        plan_id = ((run.context or {}).get("plan_run_id") if run else None)
        if plan_id and plan_id not in plans:
            plan = await db.get(PlanRun, plan_id)
            if plan:
                plans[plan_id] = plan.context or {}
    for plan_id, ctx in plans.items():
        for entry in impact.get("worktrees") or []:
            if ctx.get("worktree_path") and entry["path"] == ctx["worktree_path"] \
                    and not entry.get("skipped"):
                entry["skipped"] = True
                if plan_id not in entry["shared_with"]:
                    entry["shared_with"].append(plan_id)
                impact["skipped"].append({"kind": "worktree", "path": entry["path"],
                                          "reason": "plan-shared",
                                          "shared_with": [plan_id]})
                impact["warnings"].append(
                    f"worktree {entry['path']} is shared with plan run "
                    f"{plan_id} — skipped")
        for entry in impact.get("branches") or []:
            if ctx.get("worktree_branch") and entry["name"] == ctx["worktree_branch"] \
                    and not entry.get("skipped"):
                entry["skipped"] = True
                if plan_id not in entry["shared_with"]:
                    entry["shared_with"].append(plan_id)
                impact["skipped"].append({"kind": "branch", "name": entry["name"],
                                          "reason": "plan-shared",
                                          "shared_with": [plan_id]})
                impact["warnings"].append(
                    f"branch {entry['name']} is shared with plan run "
                    f"{plan_id} — skipped")
    return impact


async def _collect_impact(db, run_ids: list[str]) -> dict:
    impacts = [await run_cleanup.collect_delete_impact_async(db, flow_run_id=rid)
               for rid in run_ids]
    return await _mark_plan_shared(db, _merge_impacts(impacts), run_ids)


async def _purge_after_commit(impact: dict, message: str) -> dict:
    """Commit uncommitted work in each worktree, then purge the disk artefacts.

    Called only after the DB delete has committed (session_scope exit).
    """
    for entry in impact.get("worktrees") or []:
        if entry.get("skipped") or not Path(entry.get("path") or "").is_dir():
            continue
        with contextlib.suppress(Exception):
            author = await worktrees.resolve_author(entry["path"])
            await worktrees.commit_all(entry["path"], message, author=author)
    return await run_cleanup.purge_artifacts(impact)


@router.get("/flows/{flow_id}/delete-impact")
async def flow_delete_impact(flow_id: str):
    async with session_scope() as db:
        if await db.get(Flow, flow_id) is None:
            raise HTTPException(404, "flow does not exist")
        run_ids = await _flow_run_ids(db, flow_id)
        impact = await _collect_impact(db, run_ids)
        counts = await _db_counts(db, run_ids)
    return {"kind": "flow", "id": flow_id, "run_ids": run_ids, "db": counts, **impact}


@router.delete("/flows/{flow_id}")
async def delete_flow(flow_id: str, purge: bool = False):
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        await require_writable(db, "flow", flow_id)
        run_ids = await _flow_run_ids(db, flow_id)
        impact = await _collect_impact(db, run_ids) if purge else None
        # The node sessions/turns of its runs go with the flow (the run rows
        # cascade from Flow, but sessions/turns have no such cascade).
        nodes = (await db.execute(sa.select(NodeRun).where(
            NodeRun.flow_run_id.in_(run_ids)))).scalars().all() if run_ids else []
        node_ids = [n.id for n in nodes]
        session_ids = sorted({n.session_id for n in nodes if n.session_id} | set(
            (await db.execute(sa.select(Turn.session_id).where(
                Turn.node_run_id.in_(node_ids)))).scalars()) if node_ids else [])
        for session_id in session_ids:
            session = await db.get(ChatSession, session_id)
            if session:
                await purge_entity_tags(db, "session", session_id)
                await db.delete(session)
        if node_ids:
            for turn in (await db.execute(sa.select(Turn).where(
                    Turn.node_run_id.in_(node_ids)))).scalars().all():
                await db.delete(turn)
            for node_run in (await db.execute(sa.select(NodeRun).where(
                    NodeRun.id.in_(node_ids)))).scalars().all():
                await db.delete(node_run)
        for run_id in run_ids:
            await purge_entity_tags(db, "run", run_id)
        await tag_svc.delete_entity_tags(db, "flow", flow.id)
        await purge_entity_tags(db, "flow", flow_id)
        await db.delete(flow)
    if purge:
        return {"ok": True, "purged": True,
                "purge": await _purge_after_commit(impact, commit_msg.step_message(
                    flow_name="flow", node_label="save work before deleting flow",
                    node_key="cleanup", run_id=flow_id))}
    return {"ok": True}


@router.post("/flows/{flow_id}/duplicate")
async def duplicate_flow(flow_id: str):
    """A copy of the definition — the graph and the project, not the runs or triggers."""
    async with session_scope() as db:
        source = await db.get(Flow, flow_id)
        if not source:
            raise HTTPException(404, "flow does not exist")
        await require_writable(db, "flow", flow_id)
        taken = set((await db.execute(sa.select(Flow.name))).scalars().all())
        flow = Flow(name=copy_name(source.name, taken, 160),
                    description=source.description, project_id=source.project_id,
                    graph=copy.deepcopy(source.graph or {}),
                    files=copy.deepcopy(source.files or []))
        db.add(flow)
        await db.flush()
        await notify_rules.set_rule(db, "flow", flow.id,
                                    await notify_rules.rule_of(db, "flow", source.id))
        _log(db, "flow.duplicated", "flow", flow.id, {"from": source.id})
        await versions.record_version(
            db, "flow", flow.id, versions.flow_payload(flow),
            source="create", label="duplicate")
        return (await with_marks(db, "flow", [await tag_svc.with_tags(
            db, _rows(flow), "flow", flow.id)]))[0]
        return await embed_tags(db, _rows(flow), "flow", flow.id)


@router.post("/flows/{flow_id}/validate")
async def validate_flow(flow_id: str):
    """Graph consistency: cycles, missing agent, empty prompts, template typos."""
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        graph = flow.graph or {}
        nodes = {n["key"]: n for n in graph.get("nodes", [])}
        problems: list[str] = []

        # Conditional cycles are legal (order.conditional_cycle_problems);
        # unconditional ones are not. Decision cases / condition expressions are
        # checked exactly as at draft-apply time.
        problems.extend(conditional_cycle_problems(graph))
        problems.extend(decision_problems(graph))
        problems.extend(max_iterations_problems(graph))
        problems.extend(until_problems(graph))
        problems.extend(rivals_problems(graph))

        agents = {a.id: a for a in (await db.execute(sa.select(Agent))).scalars().all()}
        commands = {c.id: c for c in (await db.execute(
            sa.select(CommandDef))).scalars().all()}
        if not flow.project_id:
            owners = {agents[a].project_id for n in nodes.values() for a in step_agents(n)
                      if a in agents and agents[a].project_id}
            if len(owners) > 1:
                problems.append("this global flow uses agents of different projects — "
                                "one run works in one project; use global agents")
        for key, node in nodes.items():
            if node["kind"] == "agent":
                if not node.get("agent_id"):
                    problems.append(f"node '{key}': no agent assigned")
                elif any(a not in agents for a in step_agents(node)):
                    problems.append(f"node '{key}': the referenced agent does not exist")
                elif flow.project_id and any(
                        agents[a].project_id not in (None, "", flow.project_id)
                        for a in step_agents(node)):
                    # an agent bound to a project is usable only inside it
                    problems.append(f"node '{key}': the agent belongs to another project")
                if not (node.get("prompt") or "").strip():
                    problems.append(f"node '{key}': empty prompt template")
                if node.get("capabilities") is not None and not isinstance(
                        node.get("capabilities"), dict):
                    problems.append(f"node '{key}': capabilities must be an object")
            if node["kind"] == "script":
                if node.get("command_id"):
                    if node["command_id"] not in commands:
                        problems.append(
                            f"node '{key}': the referenced command does not exist")
                    elif (flow.project_id and commands[node["command_id"]].project_id
                          and commands[node["command_id"]].project_id != flow.project_id):
                        problems.append(
                            f"node '{key}': the command belongs to another project")
                elif not (node.get("command") or "").strip():
                    problems.append(f"node '{key}': no command")

        # Sub-flow calls are not graph edges, so recursion would only show up as
        # a hung run — walk the sub-flow references of every flow and refuse a
        # target that leads back here.
        all_flows = (await db.execute(sa.select(Flow))).scalars().all()
        flow_ids = {f.id for f in all_flows}
        sub_targets: dict[str, list[str]] = {}
        for other in all_flows:
            for n in ((other.graph or {}).get("nodes") or []):
                if n.get("kind") == "subflow" and n.get("flow_id"):
                    sub_targets.setdefault(other.id, []).append(
                        str(n["flow_id"]))

        def leads_back(start: str) -> bool:
            seen, stack = {start}, [start]
            while stack:
                cur = stack.pop()
                if cur == flow.id:
                    return True
                for nxt in sub_targets.get(cur, []):
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            return False

        for key, node in nodes.items():
            if node.get("kind") != "subflow":
                continue
            target = str(node.get("flow_id") or "")
            if node.get("inputs") is not None and not isinstance(
                    node.get("inputs"), dict):
                problems.append(f"node '{key}': inputs must be a mapping")
            if not target:
                problems.append(f"node '{key}': no sub-flow selected")
            elif target == flow.id:
                problems.append(f"node '{key}': the sub-flow is this flow itself")
            elif target not in flow_ids:
                problems.append(f"node '{key}': the referenced flow does not exist")
            elif leads_back(target):
                problems.append(
                    f"node '{key}': the sub-flow leads back to this flow "
                    f"(recursion)")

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

        # Fan-out: the items expression must render to a JSON list with the
        # test context (a typo would otherwise only fail at run time), and
        # max_parallel is bounded 1-10 (the engine clamps too - the graph
        # should say so before anyone presses Run).
        for key, node in nodes.items():
            if node.get("kind") != "foreach":
                continue
            raw_items = node.get("items")
            if isinstance(raw_items, list):
                pass                      # a literal list needs no rendering
            else:
                expr = str(raw_items or "").strip()
                if not expr:
                    problems.append(f"node '{key}': no items expression")
                else:
                    template = expr if "{{" in expr else "{{ " + expr + " }}"
                    try:
                        rendered = render(template, ctx, strict=False)
                        parsed = json.loads(rendered)
                        if not isinstance(parsed, list):
                            problems.append(
                                f"node '{key}': items expression must produce "
                                f"a list")
                    except Exception as exc:  # noqa: BLE001
                        problems.append(f"node '{key}': items expression: {exc}")
            mp = node.get("max_parallel", 1)
            if not isinstance(mp, int) or isinstance(mp, bool) or not 1 <= mp <= 10:
                problems.append(f"node '{key}': max_parallel must be between 1 and 10")
            problems.extend(item_limit_problems(key, node))
            if node.get("inputs") is not None and not isinstance(
                    node.get("inputs"), dict):
                problems.append(f"node '{key}': inputs must be a mapping")
        return {"ok": not problems, "problems": problems}


@router.post("/flows/{flow_id}/run-form")
async def flow_run_form(flow_id: str, body: RunFormIn | None = None):
    """What the Run window asks for: [[KEY]] values by step, and the flow's files."""
    body = body or RunFormIn()
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        return await run_check.form(db, [(flow, {})], body.inputs,
                                    run_check.clean_vars(body.vars))


# --------------------------------------------------------------------------- #
#  Run marks (the human `mark_status`, separate from the execution `status`)
# --------------------------------------------------------------------------- #
def _run_row(run: FlowRun) -> dict:
    """`_rows` for a run, with its mark and git status normalized: a run
    stored without one (or with an unknown value) is reported as `not-run`
    / `not-merged`, never as an error."""
    row = _rows(run)
    row["mark_status"] = normalize_mark_status(run.mark_status)
    row["git_status"] = normalize_git_status(run.git_status)
    return row


def _mark_status_condition(value: str):
    """The `mark_status` filter as a WHERE clause. `not-run` also catches rows
    stored with no/unknown mark, so legacy runs land in the default bucket."""
    if value == "not-run":
        return sa.or_(
            FlowRun.mark_status.is_(None),
            FlowRun.mark_status == "not-run",
            ~FlowRun.mark_status.in_(MARK_STATUSES),
        )
    return FlowRun.mark_status == value


def _scoped_runs_stmt(flow_id, project_id):
    """The flow/project scope of the runs list — shared by the list and the
    mark-status counts so both always agree on what is in scope."""
    stmt = sa.select(FlowRun)
    flow_ids = [flow_id] if isinstance(flow_id, str) else (flow_id or [])
    if flow_ids:
        stmt = stmt.where(FlowRun.flow_id.in_(flow_ids))
    if project_id == "global":
        stmt = stmt.where(FlowRun.project_id.is_(None))
    elif project_id:
        # Runs carry a snapshot of the project too, but the flow's project is
        # the source of truth (a run of a legacy row may have none).
        flow_ids = sa.select(Flow.id).where(Flow.project_id == project_id)
        stmt = stmt.where(sa.or_(FlowRun.project_id == project_id,
                                 FlowRun.flow_id.in_(flow_ids)))
    return stmt


@router.post("/flows/{flow_id}/runs")
async def run_flow(flow_id: str, body: FlowRunIn):
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if not flow:
            raise HTTPException(404, "flow does not exist")
        # A project's flow runs in its project; a global one where the caller says.
        project_id = flow.project_id or await _checked_project(db, body.project_id)
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        try:
            files = await run_files.for_run(
                db, body.files.model_dump() if body.files else None, flow.graph)
        except run_files.RunFilesError as exc:
            raise HTTPException(400, str(exc)) from None
        typed = run_check.clean_vars(body.vars)
        if problem := await run_check.refusal(db, flow, body.inputs, typed):
            raise HTTPException(400, problem)
        # A run-level target branch wins; otherwise the flow's default applies.
        target_branch = (body.target_branch or "").strip() or \
            (flow.target_branch or "").strip()
        if body.merge_on_finish and not target_branch:
            raise HTTPException(400, "merge_on_finish needs a target branch "
                                     "(set one on the flow or in the Run dialog)")
        # Per-agent isolation and auto-merge both need a run worktree, so they
        # imply whole-run isolation — enforced here, not only in the dialog.
        flow_run = FlowRun(flow_id=flow.id, project_id=project_id, status="pending",
                           inputs=body.inputs,
                           context={"isolate": bool(body.isolate or body.isolate_agents
                                                    or body.merge_on_finish)}
                           | ({"isolate_agents": True} if body.isolate_agents else {})
                           | ({"merge_on_finish": True} if body.merge_on_finish else {})
                           | ({"target_branch": target_branch} if target_branch else {})
                           | ({"files": files} if files else {})
                           | ({"vars": typed} if typed else {}),
                           started_at=utcnow())
        db.add(flow_run)
        _log(db, "flow_run.started", "flow_run", flow_run.id, {"flow": flow.name})
        await db.flush()
        if body.tag_ids is not None:
            await set_entity_tags(db, "run", flow_run.id, body.tag_ids)
        if body.notify:
            await notify_rules.set_rule(db, "run", flow_run.id, body.notify.said())
        await versions.stamp_run(db, flow_run, flow)
        await db.flush()
        row = await embed_tags(db, _run_row(flow_run), "run", flow_run.id)
    supervisor.launch(row["id"])
    return row


@router.get("/flow-runs/mark-status-counts")
async def mark_status_counts(flow_id: list[str] | None = Query(default=None),
                             project_id: str | None = None,
                             tag_ids: list[str] | None = Query(default=None),
                             archived: bool | None = None):
    """How many in-scope runs carry each human mark (`all` plus one key per
    mark) — the numbers on the runs list's status filter. Counted over the
    whole scope, not the page the list shows, so the marks always sum to `all`."""
    if not isinstance(tag_ids, list):
        tag_ids = None
    async with session_scope() as db:
        stmt = _scoped_runs_stmt(flow_id, project_id)
        if tag_ids is not None:
            stmt = await filter_by_tags(db, stmt, "run", tag_ids)
        stmt = only_archived(stmt, "run", archived)
        marks = (await db.execute(
            stmt.with_only_columns(FlowRun.mark_status)
        )).scalars().all()
    counts = dict.fromkeys(MARK_STATUSES, 0)
    for mark in marks:
        counts[normalize_mark_status(mark)] += 1
    return {"all": len(marks), **counts}


@router.get("/flow-runs")
async def list_flow_runs(flow_id: list[str] | None = Query(default=None), limit: int = 50,
                         project_id: str | None = None,
                         mark_status: str | None = None,
                         tag_ids: list[str] | None = Query(default=None),
                         status: list[str] | None = Query(default=None),
                         latest: bool = False, archived: bool | None = None,
                         progress: bool = False):
    """Runs of one flow (or several, `?flow_id=a&flow_id=b`), or of every flow
    of one project (the project filter), optionally narrowed to one human
    mark (`mark_status`, models.MARK_STATUSES), tags (`tag_ids`, OR) and/or
    execution states (`status`, repeatable, OR). `archived` keeps only the
    archived ones (true) or the others (false); without it both come.

    `latest=true` answers with one run per flow, its newest — what the list of
    flows shows. `limit` does not apply then: a flow last run long ago must
    not look like one that never ran.

    `progress=true` adds `steps` to every run that has not ended: how far it got.

    `Query(...)` on `flow_id` is load-bearing: a bare `list[str]` annotation is
    taken as a request body by FastAPI, and the parameter then silently
    disappears from this GET route."""
    if mark_status is not None and mark_status not in MARK_STATUSES:
        raise HTTPException(400, f"unknown mark status: {mark_status!r}")
    # A direct coroutine call sees the Query default, not None.
    if not isinstance(tag_ids, list):
        tag_ids = None
    if not isinstance(status, list):
        status = None
    async with session_scope() as db:
        stmt = _scoped_runs_stmt(flow_id, project_id)
        if latest:
            ranked = stmt.with_only_columns(
                FlowRun.id, sa.func.row_number().over(
                    partition_by=FlowRun.flow_id,
                    order_by=(FlowRun.created_at.desc(), FlowRun.id)).label("place")).subquery()
            stmt = stmt.where(FlowRun.id.in_(
                sa.select(ranked.c.id).where(ranked.c.place == 1)))
        if status:
            stmt = stmt.where(FlowRun.status.in_(status))
        if mark_status is not None:
            stmt = stmt.where(_mark_status_condition(mark_status))
        if tag_ids is not None:
            stmt = await filter_by_tags(db, stmt, "run", tag_ids)
        stmt = only_archived(stmt, "run", archived)
        stmt = stmt.order_by(FlowRun.created_at.desc())
        if not latest:
            stmt = stmt.limit(limit)
        rows = (await db.execute(stmt)).scalars().all()
        tags_by_id = await embed_many(db, "run", [r.id for r in rows])
        steps = await _progress(db, [r for r in rows if r.finished_at is None]) if progress else {}
        return await with_marks(db, "run", [
            {**_run_row(r), "tags": tags_by_id.get(r.id, []),
             **({"steps": steps.get(r.id, [])} if progress else {})} for r in rows])


async def _progress(db, runs: list[FlowRun]) -> dict[str, list[dict]]:
    """The steps of each run with their names and states: first those that started, as
    they started, then the ones still to come, as the flow is drawn."""
    if not runs:
        return {}
    by_run: dict[str, list[NodeRun]] = {}
    for node in (await db.execute(sa.select(NodeRun).where(
            NodeRun.flow_run_id.in_([r.id for r in runs])))).scalars():
        by_run.setdefault(node.flow_run_id, []).append(node)
    out = {}
    for run in runs:
        nodes = (await versions.graph_for_run(db, run)).get("nodes") or []
        place = {n.get("key"): (i, n.get("label") or n.get("key")) for i, n in enumerate(nodes)}

        def order(node, place=place):
            began = node.started_at or node.finished_at
            return (began is None, began.timestamp() if began else 0, place.get(node.node_key, (999,))[0])
        out[run.id] = [{"key": n.node_key, "label": place.get(n.node_key, (0, n.node_key))[1],
                        "status": n.status} for n in sorted(by_run.get(run.id, []), key=order)]
    return out


async def _cost_row(db, run: FlowRun) -> dict:
    """What the run cost so far and, for a run of its own, how much it may."""
    cost = await run_cost(db, run.id)
    if not run.parent_run_id:
        state = await budgets.run_state(db, run.id)
        cost["limit"] = state["limit"]
        if budgets.used_up(state) and run.status in ("pending", "running", "waiting") \
                and any(q["id"] == run.id for q in await budgets.blocked(db)):
            cost["question"] = budgets.question_id(state)
            cost["step"] = state["step"]
    return cost


@router.get("/flow-runs/{flow_run_id}")
async def get_flow_run(flow_run_id: str):
    async with session_scope() as db:
        flow_run = await db.get(FlowRun, flow_run_id)
        if not flow_run:
            raise HTTPException(404, "run does not exist")
        nodes = (await db.execute(sa.select(NodeRun).where(NodeRun.flow_run_id == flow_run_id)
                                  .order_by(NodeRun.created_at))).scalars().all()
        flow = await db.get(Flow, flow_run.flow_id)
        # The picture of the run: the graph it was launched with, not today's.
        graph = await versions.graph_for_run(db, flow_run, flow)
        # The order the run executes its nodes in — the run view sorts the steps by it
        # instead of by `created_at` (which says when a row was made, not when it runs).
        order = execution_order(graph)
        node_rows = []
        for node in nodes:
            row = _rows(node)
            if node.status == "running" and node.turn_id:
                turn = await db.get(Turn, node.turn_id)
                if turn is not None and turn.status == "queued":   # a limit holds it back
                    row["queued"] = True
                    row["waiting_for"] = await runner.waiting_reason(db, turn)
            node_rows.append(row)
        flow_row = _rows(flow) if flow else None
        if flow_row is not None:
            flow_row["graph"] = graph        # the launched graph, not today's edit
        return {"flow_run": await embed_tags(db, _run_row(flow_run), "run", flow_run.id),
                "node_runs": node_rows,
                "flow": flow_row,
                "cost": await _cost_row(db, flow_run),
                "empty_inputs": await run_check.empty_inputs(db, graph, flow_run.inputs),
                "execution_order": order, "steps": node_steps(graph),
                "waiting_for": await supervisor.waiting_reason(db, flow_run)}


@router.post("/flow-runs/{flow_run_id}/rerun")
async def rerun_flow_run(flow_run_id: str, body: FlowRerunIn):
    """Run this flow run again from `node_key`: that node and everything downstream.

    The nodes above keep their results, so a rerun costs only the part that is
    actually affected. Returns the applied plan (`rerun`: the node keys that will run
    again), which is what the UI shows before the click.
    """
    try:
        return await apply_rerun(flow_run_id, body.node_key)
    except RerunError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/flow-runs/{flow_run_id}/leave-out")
async def leave_out_step(flow_run_id: str, body: FlowRerunIn):
    """Finish the run without one step. `finishes`: it was the last thing in the way."""
    try:
        result = await leave_out(flow_run_id, body.node_key)
    except RerunError as exc:
        raise HTTPException(400, str(exc)) from exc
    async with session_scope() as db:
        _log(db, "flow_run.step_left_out", "flow_run", flow_run_id, {"node": body.node_key})
    return result


@router.post("/flow-runs/{flow_run_id}/agents/refresh-all")
async def refresh_all_agents_in_run(flow_run_id: str):
    """Re-stamp every agent this run launched with, at its current definition.

    The graph and `flow_version_id` stay frozen; only the `agent_versions`
    stamp moves, so the next rerun queues its turns against the refreshed
    definitions. A deleted or archived agent does not stop the rest — the
    answer is a report per agent, not an exception. Only a finished run may
    be refreshed: the user stops it first, then refreshes, then reruns."""
    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if run is None:
            raise HTTPException(404, "run does not exist")
        if run.status not in versions.TERMINAL_RUN_STATUSES:
            raise HTTPException(409, "the run is still active — stop it before "
                                     "refreshing its agents")
        results = await versions.refresh_all_run_agents(db, run)
        _log(db, "flow_run.agents_refreshed", "flow_run", run.id,
             {"updated": [r.agent_id for r in results if r.status == "updated"]})
        await db.flush()
    await bus.publish(f"flow:{flow_run_id}", {"kind": "flow_run.agents_refreshed"})
    return {"ok": True, "results": [
        {"agent_id": r.agent_id, "name": r.name, "status": r.status,
         "previous_version_id": r.previous_version_id, "version_id": r.version_id}
        for r in results]}


@router.post("/flow-runs/{flow_run_id}/agents/{agent_id}/refresh")
async def refresh_agent_in_run(flow_run_id: str, agent_id: str):
    """Re-stamp one agent of this run at its current definition (see
    `refresh_all_agents_in_run`). Idempotent: refreshing an agent whose stamp
    already points at the newest version reports `updated: false` and writes
    nothing."""
    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if run is None:
            raise HTTPException(404, "run does not exist")
        agent = await db.get(Agent, agent_id)
        if agent is None:
            raise HTTPException(404, "agent does not exist")
        if agent.is_archived:
            raise HTTPException(409, "the agent is archived")
        if run.status not in versions.TERMINAL_RUN_STATUSES:
            raise HTTPException(409, "the run is still active — stop it before "
                                     "refreshing its agents")
        previous = (run.agent_versions or {}).get(agent_id)
        if not isinstance(previous, str) or not previous:
            raise HTTPException(409, "the agent is not part of this run")
        result = await versions.refresh_run_agent(db, run, agent_id)
        if result.status == "missing":
            raise HTTPException(404, "agent does not exist")
        if result.status == "archived":
            raise HTTPException(409, "the agent is archived")
        if result.status == "not_in_run":
            raise HTTPException(409, "the agent is not part of this run")
        version = await db.get(DefinitionVersion, result.version_id) \
            if result.version_id else None
        if result.status == "updated":
            _log(db, "flow_run.agent_refreshed", "flow_run", run.id,
                 {"agent_id": agent_id, "previous_version_id": result.previous_version_id,
                  "version_id": result.version_id})
        await db.flush()
    await bus.publish(f"flow:{flow_run_id}",
                      {"kind": "flow_run.agent_refreshed", "agent_id": agent_id})
    return {"ok": True, "agent_id": agent_id, "updated": result.status == "updated",
            "previous_version_id": result.previous_version_id,
            "version": versions.version_out(version) if version else None}


@router.patch("/flow-runs/{flow_run_id}")
async def move_flow_run(flow_run_id: str, body: FlowRunPatchIn):
    """Re-home a past run under another project (or Global) and/or replace its tags."""
    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if not run:
            raise HTTPException(404, "run does not exist")
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        if "project_id" in body.model_fields_set:
            run.project_id = await _checked_project(db, body.project_id)
            _log(db, "flow_run.moved", "flow_run", run.id, {"project_id": run.project_id})
        if body.tag_ids is not None:
            await set_entity_tags(db, "run", run.id, body.tag_ids)
        await db.flush()
        return await embed_tags(db, _run_row(run), "run", run.id)


@router.patch("/flow-runs/{flow_run_id}/git-status")
async def set_run_git_status(flow_run_id: str, body: RunGitStatusIn):
    """Set the git status of a run by hand (models.GIT_STATUSES). The engine
    and the merge endpoints usually set it; a manual choice stands until the
    next automatic transition."""
    if body.git_status not in GIT_STATUSES:
        raise HTTPException(400, f"unknown git status: {body.git_status!r}")
    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if not run:
            raise HTTPException(404, "run does not exist")
        run.git_status = body.git_status
        _log(db, "flow_run.git_status_changed", "flow_run", run.id,
             {"git_status": run.git_status})
        await db.flush()
        return await embed_tags(db, _run_row(run), "run", run.id)


@router.patch("/flow-runs/{flow_run_id}/mark-status")
async def set_run_mark_status(flow_run_id: str, body: RunMarkStatusIn):
    """Mark a run by hand (`not-run` | `in-progress` | `running` | `done` |
    `failed`). Persisted with the run and independent of the execution
    `status`, which the engine keeps owning."""
    if body.mark_status not in MARK_STATUSES:
        raise HTTPException(400, f"unknown mark status: {body.mark_status!r}")
    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if not run:
            raise HTTPException(404, "run does not exist")
        run.mark_status = body.mark_status
        _log(db, "flow_run.mark_status_changed", "flow_run", run.id,
             {"mark_status": run.mark_status})
        await db.flush()
        return await embed_tags(db, _run_row(run), "run", run.id)


@router.get("/flow-runs/{flow_run_id}/delete-impact")
async def flow_run_delete_impact(flow_run_id: str):
    async with session_scope() as db:
        if await db.get(FlowRun, flow_run_id) is None:
            raise HTTPException(404, "run does not exist")
        run_ids = await _subtree_run_ids(db, flow_run_id)
        impact = await _collect_impact(db, run_ids)
        counts = await _db_counts(db, run_ids)
    return {"kind": "flow_run", "id": flow_run_id, "run_ids": run_ids,
            "db": counts, **impact}


@router.delete("/flow-runs/{flow_run_id}")
async def delete_flow_run(flow_run_id: str, purge: bool = False):
    """Delete a run with everything it produced: node runs, the chat sessions the engine
    created for the agent nodes, and their turns/events (FK cascades carry those along;
    turns that belong to the run but have no session are collected by `node_run_id`).
    Child sub-flow runs (`parent_run_id`) go recursively. With `purge=true` the
    worktrees/branches/files are removed too, after the DB delete commits."""
    async with session_scope() as db:
        flow_run = await db.get(FlowRun, flow_run_id)
        if not flow_run:
            raise HTTPException(404, "run does not exist")
        run_ids = await _subtree_run_ids(db, flow_run_id)
        impact = await _collect_impact(db, run_ids) if purge else None
        node_runs = (await db.execute(sa.select(NodeRun)
                                      .where(NodeRun.flow_run_id.in_(run_ids)))).scalars().all()
        node_ids = [n.id for n in node_runs]
        # The chats of agents that lost a duel belong to the run too.
        session_ids = sorted({n.session_id for n in node_runs if n.session_id} | set(
            (await db.execute(sa.select(Turn.session_id).where(
                Turn.node_run_id.in_(node_ids)))).scalars())) if node_ids else []
        running = (await db.execute(sa.select(Turn).join(
            NodeRun, NodeRun.id == Turn.node_run_id).where(
            NodeRun.flow_run_id.in_(run_ids),
            Turn.status.in_(("queued", "running", "waiting_approval"))))).scalars().all()
        active_ids = [t.id for t in running]
    for turn_id in active_ids:                    # stop the engines before deleting underneath them
        with contextlib.suppress(Exception):
            await runner.request_cancel(turn_id)
    batches: list[str] = []
    async with session_scope() as db:
        for session_id in session_ids:
            session = await db.get(ChatSession, session_id)
            if session:
                await purge_entity_tags(db, "session", session_id)
                await db.delete(session)
        if node_ids:
            orphans = (await db.execute(sa.select(Turn)
                                        .where(Turn.node_run_id.in_(node_ids)))).scalars().all()
            for turn in orphans:
                await db.delete(turn)
            for node_run in (await db.execute(sa.select(NodeRun).where(
                    NodeRun.id.in_(node_ids)))).scalars().all():
                await db.delete(node_run)
        for rid in reversed(run_ids):   # children before their parent
            run = await db.get(FlowRun, rid)
            if run:
                batch = ((run.context or {}).get("files") or {}).get("batch") or ""
                if batch:
                    batches.append(batch)
                await purge_entity_tags(db, "run", rid)
                await db.delete(run)
                _log(db, "flow_run.deleted", "flow_run", rid,
                     {"nodes": len(node_ids), "sessions": len(session_ids)})
    for batch in dict.fromkeys(batches):
        async with session_scope() as db:
            if not await run_files.in_use(db, batch):
                run_files.discard(batch)
    # the empty directory a run without a project worked in (see the flow engine)
    for rid in run_ids:
        shutil.rmtree(settings.data_dir / "scratch" / rid, ignore_errors=True)
    await bus.publish(f"flow:{flow_run_id}", {"kind": "flow.deleted"})
    if purge:
        return {"ok": True, "purged": True,
                "purge": await _purge_after_commit(impact, commit_msg.step_message(
                    flow_name="flow", node_label="save work before deleting run",
                    node_key="cleanup", run_id=flow_run_id))}
    return {"ok": True}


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
        # Only a node actually waiting for a decision can be approved — a
        # second click (or one racing a reset) must not re-stamp a settled
        # node and resurrect it.
        if node_run.status != "waiting":
            raise HTTPException(409, "node is not waiting for approval")
        flow_run = await db.get(FlowRun, node_run.flow_run_id)
        if flow_run is None or flow_run.status not in ("pending", "running"):
            raise HTTPException(409, "run is not active")
        approved = body.decision == "approved"
        if approved and undecided(node_run.outputs):
            raise HTTPException(409, "choose one of the answers instead")
        if approved and (node_run.outputs or {}).get("merge_conflict"):
            raise HTTPException(409, "the changes of this step clash with the run — "
                                     "resolve the conflict instead")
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


@router.post("/node-runs/{node_run_id}/pick")
async def pick_answer(node_run_id: str, body: PickIn):
    """Several agents did the same step: go on with this answer, the others are dropped."""
    async with session_scope() as db:
        node_run = await db.get(NodeRun, node_run_id)
        if node_run is None:
            raise HTTPException(404, "node does not exist")
        duel = (node_run.outputs or {}).get("duel") or {}
        entries = duel.get("entries") or []
        flow_run = await db.get(FlowRun, node_run.flow_run_id)
        if node_run.status != "waiting" or not entries or flow_run is None \
                or flow_run.status not in ("pending", "running"):
            raise HTTPException(409, "this step no longer waits for a choice")
        if body.entry >= len(entries) or entries[body.entry]["status"] != "ok":
            raise HTTPException(400, "this answer cannot be chosen")
        # `running` again while its changes are merged; a second click finds no `waiting`.
        taken = await db.execute(sa.update(NodeRun).where(
            NodeRun.id == node_run_id, NodeRun.status == "waiting").values(
            status="running", outputs={**node_run.outputs, "duel": {**duel, "winner": body.entry}}))
        if taken.rowcount != 1:
            raise HTTPException(409, "this step no longer waits for a choice")
        _log(db, "node.picked", "node_run", node_run_id, {"agent": entries[body.entry]["name"]})
        flow_run_id, key = node_run.flow_run_id, node_run.node_key
    supervisor.settle_duel(flow_run_id, key, node_run_id)
    return {"ok": True}


@router.get("/node-runs/{node_run_id}/answers/{entry}/diff")
async def answer_diff(node_run_id: str, entry: int):
    """What one of the agents changed, counted from where all of them started."""
    async with session_scope() as db:
        node_run = await db.get(NodeRun, node_run_id)
        duel = (node_run.outputs or {}).get("duel") or {} if node_run else {}
        entries = duel.get("entries") or []
        flow_run = await db.get(FlowRun, node_run.flow_run_id) if node_run else None
        if not 0 <= entry < len(entries) or flow_run is None:
            raise HTTPException(404, "there is no such answer")
        repo = (flow_run.context or {}).get("base_root") or ""
    if not repo:
        raise HTTPException(409, "the repository of this run is not known")
    return {"stat": entries[entry].get("diff_stat") or "",
            "patch": await worktrees.branch_patch(repo, duel["base"], entries[entry]["branch"])}


@router.post("/node-runs/{node_run_id}/retry")
async def retry_node(node_run_id: str):
    """Run a step again, with everything that depends on it — on a finished run too
    (marking only this node `pending` did nothing there: the run stayed closed)."""
    async with session_scope() as db:
        node_run = await db.get(NodeRun, node_run_id)
        if not node_run:
            raise HTTPException(404, "node does not exist")
        flow_run_id, node_key = node_run.flow_run_id, node_run.node_key
    try:
        result = await apply_rerun(flow_run_id, node_key)
    except RerunError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "flow_run_id": flow_run_id, "rerun": result["rerun"]}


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
        # A step of a plan shares the plan's worktree and branch, so its merge
        # is the plan's merge: only once the plan is done, and into the first
        # step's target — the same branch the plan merge would use.
        target = ""
        if ctx.get("plan_run_id"):
            plan = await db.get(PlanRun, ctx["plan_run_id"])
            if plan is not None and plan.status not in ("succeeded", "failed", "cancelled"):
                raise HTTPException(400, "the plan is still running — merge it "
                                         "from the plan once it finishes")
            if plan is not None:
                first = (await db.execute(sa.select(PlanStepRun).where(
                    PlanStepRun.plan_run_id == plan.id)
                    .order_by(PlanStepRun.position))).scalars().first()
                if first and first.flow_id:
                    flow = await db.get(Flow, first.flow_id)
                    target = (flow.target_branch or "").strip() if flow else ""
        # Where the run merges into: the run's own target, the flow's default,
        # and `main` when neither was ever set.
        if not target:
            target = (ctx.get("target_branch") or "").strip()
            if not target and run.flow_id:
                flow = await db.get(Flow, run.flow_id)
                target = (flow.target_branch or "").strip() if flow else ""
        target = target or "main"
        payload = body or MergeIn()
        # An explicitly typed target wins over every default above.
        if (payload.target_branch or "").strip():
            target = payload.target_branch.strip()
        project = await db.get(Project, run.project_id) if run.project_id else None
        try:                        # the folders may have been moved since the run
            base_root, worktree_path = await worktrees.locate(
                ctx, project.root_path if project else "")
        except worktrees.GitError as exc:
            raise HTTPException(400, str(exc)) from exc
        flow = await db.get(Flow, run.flow_id) if run.flow_id else None
        flow_name = flow.name if flow else "flow"
        step_text, author = await commit_msg.build_worktree_commit(
            db, repo=base_root, project=project,
            worktree=worktree_path or "", flow_name=flow_name,
            node_label=f"run {flow_run_id[:8]}", node_key="run",
            run_id=flow_run_id)
        resolver_on = (await helper.get_settings(db)).get("merge_resolver") is not False
    merge_text = payload.message.strip() or commit_msg.merge_message(
        flow_name=flow_name, run_id=flow_run_id, branch=branch, target=target)
    committed = None
    try:
        if worktree_path:
            committed = await worktrees.commit_all(worktree_path, step_text, author=author)
        output = await worktrees.merge_branch(base_root, branch, merge_text,
                                              squash=payload.squash,
                                              target_branch=target, switch=True,
                                              keep_conflict=resolver_on,
                                              author=author)
    except worktrees.MergeConflict as exc:
        # The merge stays in progress for the resolver; record where it is.
        async with session_scope() as db:
            row = await db.get(FlowRun, flow_run_id)
            if row:
                row.git_status = "merge-conflict"
                row.context = {**(row.context or {}), "merge_conflict": {
                    "target": target, "branch": branch, "base_root": base_root,
                    "worktree_path": worktree_path, "files": exc.files}}
        return {"ok": False, "conflict": True, "files": exc.files,
                "target": target, "branch": branch, "repo": base_root,
                "message": str(exc)}
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    async with session_scope() as db:
        row = await db.get(FlowRun, flow_run_id)
        if row:
            row.git_status = "merged"
            row.context = {**(row.context or {}), "merged": True,
                           "merged_into": target}
        _log(db, "flow_run.merged", "flow_run", flow_run_id,
             {"branch": branch, "commit": committed})
    return {"ok": True, "branch": branch, "repo": base_root, "commit": committed,
            "target": target, "output": output[:2000]}


async def _finished_run(db, flow_run_id: str) -> FlowRun:
    run = await db.get(FlowRun, flow_run_id)
    if run is None:
        raise HTTPException(404, "run does not exist")
    if run.status not in ("succeeded", "failed", "cancelled"):
        raise HTTPException(409, "the run is still working — wait until it finishes")
    plan_id = (run.context or {}).get("plan_run_id")
    plan = await db.get(PlanRun, plan_id) if plan_id else None
    if plan is not None and plan.status not in ("succeeded", "failed", "cancelled"):
        raise HTTPException(409, "the plan still works on this branch — wait until it finishes")
    return run


@router.get("/flow-runs/{flow_run_id}/pull-request")
async def propose_pull_request(flow_run_id: str):
    """The title, description and target a pull request would get. Changes nothing."""
    async with session_scope() as db:
        run = await _finished_run(db, flow_run_id)
        try:
            return await pull_requests.propose(db, run)
        except worktrees.GitError as exc:
            raise HTTPException(400, str(exc)) from exc


@router.post("/flow-runs/{flow_run_id}/pull-request")
async def create_pull_request(flow_run_id: str, body: PullRequestIn):
    """Push the branch of the run and open a pull request for it."""
    async with session_scope() as db:
        await _finished_run(db, flow_run_id)
    try:
        result = await pull_requests.create(session_scope, flow_run_id, title=body.title,
                                            body=body.body, base=body.base, draft=body.draft)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    async with session_scope() as db:
        _log(db, "flow_run.pull_request", "flow_run", flow_run_id,
             {"branch": result["branch"], "url": result["url"], "created": result["created"]})
    return result


async def _run_conflict(db, flow_run_id: str) -> dict:
    run = await db.get(FlowRun, flow_run_id)
    if run is None:
        raise HTTPException(404, "run does not exist")
    conflict = (run.context or {}).get("merge_conflict")
    if not conflict or not conflict.get("base_root"):
        raise HTTPException(404, "this run has no open merge conflict")
    return conflict


@router.get("/flow-runs/{flow_run_id}/merge-conflict")
async def get_merge_conflict(flow_run_id: str):
    async with session_scope() as db:
        conflict = await _run_conflict(db, flow_run_id)
    return {**conflict,
            **await merge_conflict.conflict_state(conflict["base_root"])}


@router.get("/flow-runs/{flow_run_id}/merge-conflict/diff")
async def get_merge_conflict_file_diff(flow_run_id: str, path: str):
    """Read-only base / ours / theirs / working versions for any file in this merge."""
    async with session_scope() as db:
        conflict = await _run_conflict(db, flow_run_id)
    try:
        return await merge_conflict.file_diff_versions(conflict["base_root"], path)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/flow-runs/{flow_run_id}/merge-conflict/file")
async def resolve_merge_conflict_file(flow_run_id: str, body: MergeResolveFileIn):
    async with session_scope() as db:
        conflict = await _run_conflict(db, flow_run_id)
    try:
        remaining = await merge_conflict.write_resolved(
            conflict["base_root"], body.path, body.content)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"remaining": remaining}


@router.post("/flow-runs/{flow_run_id}/merge-conflict/side")
async def resolve_flow_merge_conflict_side(flow_run_id: str, body: MergeSideIn):
    """Take one whole side of a file (binary files, modify/delete conflicts)."""
    async with session_scope() as db:
        conflict = await _run_conflict(db, flow_run_id)
    try:
        remaining = await merge_conflict.resolve_side(
            conflict["base_root"], body.path, body.side)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"remaining": remaining}


@router.post("/flow-runs/{flow_run_id}/merge-conflict/complete")
async def complete_merge_conflict(flow_run_id: str, body: MergeCompleteIn | None = None):
    async with session_scope() as db:
        conflict = await _run_conflict(db, flow_run_id)
        run = await db.get(FlowRun, flow_run_id)
        project = await db.get(Project, run.project_id) if run and run.project_id else None
        author = await worktrees.resolve_author(conflict["base_root"], project)
        override = bool(project and ((project.git_user_name or "").strip()
                                     or (project.git_user_email or "").strip()))
    try:
        message = (body.message.strip() if body else "") or (
            commit_msg.merge_message(branch=conflict.get("branch", ""),
                                     target=conflict.get("target", "")))
        # complete_merge resolves the repo's git user itself; pass the author
        # only when the project actually overrides it (keeps old callers working).
        kwargs = {"author": author} if override else {}
        output = await merge_conflict.complete_merge(conflict["base_root"], message,
                                                     **kwargs)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    async with session_scope() as db:
        row = await db.get(FlowRun, flow_run_id)
        if row:
            row.git_status = "merged"
            row.context = {**(row.context or {}), "merged": True,
                           "merged_into": conflict.get("target"),
                           "merge_conflict": None}
    return {"ok": True, "output": output[:2000]}


@router.post("/flow-runs/{flow_run_id}/merge-conflict/abort")
async def abort_merge_conflict(flow_run_id: str):
    async with session_scope() as db:
        conflict = await _run_conflict(db, flow_run_id)
    await merge_conflict.abort_merge(conflict["base_root"])
    async with session_scope() as db:
        row = await db.get(FlowRun, flow_run_id)
        if row:
            # The merge is undone; the worktree still holds its diff.
            row.git_status = "ready-to-merge"
            row.context = {**(row.context or {}), "merge_conflict": None}
    return {"ok": True}


@router.post("/flow-runs/{flow_run_id}/merge-conflict/{what}/stream")
async def help_with_merge_conflict(flow_run_id: str, what: MergeHelp, body: MergeHelpIn):
    """The Helper on one conflicted file, as it answers (services/merge_help.py)."""
    async def found(db):
        conflict = await _run_conflict(db, flow_run_id)
        return conflict, {"run": await db.get(FlowRun, flow_run_id)}
    return merge_help_stream(session_scope, what, body, found)


async def _node_conflict(db, flow_run_id: str, node_run_id: str) -> dict:
    """The open integration conflict of one node, parked by the engine.

    `base_root` in the marker is the run's worktree (the hub the agent's
    branch merges into). A `pending_merge` marker means another node's merge
    is the one open in the hub — this node has not started yet, so there is
    nothing to resolve at this node.
    """
    node_run = await db.get(NodeRun, node_run_id)
    if node_run is None or node_run.flow_run_id != flow_run_id:
        raise HTTPException(404, "node run does not exist")
    conflict = (node_run.outputs or {}).get("merge_conflict")
    if not conflict or not conflict.get("base_root"):
        raise HTTPException(404, "this node has no open merge conflict")
    if conflict.get("pending_merge"):
        raise HTTPException(409, "another node's merge is open in the run "
                                 "worktree — resolve it first")
    return conflict


@router.get("/flow-runs/{flow_run_id}/nodes/{node_run_id}/merge-conflict")
async def get_node_merge_conflict(flow_run_id: str, node_run_id: str):
    async with session_scope() as db:
        conflict = await _node_conflict(db, flow_run_id, node_run_id)
    try:
        target = await worktrees.current_branch(conflict["base_root"])
    except Exception:  # noqa: BLE001 — label only; the merge state matters
        target = ""
    return {**conflict,
            "branch": conflict.get("agent_branch", ""),
            "target": target or "run worktree",
            **await merge_conflict.conflict_state(conflict["base_root"])}


@router.get("/flow-runs/{flow_run_id}/nodes/{node_run_id}/merge-conflict/diff")
async def get_node_merge_conflict_file_diff(flow_run_id: str, node_run_id: str,
                                            path: str):
    """Read-only base / ours / theirs / working versions for any file in this merge."""
    async with session_scope() as db:
        conflict = await _node_conflict(db, flow_run_id, node_run_id)
    try:
        return await merge_conflict.file_diff_versions(conflict["base_root"], path)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/flow-runs/{flow_run_id}/nodes/{node_run_id}/merge-conflict/file")
async def resolve_node_merge_conflict_file(flow_run_id: str, node_run_id: str,
                                           body: MergeResolveFileIn):
    async with session_scope() as db:
        conflict = await _node_conflict(db, flow_run_id, node_run_id)
    try:
        remaining = await merge_conflict.write_resolved(
            conflict["base_root"], body.path, body.content)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"remaining": remaining}


@router.post("/flow-runs/{flow_run_id}/nodes/{node_run_id}/merge-conflict/side")
async def resolve_node_merge_conflict_side(flow_run_id: str, node_run_id: str,
                                           body: MergeSideIn):
    """Take one whole side of a file (binary files, modify/delete conflicts)."""
    async with session_scope() as db:
        conflict = await _node_conflict(db, flow_run_id, node_run_id)
    try:
        remaining = await merge_conflict.resolve_side(
            conflict["base_root"], body.path, body.side)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"remaining": remaining}


@router.post("/flow-runs/{flow_run_id}/nodes/{node_run_id}/merge-conflict/complete")
async def complete_node_merge_conflict(flow_run_id: str, node_run_id: str,
                                       body: MergeCompleteIn | None = None):
    async with session_scope() as db:
        conflict = await _node_conflict(db, flow_run_id, node_run_id)
        run = await db.get(FlowRun, flow_run_id)
        project = await db.get(Project, run.project_id) if run and run.project_id else None
        author = await worktrees.resolve_author(conflict["base_root"], project)
        override = bool(project and ((project.git_user_name or "").strip()
                                     or (project.git_user_email or "").strip()))
    try:
        message = (body.message.strip() if body else "") or (
            commit_msg.merge_message(branch=conflict.get("agent_branch", ""),
                                     target="run worktree"))
        kwargs = {"author": author} if override else {}
        output = await merge_conflict.complete_merge(conflict["base_root"], message,
                                                     **kwargs)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    # The agent's branch is now merged into the hub: the node counts as
    # succeeded, its worktree goes away, and any node parked behind this
    # merge gets its turn against the clean hub.
    async with session_scope() as db:
        row = await db.get(NodeRun, node_run_id)
        if row and row.status == "waiting":
            outputs = dict(row.outputs or {})
            outputs.pop("merge_conflict", None)
            row.outputs = outputs
            row.status = "succeeded"
            row.error = ""
            if row.finished_at is None:
                row.finished_at = utcnow()
        run = await db.get(FlowRun, flow_run_id)
        repo = (run.context or {}).get("base_root") if run else None
    with contextlib.suppress(Exception):
        await worktrees.remove_worktree(repo or conflict["base_root"],
                                        conflict["agent_path"])
    await bus.publish(f"flow:{flow_run_id}", {
        "kind": "node.finished", "node_run_id": node_run_id, "status": "succeeded"})
    if row is not None:
        notify_rules.step_ended(flow_run_id, row)
    await supervisor.retry_pending_integrations(flow_run_id)
    return {"ok": True, "output": output[:2000]}


@router.post("/flow-runs/{flow_run_id}/nodes/{node_run_id}/merge-conflict/abort")
async def abort_node_merge_conflict(flow_run_id: str, node_run_id: str):
    async with session_scope() as db:
        conflict = await _node_conflict(db, flow_run_id, node_run_id)
    await merge_conflict.abort_merge(conflict["base_root"])
    async with session_scope() as db:
        row = await db.get(NodeRun, node_run_id)
        if row and row.status == "waiting":
            outputs = dict(row.outputs or {})
            outputs.pop("merge_conflict", None)
            row.outputs = outputs
            row.status = "failed"
            row.error = "merge aborted by user"
            if row.finished_at is None:
                row.finished_at = utcnow()
    await bus.publish(f"flow:{flow_run_id}", {
        "kind": "node.finished", "node_run_id": node_run_id, "status": "failed"})
    await supervisor.retry_pending_integrations(flow_run_id)
    return {"ok": True}


@router.post("/flow-runs/{flow_run_id}/nodes/{node_run_id}/merge-conflict/{what}/stream")
async def help_with_node_merge_conflict(flow_run_id: str, node_run_id: str, what: MergeHelp,
                                        body: MergeHelpIn):
    async def found(db):
        conflict = await _node_conflict(db, flow_run_id, node_run_id)
        return conflict, {"node": await db.get(NodeRun, node_run_id)}
    return merge_help_stream(session_scope, what, body, found)


@router.post("/flow-runs/{flow_run_id}/cancel")
async def cancel_flow_run(flow_run_id: str):
    async with session_scope() as db:
        flow_run = await db.get(FlowRun, flow_run_id)
        if not flow_run:
            raise HTTPException(404, "run does not exist")
        flow_run.status = "cancelled"
        flow_run.finished_at = utcnow()
        running = (await db.execute(sa.select(Turn).join(
            NodeRun, NodeRun.id == Turn.node_run_id).where(
            NodeRun.flow_run_id == flow_run_id,
            Turn.status.in_(("queued", "running", "waiting_approval"))))).scalars().all()
        turn_ids = [t.id for t in running]
    for turn_id in turn_ids:
        with contextlib.suppress(Exception):
            await runner.request_cancel(turn_id)
    await bus.publish(f"flow:{flow_run_id}", {"kind": "flow.cancelled"})
    return {"ok": True, "cancelled_turns": len(turn_ids)}
