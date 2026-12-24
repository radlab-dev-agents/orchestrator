"""Provider chats (Sessions tab -> Chats): conversations with a bare model of
a ModelProvider — no agent, no runner, no tools. Sending a message streams
the reply as SSE (`data:` JSON events: delta / done / error) and persists
both sides, so the transcript survives a reload or a dropped stream."""
from __future__ import annotations

import contextlib
import json
import logging
from types import SimpleNamespace

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from ...db import session_scope
from ...models import ModelProvider, Project, ProviderChat, ProviderMessage
from ...services.model_providers import ProviderError, stream_chat_events
from .common import _log, _rows
from .schemas import BulkDeleteIn, ProviderChatIn, ProviderChatPatchIn, ProviderMessageIn

router = APIRouter()
log = logging.getLogger("orchestrator.provider_chats")
HISTORY_CAP = 100


def _chat_row(chat: ProviderChat, provider_name: str | None = None,
              provider_kind: str | None = None) -> dict:
    item = _rows(chat)
    item["provider_name"] = provider_name
    item["provider_kind"] = provider_kind
    return item


@router.get("/provider-chats")
async def list_provider_chats(project_id: str | None = None, limit: int = 100):
    """`project_id` mirrors the sessions list: a project id, the literal
    `global` for chats without a project, absent = all."""
    async with session_scope() as db:
        stmt = (sa.select(ProviderChat, ModelProvider.name, ModelProvider.kind)
                .join(ModelProvider, ModelProvider.id == ProviderChat.provider_id)
                .order_by(ProviderChat.updated_at.desc()).limit(limit))
        if project_id == "global":
            stmt = stmt.where(ProviderChat.project_id.is_(None))
        elif project_id:
            stmt = stmt.where(ProviderChat.project_id == project_id)
        rows = (await db.execute(stmt)).all()
        return [_chat_row(chat, name, kind) for chat, name, kind in rows]


@router.post("/provider-chats")
async def create_provider_chat(body: ProviderChatIn):
    async with session_scope() as db:
        provider = await db.get(ModelProvider, body.provider_id)
        if not provider:
            raise HTTPException(404, "provider does not exist")
        project_id = body.project_id or None     # '' means Global, like the UI
        if project_id and await db.get(Project, project_id) is None:
            raise HTTPException(422, "the project does not exist")
        chat = ProviderChat(
            title=body.title.strip(), project_id=project_id,
            provider_id=provider.id, model=body.model.strip(),
            system_prompt=body.system_prompt)
        db.add(chat)
        _log(db, "provider_chat.created", "provider_chat", chat.id,
             {"provider": provider.name, "model": chat.model,
              "project_id": chat.project_id})
        await db.flush()
        return _chat_row(chat, provider.name, provider.kind)


@router.get("/provider-chats/{chat_id}")
async def get_provider_chat(chat_id: str):
    async with session_scope() as db:
        chat = await db.get(ProviderChat, chat_id)
        if not chat:
            raise HTTPException(404, "chat does not exist")
        provider = await db.get(ModelProvider, chat.provider_id)
        messages = (await db.execute(
            sa.select(ProviderMessage)
            .where(ProviderMessage.chat_id == chat_id)
            .order_by(ProviderMessage.created_at, ProviderMessage.id))).scalars().all()
        return {
            "chat": _chat_row(chat, provider.name if provider else None,
                              provider.kind if provider else None),
            "provider": _rows(provider) if provider else None,
            "messages": [_rows(m) for m in messages],
        }


@router.patch("/provider-chats/{chat_id}")
async def update_provider_chat(chat_id: str, body: ProviderChatPatchIn):
    async with session_scope() as db:
        chat = await db.get(ProviderChat, chat_id)
        if not chat:
            raise HTTPException(404, "chat does not exist")
        fields = body.model_fields_set
        if "provider_id" in fields and body.provider_id is not None:
            if await db.get(ModelProvider, body.provider_id) is None:
                raise HTTPException(404, "provider does not exist")
            chat.provider_id = body.provider_id
        if "model" in fields and body.model is not None:
            chat.model = body.model.strip()
        if "title" in fields and body.title is not None:
            chat.title = body.title.strip()
        if "system_prompt" in fields and body.system_prompt is not None:
            chat.system_prompt = body.system_prompt
        await db.flush()
        provider = await db.get(ModelProvider, chat.provider_id)
        return _chat_row(chat, provider.name if provider else None,
                         provider.kind if provider else None)


