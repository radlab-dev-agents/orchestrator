"""The library of node groups (and the groups stored inside a flow graph).

A *group* is a named set of nodes plus the edges between them. Two places it lives:

* inside a flow — `graph.groups` (`[{id, name, nodes: [keys], collapsed}]`), a frame on
  the canvas that selects and moves everything under it;
* in the **library** (`group_templates`) — the same pieces, but reusable: cut a group
  from one flow and insert it into any other.

This file covers the library API; the cleaning of `graph.groups` lives in
`routes/flows.py` (`_groups`), next to the rest of the graph normalisation.
"""
from __future__ import annotations

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query

from ...db import session_scope
from ...models import Agent, CommandDef, Flow, GroupTemplate, Project
from ...services.marks import only_archived, with_marks
from .common import _log, _rows
from .flows import _graph
from .schemas import GroupTemplateIn, GroupTemplatePatchIn
from .tags import embed_many, embed_tags, filter_by_tags, purge_entity_tags, require_tag_ids, set_entity_tags

router = APIRouter()


def _clean(nodes: list[dict], edges: list[dict]) -> tuple[list[dict], list[dict]]:
    """The same normalisation a flow gets — a template is a flow fragment."""
    graph = _graph(nodes, edges)
    return graph["nodes"], graph["edges"]


async def _scoped_members(db, nodes: list[dict]) -> list[dict]:
    """The members a group points at that belong to a project, in node order.

    A group's scope must cover its members, the same way an agent's scope does:
    a global group (project_id NULL) may only reference global agents, commands
    and sub-flows, and a project group only global ones and its own project's.
    Approval, note and ad-hoc script nodes reference nothing, so they never
    constrain the group. Unknown (deleted) references are skipped — the editor
    flags those on its own.
    """
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for node in nodes:
        kind = node.get("kind", "agent")
        if kind in ("subflow", "foreach"):
            model, ref_key, label = Flow, "flow_id", "flow"
        elif kind == "script":
            model, ref_key, label = CommandDef, "command_id", "command"
        else:
            model, ref_key, label = Agent, "agent_id", "agent"
        ref = node.get(ref_key)
        if not isinstance(ref, str) or (label, ref) in seen:
            continue
        seen.add((label, ref))
        row = await db.get(model, ref)
        if row is not None and row.project_id:
            out.append({"kind": label, "id": ref, "name": row.name,
                        "project_id": row.project_id})
    return out


async def _check_scope(db, nodes: list[dict], project_id: str | None,
                       *, make_global: bool = False) -> None:
    """Refuse a group whose scope does not cover its members.

    `make_global` is the client's explicit "yes" to a global share: the
    project-local members are promoted to global here, in the same transaction
    as the group itself, so a global group never dangles off a local member.
    A project group naming another project's member is refused outright — no
    flag promotes across projects.
    """
    local = await _scoped_members(db, nodes)
    if not local:
        return
    if project_id is not None:
        foreign = [m for m in local if m["project_id"] != project_id]
        if foreign:
            names = ", ".join(f'{m["kind"]} “{m["name"]}”' for m in foreign)
            raise HTTPException(400, f"{names} belong(s) to another project — "
                                      f"a group of this project cannot use them")
        return
    if not make_global:
        names = ", ".join(f'{m["kind"]} “{m["name"]}”' for m in local)
        raise HTTPException(400, f"{names} {'is' if len(local) == 1 else 'are'} "
                                 "not available globally — a global group would "
                                 "point at project-local members. Sharing it "
                                 "globally makes them global too; resend with "
                                 "make_global=true to accept.")
    for member in local:
        row = await db.get({"agent": Agent, "command": CommandDef,
                            "flow": Flow}[member["kind"]], member["id"])
        if row is not None and row.project_id:
            row.project_id = None
            _log(db, f'{member["kind"]}.promoted_global', member["kind"], row.id,
                 {"name": row.name, "from": member["project_id"]})


def _signature(nodes: list[dict], edges: list[dict] | None) -> tuple:
    """The identity of a group for global dedupe: its members, their prompts
    and the wiring between them — not the ephemeral node keys (a paste
    regenerates those). Two shares of the same group from the same flow, or
    of a template and its insert, land on the same signature.
    """
    def key(node: dict) -> str:
        kind = node.get("kind", "agent")
        if kind in ("subflow", "foreach"):
            return f"flow:{node.get('flow_id') or ''}"
        if kind == "script":
            return (f"command:{node.get('command_id')}"
                    if node.get("command_id")
                    else f"script:{(node.get('command') or '').strip()}")
        if kind == "agent":
            return f"agent:{node.get('agent_id') or ''}|{(node.get('prompt') or '').strip()}"
        return f"{kind}:{(node.get('label') or '').strip()}"

    keys = {node.get("key"): key(node) for node in nodes or []
            if isinstance(node, dict)}
    members = sorted(keys.values())
    wiring = sorted(
        f"{keys.get(edge.get('from'), '')}->{keys.get(edge.get('to'), '')}"
        for edge in edges or [] if isinstance(edge, dict))
    return tuple(members), tuple(wiring)


def _row(template: GroupTemplate, *, full: bool = True) -> dict:
    out = _rows(template, ["id", "name", "description", "project_id",
                           "created_at", "updated_at"])
    nodes = template.nodes or []
    edges = template.edges or []
    out["node_count"] = len(nodes)
    out["edge_count"] = len(edges)
    # What the palette needs to decorate the entry without pulling every node.
    out["kinds"] = sorted({n.get("kind", "agent") for n in nodes})
    if full:
        out["nodes"] = nodes
        out["edges"] = edges
    return out


