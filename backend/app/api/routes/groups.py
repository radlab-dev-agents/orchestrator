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
from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...models import GroupTemplate, Project
from .common import _log, _rows
from .flows import _graph
from .schemas import GroupTemplateIn, GroupTemplatePatchIn

router = APIRouter()


def _clean(nodes: list[dict], edges: list[dict]) -> tuple[list[dict], list[dict]]:
    """The same normalisation a flow gets — a template is a flow fragment."""
    graph = _graph(nodes, edges)
    return graph["nodes"], graph["edges"]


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
async def list_node_groups(project_id: str | None = None):
    """The library. `project_id` = the global groups plus the groups of that
    project (what a project's editor palette needs); `global` = only the global
    ones; absent = everything."""
    async with session_scope() as db:
        stmt = sa.select(GroupTemplate).order_by(GroupTemplate.created_at)
        if project_id == "global":
            stmt = stmt.where(GroupTemplate.project_id.is_(None))
        elif project_id:
            stmt = stmt.where(sa.or_(GroupTemplate.project_id.is_(None),
                                     GroupTemplate.project_id == project_id))
        rows = (await db.execute(stmt)).scalars().all()
        return [_row(t) for t in rows]


@router.get("/node-groups/{template_id}")
async def get_node_group(template_id: str):
    async with session_scope() as db:
        template = await db.get(GroupTemplate, template_id)
        if template is None:
            raise HTTPException(404, "group does not exist")
        return _row(template)


@router.post("/node-groups")
async def create_node_group(body: GroupTemplateIn):
    """Save a selection as a reusable group — global (no project_id), or inside
    a project when the body names one."""
    nodes, edges = _clean(body.nodes, body.edges)
    if not nodes:
        raise HTTPException(400, "a group needs at least one node")
    project_id = (body.project_id or "").strip() or None
    async with session_scope() as db:
        if project_id and await db.get(Project, project_id) is None:
            raise HTTPException(422, "the project does not exist")
        template = GroupTemplate(name=body.name.strip(), description=body.description,
                                 nodes=nodes, edges=edges, project_id=project_id)
        db.add(template)
        _log(db, "group.created", "group", template.id,
             {"name": template.name, "nodes": len(nodes), "project": project_id})
        await db.flush()
        return _row(template)


@router.patch("/node-groups/{template_id}")
async def update_node_group(template_id: str, body: GroupTemplatePatchIn):
    async with session_scope() as db:
        template = await db.get(GroupTemplate, template_id)
        if template is None:
            raise HTTPException(404, "group does not exist")
        if body.name is not None:
            template.name = body.name.strip()
        if body.description is not None:
            template.description = body.description
        if body.nodes is not None or body.edges is not None:
            nodes, edges = _clean(body.nodes if body.nodes is not None else template.nodes,
                                  body.edges if body.edges is not None else template.edges)
            if not nodes:
                raise HTTPException(400, "a group needs at least one node")
            template.nodes = nodes
            template.edges = edges
        _log(db, "group.updated", "group", template.id)
        await db.flush()
        return _row(template)


@router.delete("/node-groups/{template_id}")
async def delete_node_group(template_id: str):
    async with session_scope() as db:
        template = await db.get(GroupTemplate, template_id)
        if template is None:
            raise HTTPException(404, "group does not exist")
        await db.delete(template)
        return {"ok": True}
