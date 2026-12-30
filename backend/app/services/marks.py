"""Pinned and archived: two marks anything in the application can carry.

Both live in one table, `entity_marks`, keyed by `(entity_type, entity_id)` like the tag
assignments, so a new kind of thing needs no column of its own. Two exceptions keep the
column they always had, because the engine and the backup read it there: an agent is
archived by `agents.is_archived`, a message of an agent chat is pinned by `turns.pinned`.
Everything outside this module asks here and never sees the difference.

Archiving only puts a thing out of sight: whatever points at it still works, and bringing
it back restores it exactly. So it is refused for a thing that is still busy or that would
go on starting by itself — it must not keep working where nobody looks.

Like `services/tags.py`, this module only flushes; committing stays with the caller.
"""
from __future__ import annotations

import re

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from ..models import (
    Agent,
    ChatSession,
    EntityMark,
    EnvSet,
    Flow,
    FlowRun,
    PlanRun,
    ProviderChat,
    ProviderMessage,
    Trigger,
    Turn,
    utcnow,
)
from .chat_branches import strip_branch_context
from .tags import ENTITY_TYPE_MODELS

# What can be marked. Messages can be pinned, but there is nothing to archive in them.
MODELS: dict[str, type] = {
    **ENTITY_TYPE_MODELS, "env": EnvSet, "turn": Turn, "message": ProviderMessage,
}
MESSAGE_TYPES = ("turn", "message")
MAX_LISTED = 300                       # of one kind, the newest marks first

_ACTIVE_RUN = ("pending", "running", "waiting")
_ACTIVE_TURN = ("queued", "running", "waiting_approval")
_MARKDOWN = re.compile(r"\*\*|`+|^\s*#+\s+", re.M)      # what only decorates the words
_DRAFT_CATALOG = re.compile(r"<flow-draft.*?</flow-draft>", re.S)


class UnknownMarkTypeError(ValueError):
    """The entity type cannot be marked (400)."""


class ReadOnlyError(ValueError):
    """A definition edit was attempted on a read-only entity (409)."""


# Only definition kinds carry a read-only lock.
READONLY_TYPES = ("agent", "flow", "prompt", "command")
_READONLY_LABELS = {"agent": "agent", "flow": "flow", "prompt": "prompt", "command": "command"}


async def is_readonly(db: AsyncSession, entity_type: str, entity_id: str) -> bool:
    mark = await db.get(EntityMark, (entity_type, entity_id))
    return bool(mark and mark.readonly_at)


async def require_writable(db: AsyncSession, entity_type: str, entity_id: str) -> None:
    """Raise ReadOnlyError when the entity is read-only (definition edits only)."""
    if await is_readonly(db, entity_type, entity_id):
        label = _READONLY_LABELS.get(entity_type, entity_type)
        raise ReadOnlyError(f"this {label} is read-only — unlock it to edit")


def _model(entity_type: str) -> type:
    model = MODELS.get(entity_type)
    if model is None:
        raise UnknownMarkTypeError(f"unknown entity_type: {entity_type!r} "
                                   f"(expected one of: {', '.join(MODELS)})")
    return model


# --------------------------------------------------------------------------- #
#  Reading
# --------------------------------------------------------------------------- #
def only_archived(stmt, entity_type: str, archived: bool | None):
    """The `archived` filter of a list endpoint: True, False, or None = both."""
    if archived is None:
        return stmt
    if entity_type == "agent":
        return stmt.where(Agent.is_archived.is_(archived))
    model = _model(entity_type)
    mark = aliased(EntityMark)             # the caller's query may join the marks itself
    marked = sa.exists().where(mark.entity_type == entity_type, mark.entity_id == model.id,
                               mark.archived_at.is_not(None))
    return stmt.where(marked if archived else ~marked)


async def with_marks(db: AsyncSession, entity_type: str, rows: list[dict]) -> list[dict]:
    """Sets `pinned`, `archived` and `readonly` on every row (each has an `id`)."""
    marks = {}
    if rows:
        marks = {mark.entity_id: mark for mark in (await db.execute(sa.select(EntityMark).where(
            EntityMark.entity_type == entity_type,
            EntityMark.entity_id.in_([row["id"] for row in rows])))).scalars()}
    for row in rows:
        mark = marks.get(row["id"])
        row["pinned"] = bool(mark and mark.pinned_at)
        row["archived"] = (bool(row.get("is_archived")) if entity_type == "agent"
                           else bool(mark and mark.archived_at))
        row["readonly"] = bool(mark and mark.readonly_at)
        row["read_only"] = row["readonly"]
    return rows