@router.get("/node-groups")
async def list_node_groups(project_id: str | None = None,
                           tag_ids: list[str] | None = Query(default=None),
                           archived: bool | None = None):
    """The library. `project_id` = the global groups plus the groups of that
    project (what a project's editor palette needs); `global` = only the global
    ones; absent = everything."""
    if not isinstance(tag_ids, list):
        tag_ids = None
    async with session_scope() as db:
        stmt = sa.select(GroupTemplate).order_by(GroupTemplate.created_at)
        if project_id == "global":
            stmt = stmt.where(GroupTemplate.project_id.is_(None))
        elif project_id:
            stmt = stmt.where(sa.or_(GroupTemplate.project_id.is_(None),
                                     GroupTemplate.project_id == project_id))
        if tag_ids is not None:
            stmt = await filter_by_tags(db, stmt, "group", tag_ids)
        stmt = only_archived(stmt, "group", archived)
        rows = (await db.execute(stmt)).scalars().all()
        tags_by_id = await embed_many(db, "group", [t.id for t in rows])
        return await with_marks(db, "group", [
            {**_row(t), "tags": tags_by_id.get(t.id, [])} for t in rows])


@router.get("/node-groups/{template_id}")
async def get_node_group(template_id: str):
    async with session_scope() as db:
        template = await db.get(GroupTemplate, template_id)
        if template is None:
            raise HTTPException(404, "group does not exist")
        return await embed_tags(db, _row(template), "group", template.id)


@router.post("/node-groups")
async def create_node_group(body: GroupTemplateIn):
    """Save a selection as a reusable group — global (no project_id), or inside
    a project when the body names one."""
    nodes, edges = _clean(body.nodes, body.edges)
    if not nodes:
        raise HTTPException(400, "a group needs at least one node")
    project_id = (body.project_id or "").strip() or None
    name = body.name.strip()
    async with session_scope() as db:
        if project_id and await db.get(Project, project_id) is None:
            raise HTTPException(422, "the project does not exist")
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        if project_id is None:
            # Sharing the same group twice must not stack up global copies:
            # a global template with this name and this exact membership is
            # the same group — refresh it in place and say so.
            for existing in (await db.execute(sa.select(GroupTemplate).where(
                    GroupTemplate.project_id.is_(None),
                    GroupTemplate.name == name))).scalars().all():
                if _signature(existing.nodes or [], existing.edges or []) == \
                        _signature(nodes, edges):
                    existing.nodes = nodes
                    existing.edges = edges
                    if body.description:
                        existing.description = body.description
                    if body.tag_ids is not None:
                        await set_entity_tags(db, "group", existing.id, body.tag_ids)
                    await db.flush()
                    out = await embed_tags(db, _row(existing), "group", existing.id)
                    out["already_global"] = True
                    return out
        # A global share promotes project-local members (make_global), a
        # project group may not use another project's members at all.
        await _check_scope(db, nodes, project_id, make_global=body.make_global)
        template = GroupTemplate(name=body.name.strip(), description=body.description,
                                 nodes=nodes, edges=edges, project_id=project_id)
        db.add(template)
        _log(db, "group.created", "group", template.id,
             {"name": template.name, "nodes": len(nodes), "project": project_id})
        await db.flush()
        if body.tag_ids is not None:
            await set_entity_tags(db, "group", template.id, body.tag_ids)
        return await embed_tags(db, _row(template), "group", template.id)


@router.patch("/node-groups/{template_id}")
async def update_node_group(template_id: str, body: GroupTemplatePatchIn):
    async with session_scope() as db:
        template = await db.get(GroupTemplate, template_id)
        if template is None:
            raise HTTPException(404, "group does not exist")
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        if body.name is not None:
            template.name = body.name.strip()
        if body.description is not None:
            template.description = body.description
        # Scope follows the body only when the key was sent: a rename must
        # not silently move a group to another project (or to global).
        if "project_id" in body.model_fields_set:
            project_id = (body.project_id or "").strip() or None
            if project_id and await db.get(Project, project_id) is None:
                raise HTTPException(422, "the project does not exist")
            template.project_id = project_id
        if body.nodes is not None or body.edges is not None:
            nodes, edges = _clean(body.nodes if body.nodes is not None else template.nodes,
                                  body.edges if body.edges is not None else template.edges)
            if not nodes:
                raise HTTPException(400, "a group needs at least one node")
            template.nodes = nodes
            template.edges = edges
        # Changing the scope alone (project → global) is checked against the
        # nodes as they stand; a rename touches nothing and stays unchecked.
        if body.nodes is not None or body.edges is not None \
                or "project_id" in body.model_fields_set:
            await _check_scope(db, template.nodes, template.project_id,
                               make_global=body.make_global)
        if body.tag_ids is not None:
            await set_entity_tags(db, "group", template.id, body.tag_ids)
        _log(db, "group.updated", "group", template.id)
        await db.flush()
        return await embed_tags(db, _row(template), "group", template.id)


@router.delete("/node-groups/{template_id}")
async def delete_node_group(template_id: str):
    async with session_scope() as db:
        template = await db.get(GroupTemplate, template_id)
        if template is None:
            raise HTTPException(404, "group does not exist")
        await purge_entity_tags(db, "group", template_id)
        await db.delete(template)
        return {"ok": True}
