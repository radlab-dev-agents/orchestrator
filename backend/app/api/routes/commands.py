"""Predefined commands: a library of shell commands that flow nodes reuse.

The same pattern as agents: a named definition (text, timeout) with a machine
assignment — `runner_id = NULL` means this computer, otherwise the remote
machine (worker) from the Machines tab. A script node in a flow can point at a
definition (`command_id`) instead of typing the command inline.

Scope follows the agents: `project_id = NULL` is a global command usable in
every project, otherwise the definition lives inside one project and is visible
only in its context.
"""
from __future__ import annotations

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query

from ...db import session_scope
from ...models import CommandDef, Flow, Project, Runner
from ...runners.hub import hub
from ...services.marks import only_archived, with_marks
from .common import _log, _rows, require_writable
from .schemas import CommandIn
from .tags import embed_many, embed_tags, filter_by_tags, purge_entity_tags, require_tag_ids, set_entity_tags

router = APIRouter()


async def _usage(db) -> dict[str, int]:
    """How many flow nodes reference each command (scans the stored graphs)."""
    counts: dict[str, int] = {}
    flows = (await db.execute(sa.select(Flow))).scalars().all()
    for flow in flows:
        for node in (flow.graph or {}).get("nodes", []):
            command_id = node.get("command_id")
            if command_id:
                counts[command_id] = counts.get(command_id, 0) + 1
    return counts


def _command_out(row: CommandDef, runners: dict[str, Runner], live: dict,
                 used_by: dict[str, int]) -> dict:
    item = _rows(row)
    runner = runners.get(row.runner_id or "")
    item["runner_name"] = runner.name if runner else None
    item["runner_online"] = bool(live.get(row.runner_id or ""))
    item["flows"] = used_by.get(row.id, 0)
    return item


@router.get("/commands")
async def list_commands(project_id: str | None = None, strict: bool = False,
                        tag_ids: list[str] | None = Query(default=None),
                        archived: bool | None = None):
    """`project_id` — a project id = global commands plus that project's own;
    `global` = only the global library; absent = everything (old behaviour).
    `strict` (the list tabs) lists only the scope's own commands: a project
    gets its own, no `project_id` means the global library only."""
    if not isinstance(tag_ids, list):
        tag_ids = None
    async with session_scope() as db:
        stmt = sa.select(CommandDef).order_by(CommandDef.created_at)
        if strict:
            if project_id and project_id != "global":
                stmt = stmt.where(CommandDef.project_id == project_id)
            else:
                stmt = stmt.where(CommandDef.project_id.is_(None))
        elif project_id == "global":
            stmt = stmt.where(CommandDef.project_id.is_(None))
        elif project_id:
            stmt = stmt.where(sa.or_(CommandDef.project_id.is_(None),
                                     CommandDef.project_id == project_id))
        if tag_ids is not None:
            stmt = await filter_by_tags(db, stmt, "command", tag_ids)
        stmt = only_archived(stmt, "command", archived)
        rows = (await db.execute(stmt)).scalars().all()
        runners = {r.id: r for r in (await db.execute(
            sa.select(Runner))).scalars().all()}
        live = hub.snapshot()
        used_by = await _usage(db)
        tags_by_id = await embed_many(db, "command", [row.id for row in rows])
        out = []
        for row in rows:
            item = _command_out(row, runners, live, used_by)
            item["tags"] = tags_by_id.get(row.id, [])
            out.append(item)
        return await with_marks(db, "command", out)


@router.post("/commands")
async def create_command(body: CommandIn):
    async with session_scope() as db:
        if body.project_id and await db.get(Project, body.project_id) is None:
            raise HTTPException(422, "the project does not exist")
        if body.runner_id and await db.get(Runner, body.runner_id) is None:
            raise HTTPException(400, "the selected machine does not exist")
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        row = CommandDef(name=body.name.strip(), description=body.description,
                         command=body.command, timeout_s=body.timeout_s,
                         runner_id=body.runner_id, project_id=body.project_id)
        db.add(row)
        _log(db, "command.created", "command", row.id,
             {"name": row.name, "runner_id": row.runner_id,
              "project_id": row.project_id})
        await db.flush()
        if body.tag_ids is not None:
            await set_entity_tags(db, "command", row.id, body.tag_ids)
        return (await with_marks(db, "command", [await embed_tags(
            db, _rows(row), "command", row.id)]))[0]


@router.get("/commands/{command_id}")
async def get_command(command_id: str):
    async with session_scope() as db:
        row = await db.get(CommandDef, command_id)
        if not row:
            raise HTTPException(404, "command does not exist")
        item = _rows(row)
        item["flows"] = (await _usage(db)).get(row.id, 0)
        return (await with_marks(db, "command", [await embed_tags(
            db, item, "command", row.id)]))[0]


@router.patch("/commands/{command_id}")
async def update_command(command_id: str, body: CommandIn):
    async with session_scope() as db:
        row = await db.get(CommandDef, command_id)
        if not row:
            raise HTTPException(404, "command does not exist")
        await require_writable(db, "command", command_id)
        if body.runner_id and await db.get(Runner, body.runner_id) is None:
            raise HTTPException(400, "the selected machine does not exist")
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        # `project_id` only when the client sent it — a partial PATCH (an old
        # client, a scripted tweak) must not silently turn a project command
        # back into a global one.
        if "project_id" in body.model_fields_set:
            if body.project_id and await db.get(Project, body.project_id) is None:
                raise HTTPException(422, "the project does not exist")
            row.project_id = body.project_id
        row.name = body.name.strip()
        row.description = body.description
        row.command = body.command
        row.timeout_s = body.timeout_s
        row.runner_id = body.runner_id
        if body.tag_ids is not None:
            await set_entity_tags(db, "command", row.id, body.tag_ids)
        _log(db, "command.updated", "command", row.id, {"runner_id": row.runner_id})
        await db.flush()
        return (await with_marks(db, "command", [await embed_tags(
            db, _rows(row), "command", row.id)]))[0]


@router.delete("/commands/{command_id}")
async def delete_command(command_id: str):
    """Deletes the definition — refused while a flow still points at it.

    A flow node with a dangling `command_id` would fail at run time; we say so
    already at delete time instead of breaking a graph quietly.
    """
    async with session_scope() as db:
        row = await db.get(CommandDef, command_id)
        if not row:
            raise HTTPException(404, "command does not exist")
        await require_writable(db, "command", command_id)
        used_by = await _usage(db)
        if used_by.get(command_id):
            raise HTTPException(
                409, f"this command is used by {used_by[command_id]} flow node(s) — "
                     f"remove it from those nodes first")
        await purge_entity_tags(db, "command", command_id)
        await db.delete(row)
        _log(db, "command.deleted", "command", command_id, {"name": row.name})
    return {"ok": True}
