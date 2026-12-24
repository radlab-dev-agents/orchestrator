"""Predefined Draft-flow prompts: the library behind the chat composer's
Prompts menu (shown while Draft flow mode is on).

A prompt is a scenario recipe — name, a one-line description for the picker,
and the body the user sends (after editing it) to steer the draft: which
node kinds to use, where the gates and loops go, what to propose when the
catalog lacks a fit. Scope follows the agents/commands: `project_id = NULL`
is a global prompt offered everywhere; otherwise the prompt belongs to one
project and is offered only in its context.

The starter library ships as `chat_prompts_seed.json` and is loaded on first
start (services/chat_prompts.py); afterwards this CRUD is the whole story.
"""
from __future__ import annotations

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...models import ChatPrompt, Project
from .common import _log, _rows
from .schemas import BulkDeleteIn, ChatPromptIn

router = APIRouter()


def _order():
    return (ChatPrompt.position, ChatPrompt.created_at)


@router.get("/chat-prompts")
async def list_chat_prompts(project_id: str | None = None, strict: bool = False):
    """`project_id` — a project id = the global library plus that project's own
    prompts; `global` = only the global library; absent = everything.
    `strict` (the Prompts tab) lists only the scope's own prompts: a project
    gets its own, no `project_id` means the global library only."""
    async with session_scope() as db:
        stmt = sa.select(ChatPrompt).order_by(*_order())
        if strict:
            if project_id and project_id != "global":
                stmt = stmt.where(ChatPrompt.project_id == project_id)
            else:
                stmt = stmt.where(ChatPrompt.project_id.is_(None))
        elif project_id == "global":
            stmt = stmt.where(ChatPrompt.project_id.is_(None))
        elif project_id:
            stmt = stmt.where(sa.or_(ChatPrompt.project_id.is_(None),
                                     ChatPrompt.project_id == project_id))
        rows = (await db.execute(stmt)).scalars().all()
        return [_rows(row) for row in rows]


@router.post("/chat-prompts")
async def create_chat_prompt(body: ChatPromptIn):
    async with session_scope() as db:
        if body.project_id and await db.get(Project, body.project_id) is None:
            raise HTTPException(422, "the project does not exist")
        last = (await db.execute(
            sa.select(sa.func.max(ChatPrompt.position)))).scalar() or 0
        row = ChatPrompt(
            name=body.name.strip(), description=body.description, body=body.body,
            position=int(last) + 1, project_id=body.project_id)
        db.add(row)
        _log(db, "prompt.created", "chat_prompt", row.id,
             {"name": row.name, "project_id": row.project_id})
        await db.flush()
        return _rows(row)


@router.get("/chat-prompts/{prompt_id}")
async def get_chat_prompt(prompt_id: str):
    async with session_scope() as db:
        row = await db.get(ChatPrompt, prompt_id)
        if not row:
            raise HTTPException(404, "prompt does not exist")
        return _rows(row)


@router.patch("/chat-prompts/{prompt_id}")
async def update_chat_prompt(prompt_id: str, body: ChatPromptIn):
    async with session_scope() as db:
        row = await db.get(ChatPrompt, prompt_id)
        if not row:
            raise HTTPException(404, "prompt does not exist")
        # `project_id` only when the client sent it — a partial PATCH must not
        # silently turn a project prompt back into a global one.
        if "project_id" in body.model_fields_set:
            if body.project_id and await db.get(Project, body.project_id) is None:
                raise HTTPException(422, "the project does not exist")
            row.project_id = body.project_id
        row.name = body.name.strip()
        row.description = body.description
        row.body = body.body
        _log(db, "prompt.updated", "chat_prompt", row.id, {"name": row.name})
        await db.flush()
        return _rows(row)


@router.post("/chat-prompts/bulk-delete")
async def bulk_delete_chat_prompts(body: BulkDeleteIn):
    """Delete several prompts at once (the Prompts tab's bulk bar);
    duplicates and unknown ids are skipped."""
    ids = list(dict.fromkeys(body.ids))
    async with session_scope() as db:
        rows = (await db.execute(
            sa.select(ChatPrompt).where(ChatPrompt.id.in_(ids)))).scalars().all()
        for row in rows:
            await db.delete(row)
        if rows:
            _log(db, "prompt.bulk_deleted", "chat_prompt", "",
                 {"count": len(rows)})
        await db.flush()
    return {"ok": True, "deleted": len(rows)}


@router.delete("/chat-prompts/{prompt_id}")
async def delete_chat_prompt(prompt_id: str):
    async with session_scope() as db:
        row = await db.get(ChatPrompt, prompt_id)
        if not row:
            raise HTTPException(404, "prompt does not exist")
        _log(db, "prompt.deleted", "chat_prompt", row.id, {"name": row.name})
        await db.delete(row)
        await db.flush()
        return {"deleted": prompt_id}
