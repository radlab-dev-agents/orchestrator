"""Pinning and archiving of anything (services/marks.py): one write, two lists."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...services import marks as marks_svc
from .common import _log
from .schemas import MarksIn

router = APIRouter()


@router.get("/pins")
async def list_pins(project_id: str | None = None):
    """Everything pinned, messages included; `project_id` = that project's and the global."""
    async with session_scope() as db:
        return await marks_svc.list_marked(db, "pinned", project_id)


@router.get("/archive")
async def list_archive(project_id: str | None = None):
    """Everything archived, the newest first."""
    async with session_scope() as db:
        return await marks_svc.list_marked(db, "archived", project_id)


@router.post("/marks")
async def set_marks(body: MarksIn):
    """Pin/unpin (`pinned`) and archive/unarchive (`archived`) one or many things of a kind.

    Answers with what was changed and what was refused, and why — a run that is still
    going or a flow that starts by itself cannot be archived."""
    readonly = body.readonly if body.readonly is not None else body.read_only
    if body.pinned is None and body.archived is None and readonly is None:
        raise HTTPException(422, "say what to change: `pinned`, `archived` or `readonly`")
    async with session_scope() as db:
        try:
            result = await marks_svc.set_marks(db, body.entity_type, body.ids,
                                               pinned=body.pinned, archived=body.archived,
                                               readonly=readonly)
        except marks_svc.UnknownMarkTypeError as exc:
            raise HTTPException(400, str(exc)) from exc
        if body.archived is not None:
            for entity_id in result["updated"]:
                _log(db, f"{body.entity_type}.{'archived' if body.archived else 'unarchived'}",
                     body.entity_type, entity_id)
        return result