@router.delete("/provider-chats/{chat_id}")
async def delete_provider_chat(chat_id: str):
    async with session_scope() as db:
        chat = await db.get(ProviderChat, chat_id)
        if not chat:
            raise HTTPException(404, "chat does not exist")
        await db.execute(sa.delete(ProviderMessage)
                         .where(ProviderMessage.chat_id == chat_id))
        await db.delete(chat)
        _log(db, "provider_chat.deleted", "provider_chat", chat_id, {})
    return {"deleted": chat_id}


@router.post("/provider-chats/bulk-delete")
async def bulk_delete_provider_chats(body: BulkDeleteIn):
    """Delete many model chats at once (the Chats list's multi-select).
    Ids that are already gone are skipped, not an error."""
    ids = list(dict.fromkeys(body.ids))
    async with session_scope() as db:
        existing = []
        if ids:
            existing = (await db.execute(
                sa.select(ProviderChat.id)
                .where(ProviderChat.id.in_(ids)))).scalars().all()
        if existing:
            await db.execute(sa.delete(ProviderMessage)
                             .where(ProviderMessage.chat_id.in_(existing)))
            await db.execute(sa.delete(ProviderChat)
                             .where(ProviderChat.id.in_(existing)))
            _log(db, "provider_chat.bulk_deleted", "provider_chat", "",
                 {"count": len(existing)})
    return {"ok": True, "deleted": len(existing)}


async def _save_assistant(chat_id: str, text: str, thinking: str,
                          first_user_text: str) -> dict:
    """Persist the assistant reply (with its reasoning); title an untitled
    chat from its first user message (the way agent sessions acquire titles).
    Returns the row plus the (possibly newly set) title for the done event."""
    async with session_scope() as db:
        message = ProviderMessage(chat_id=chat_id, role="assistant",
                                  content=text, thinking=thinking)
        db.add(message)
        await db.flush()
        row = _rows(message)
        chat = await db.get(ProviderChat, chat_id)
        title = chat.title if chat else ""
        if chat is not None and not title:
            title = " ".join(first_user_text.split())[:60].strip()
            if title:
                chat.title = title
        return {"message": row, "title": title}


@router.post("/provider-chats/{chat_id}/messages")
async def send_provider_message(chat_id: str, body: ProviderMessageIn):
    content = body.content.strip()
    if not content:
        raise HTTPException(422, "the message is empty")
    async with session_scope() as db:
        chat = await db.get(ProviderChat, chat_id)
        if not chat:
            raise HTTPException(404, "chat does not exist")
        provider = await db.get(ModelProvider, chat.provider_id)
        if not provider:
            raise HTTPException(404, "provider does not exist")
        db.add(ProviderMessage(chat_id=chat_id, role="user", content=content))
        await db.flush()
        history = (await db.execute(
            sa.select(ProviderMessage)
            .where(ProviderMessage.chat_id == chat_id)
            .order_by(ProviderMessage.created_at, ProviderMessage.id))).scalars().all()
        payload = []
        if chat.system_prompt.strip():
            payload.append({"role": "system", "content": chat.system_prompt})
        payload += [{"role": m.role, "content": m.content}
                    for m in history[-HISTORY_CAP:]]
        # Snapshot what the stream needs: the ORM rows expire with the session.
        provider_view = SimpleNamespace(
            id=provider.id, name=provider.name, kind=provider.kind,
            base_url=provider.base_url, api_key=provider.api_key)
        model = chat.model

    async def gen():
        parts: list[str] = []
        think_parts: list[str] = []
        saved = False
        try:
            async for event in stream_chat_events(provider_view, model, payload):
                if event["type"] == "thinking":
                    think_parts.append(event["text"])
                    yield "data: " + json.dumps(
                        {"type": "thinking", "text": event["text"]}) + "\n\n"
                else:
                    parts.append(event["text"])
                    yield "data: " + json.dumps(
                        {"type": "delta", "text": event["text"]}) + "\n\n"
            result = await _save_assistant(
                chat_id, "".join(parts), "".join(think_parts), content)
            saved = True
            yield "data: " + json.dumps(
                {"type": "done", "message": result["message"],
                 "title": result["title"]}) + "\n\n"
        except ProviderError as exc:
            if parts or think_parts:
                with contextlib.suppress(Exception):
                    await _save_assistant(
                        chat_id, "".join(parts), "".join(think_parts), content)
                saved = True
            yield "data: " + json.dumps(
                {"type": "error", "message": str(exc)}) + "\n\n"
        finally:
            if (parts or think_parts) and not saved:   # client went away mid-reply
                with contextlib.suppress(Exception):
                    await _save_assistant(
                        chat_id, "".join(parts), "".join(think_parts), content)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