def _words(text: str, limit: int = 160) -> str:
    """The first words of a message, as its writer typed them."""
    text = _MARKDOWN.sub("", _DRAFT_CATALOG.sub("", strip_branch_context(text or "")))
    return " ".join(text.split())[:limit]


async def _names(db: AsyncSession, model, ids) -> dict[str, object]:
    ids = {value for value in ids if value}
    if not ids:
        return {}
    return {row.id: row for row in (await db.execute(
        sa.select(model).where(model.id.in_(ids)))).scalars()}


async def _describe(db: AsyncSession, entity_type: str, rows: list) -> list[dict]:
    """One line per thing: what it is called, what it belongs to and where it lives."""
    if entity_type == "turn":
        chats = await _names(db, ChatSession, [row.session_id for row in rows])
        return [{"title": _words(row.prompt) or f"Message {row.seq}", "note": _words(row.result_text),
                 "sub": getattr(chats.get(row.session_id), "title", "") or "Chat",
                 "parent_id": row.session_id,
                 "project_id": getattr(chats.get(row.session_id), "project_id", None)}
                for row in rows]
    if entity_type == "message":
        chats = await _names(db, ProviderChat, [row.chat_id for row in rows])
        return [{"title": _words(row.content) or "Message", "note": "",
                 "sub": getattr(chats.get(row.chat_id), "title", "") or "Chat",
                 "parent_id": row.chat_id,
                 "project_id": getattr(chats.get(row.chat_id), "project_id", None)}
                for row in rows]
    if entity_type == "run":
        flows = await _names(db, Flow, [row.flow_id for row in rows])
        return [{"title": flows[row.flow_id].name if row.flow_id in flows else "Run",
                 "sub": str((row.inputs or {}).get("task") or "")[:120], "status": row.status,
                 "started_at": (row.started_at or row.created_at).isoformat(),
                 "project_id": row.project_id
                 or (flows[row.flow_id].project_id if row.flow_id in flows else None)}
                for row in rows]
    if entity_type == "session":
        agents = await _names(db, Agent, [row.agent_id for row in rows])
        return [{"title": row.title or "Chat", "project_id": row.project_id,
                 "emoji": agents[row.agent_id].emoji if row.agent_id in agents else "",
                 "sub": agents[row.agent_id].name if row.agent_id in agents else ""} for row in rows]
    if entity_type == "chat":
        return [{"title": row.title or "Chat", "sub": row.model, "project_id": row.project_id}
                for row in rows]
    return [{"title": getattr(row, "name", None) or getattr(row, "title", None) or "—",
             "sub": _words(getattr(row, "description", "") or "", 120),
             "emoji": getattr(row, "emoji", "") or "",
             "project_id": getattr(row, "project_id", None)} for row in rows]


async def list_marked(db: AsyncSession, which: str, project_id: str | None = None) -> list[dict]:
    """Everything pinned (`which="pinned"`) or archived, the newest mark first.

    A pinned thing that is archived too waits in the archive; its pin comes back with it.
    `project_id` keeps the things of that project and the ones of no project.
    """
    out: list[dict] = []
    for entity_type, model in MODELS.items():
        if which == "archived" and entity_type in MESSAGE_TYPES:
            continue
        when = EntityMark.pinned_at if which == "pinned" else EntityMark.archived_at
        stmt = sa.select(model, when).outerjoin(EntityMark, sa.and_(
            EntityMark.entity_type == entity_type, EntityMark.entity_id == model.id))
        if entity_type == "turn":
            # A summary point is pinned by itself; only what somebody pinned is listed.
            stmt = stmt.where(Turn.pinned.is_(True), Turn.checkpoint.is_(False))
        elif entity_type == "agent" and which == "archived":
            stmt = stmt.where(Agent.is_archived.is_(True))
        else:
            stmt = stmt.where(when.is_not(None))
        if which == "pinned" and entity_type not in MESSAGE_TYPES:
            stmt = only_archived(stmt, entity_type, False)
        found = (await db.execute(stmt.order_by(
            sa.func.coalesce(when, getattr(model, "updated_at", model.created_at)).desc())
            .limit(MAX_LISTED))).all()
        rows = [row for row, _ in found]
        lines = await _describe(db, entity_type, rows)
        for (row, at), line in zip(found, lines, strict=True):
            at = at or getattr(row, "updated_at", None) or row.created_at
            out.append({"entity_type": entity_type, "id": row.id, "at": at.isoformat(), **line})
    if project_id:
        # A project is its own scope: it stays in sight whichever one is being worked in.
        wanted = (None, "") if project_id == "global" else (None, "", project_id)
        out = [row for row in out if row["entity_type"] == "project"
               or row["project_id"] in wanted]
    out.sort(key=lambda row: row["at"], reverse=True)
    return out


# --------------------------------------------------------------------------- #
#  Writing
# --------------------------------------------------------------------------- #
async def _busy(db: AsyncSession, entity_type: str, row) -> str | None:
    """Why this thing cannot be archived now, or None."""
    if entity_type == "run" and row.status in _ACTIVE_RUN:
        return "the run is not finished yet — stop it first"
    if entity_type == "session":
        active = (await db.execute(sa.select(Turn.id).where(
            Turn.session_id == row.id, Turn.status.in_(_ACTIVE_TURN)).limit(1))).first()
        if active:
            return "an answer is still being written in this chat"
    if entity_type == "flow":
        from .triggers import held_triggers  # triggers → engine → services: not at import time
        live = set((await db.execute(sa.select(Trigger.id).where(
            Trigger.flow_id == row.id, Trigger.enabled.is_(True)))).scalars())
        if live - set(await held_triggers(db)):
            return "it still starts automatically — switch that off first"
    if entity_type == "plan":
        running = (await db.execute(sa.select(PlanRun.id).where(
            PlanRun.chain_id == row.id, PlanRun.status.in_(("pending", "running"))).limit(1))).first()
        if running:
            return "the plan is running — wait for it or stop it first"
        ids = [step.get("trigger_id") for step in row.steps or [] if isinstance(step, dict)]
        live = (await db.execute(sa.select(Trigger.id).where(
            Trigger.id.in_([i for i in ids if i]), Trigger.enabled.is_(True)).limit(1))).first()
        if row.enabled and live:
            return "it still starts by itself — pause it first"
    return None


async def set_marks(db: AsyncSession, entity_type: str, ids: list[str], *,
                    pinned: bool | None = None, archived: bool | None = None,
                    readonly: bool | None = None, read_only: bool | None = None) -> dict:
    """Pin/unpin, archive/unarchive and lock/unlock read-only. One refused thing
    never stops the others: `{"updated": [ids], "refused": [{"id", "reason"}]}`."""
    if readonly is None:
        readonly = read_only
    model = _model(entity_type)
    if archived is not None and entity_type in MESSAGE_TYPES:
        raise UnknownMarkTypeError("a message can be pinned, not archived")
    if readonly is not None and entity_type not in READONLY_TYPES:
        raise UnknownMarkTypeError(
            f"only {', '.join(READONLY_TYPES)} can be read-only, not {entity_type!r}")
    updated: list[str] = []
    refused: list[dict] = []
    for entity_id in dict.fromkeys(ids):
        row = await db.get(model, entity_id)
        reason = "it does not exist any more" if row is None else (
            await _busy(db, entity_type, row) if archived else None)
        if reason:
            refused.append({"id": entity_id, "reason": reason})
            continue
        updated.append(entity_id)
        if entity_type == "turn":
            row.pinned = bool(pinned)
            continue
        if entity_type == "agent" and archived is not None:
            row.is_archived = archived
        mark = await db.get(EntityMark, (entity_type, entity_id))
        if mark is None:
            mark = EntityMark(entity_type=entity_type, entity_id=entity_id)
            db.add(mark)
        # Marking again keeps the first date: the order of the lists stays put.
        if pinned is not None:
            mark.pinned_at = (mark.pinned_at or utcnow()) if pinned else None
        if archived is not None:
            mark.archived_at = (mark.archived_at or utcnow()) if archived else None
        if readonly is not None:
            mark.readonly_at = (mark.readonly_at or utcnow()) if readonly else None
        if mark.pinned_at is None and mark.archived_at is None and mark.readonly_at is None:
            await db.flush()
            await db.delete(mark)
    await db.flush()
    return {"updated": updated, "refused": refused}


async def forget(db: AsyncSession, entity_type: str, ids) -> None:
    """Drops the marks of things being deleted (tagged ones go through `purge_entity_tags`)."""
    await db.execute(sa.delete(EntityMark).where(
        EntityMark.entity_type == entity_type, EntityMark.entity_id.in_(ids)))


def archived_run_sessions():
    """The chats opened by archived runs — they leave the list of chats with their run."""
    from ..models import NodeRun
    return sa.select(NodeRun.session_id).join(FlowRun, FlowRun.id == NodeRun.flow_run_id).join(
        EntityMark, sa.and_(EntityMark.entity_type == "run", EntityMark.entity_id == FlowRun.id,
                            EntityMark.archived_at.is_not(None))
    ).where(NodeRun.session_id.is_not(None))
