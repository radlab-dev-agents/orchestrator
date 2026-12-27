"""Provider chats (Sessions tab -> Chats): conversations with a bare model of
a ModelProvider — no agent, no runner, no tools. Sending a message streams
the reply as SSE (`data:` JSON events: delta / done / error) and persists
both sides, so the transcript survives a reload or a dropped stream."""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from ...db import session_scope
from ...models import ModelProvider, Project, ProviderChat, ProviderMessage
from ...services import tags as tag_svc
from ...services.model_providers import EFFORTS, ProviderError, stream_chat_events
from .common import _log, _rows
from .schemas import ActivateVariantIn, BulkDeleteIn, ProviderChatIn, ProviderChatPatchIn, ProviderMessageIn
from .tags import embed_many, embed_tags, filter_by_tags, purge_entity_tags, require_tag_ids, set_entity_tags

router = APIRouter()
log = logging.getLogger("orchestrator.provider_chats")
HISTORY_CAP = 100

# Replies currently generating, by chat id. Each entry is a state dict with
# the background task producing it, the queue the SSE response drains, and
# the accumulated thinking/text snapshot the pane polls after leaving and
# coming back mid-reply (see _produce / stream-state below).
_ACTIVE: dict[str, dict] = {}


def _validate_effort(effort: str) -> str:
    if effort not in EFFORTS:
        raise HTTPException(422, f"effort must be one of: {', '.join(EFFORTS) or '(default)'}")
    return effort


def _chat_row(chat: ProviderChat, provider_name: str | None = None,
              provider_kind: str | None = None) -> dict:
    item = _rows(chat)
    item["provider_name"] = provider_name
    item["provider_kind"] = provider_kind
    item["generating"] = chat.id in _ACTIVE
    return item


@router.get("/provider-chats")
async def list_provider_chats(project_id: str | None = None, limit: int = 100,
                              tag_ids: list[str] | None = Query(default=None)):
    # A direct coroutine call sees the Query default, not None.
    if not isinstance(tag_ids, list):
        tag_ids = None
                              tag_ids: Annotated[list[str] | None, Query()] = None):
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
        if tag_ids is not None:
            stmt = await tag_svc.apply_tag_filter(db, stmt, "chat", tag_ids)
        rows = (await db.execute(stmt)).all()
        by_tags = await tag_svc.tags_by_entity(db, "chat", [chat.id for chat, _, _ in rows])
        out = []
        for chat, name, kind in rows:
            item = _chat_row(chat, name, kind)
            item["tags"] = by_tags.get(chat.id, [])
            stmt = await filter_by_tags(db, stmt, "chat", tag_ids)
        rows = (await db.execute(stmt)).all()
        tags_by_id = await embed_many(db, "chat", [chat.id for chat, _, _ in rows])
        out = []
        for chat, name, kind in rows:
            item = _chat_row(chat, name, kind)
            item["tags"] = tags_by_id.get(chat.id, [])
            out.append(item)
        return out


@router.post("/provider-chats")
async def create_provider_chat(body: ProviderChatIn):
    async with session_scope() as db:
        provider = await db.get(ModelProvider, body.provider_id)
        if not provider:
            raise HTTPException(404, "provider does not exist")
        project_id = body.project_id or None     # '' means Global, like the UI
        if project_id and await db.get(Project, project_id) is None:
            raise HTTPException(422, "the project does not exist")
        if body.tag_ids is not None:
            await tag_svc.require_tags_exist(db, body.tag_ids)   # 404 before any insert
            await require_tag_ids(db, body.tag_ids)
        chat = ProviderChat(
            title=body.title.strip(), project_id=project_id,
            provider_id=provider.id, model=body.model.strip(),
            system_prompt=body.system_prompt,
            effort=_validate_effort(body.effort.strip()))
        db.add(chat)
        _log(db, "provider_chat.created", "provider_chat", chat.id,
             {"provider": provider.name, "model": chat.model,
              "project_id": chat.project_id})
        await db.flush()
        if body.tag_ids is not None:
            await tag_svc.set_entity_tags(db, "chat", chat.id, body.tag_ids)
        return await tag_svc.with_tags(db, _chat_row(chat, provider.name, provider.kind),
                                       "chat", chat.id)
            await set_entity_tags(db, "chat", chat.id, body.tag_ids)
        return await embed_tags(db, _chat_row(chat, provider.name, provider.kind),
                                "chat", chat.id)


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
            "chat": await tag_svc.with_tags(
            "chat": await embed_tags(
                db, _chat_row(chat, provider.name if provider else None,
                              provider.kind if provider else None),
                "chat", chat.id),
            "provider": _rows(provider) if provider else None,
            "messages": [_rows(m) for m in messages],
            "generating": chat_id in _ACTIVE,
        }


@router.patch("/provider-chats/{chat_id}")
async def update_provider_chat(chat_id: str, body: ProviderChatPatchIn):
    async with session_scope() as db:
        chat = await db.get(ProviderChat, chat_id)
        if not chat:
            raise HTTPException(404, "chat does not exist")
        if body.tag_ids is not None:
            await tag_svc.require_tags_exist(db, body.tag_ids)   # 404 before any mutation
            await require_tag_ids(db, body.tag_ids)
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
        if "effort" in fields and body.effort is not None:
            chat.effort = _validate_effort(body.effort.strip())
        if body.tag_ids is not None:
            await tag_svc.set_entity_tags(db, "chat", chat.id, body.tag_ids)
        await db.flush()
        if body.tag_ids is not None:
            await set_entity_tags(db, "chat", chat.id, body.tag_ids)
        provider = await db.get(ModelProvider, chat.provider_id)
        return await tag_svc.with_tags(
        return await embed_tags(
            db, _chat_row(chat, provider.name if provider else None,
                          provider.kind if provider else None),
            "chat", chat.id)


@router.delete("/provider-chats/{chat_id}")
async def delete_provider_chat(chat_id: str):
    async with session_scope() as db:
        chat = await db.get(ProviderChat, chat_id)
        if not chat:
            raise HTTPException(404, "chat does not exist")
        _cancel_generation(chat_id)
        await purge_entity_tags(db, "chat", chat_id)
        await db.execute(sa.delete(ProviderMessage)
                         .where(ProviderMessage.chat_id == chat_id))
        await tag_svc.delete_entity_tags(db, "chat", chat.id)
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
            for cid in existing:
                _cancel_generation(cid)
                await tag_svc.delete_entity_tags(db, "chat", cid)
                await purge_entity_tags(db, "chat", cid)
            await db.execute(sa.delete(ProviderMessage)
                             .where(ProviderMessage.chat_id.in_(existing)))
            await db.execute(sa.delete(ProviderChat)
                             .where(ProviderChat.id.in_(existing)))
            _log(db, "provider_chat.bulk_deleted", "provider_chat", "",
                 {"count": len(existing)})
    return {"ok": True, "deleted": len(existing)}



def _slots(rows: list[ProviderMessage]) -> list[dict]:
    """Group the flat rows into conversation slots: user rows stand alone;
    an assistant root carries its regeneration variants (fork_of_id=root)
    and names the active one."""
    variants: dict[str, list[ProviderMessage]] = {}
    for row in rows:
        if row.fork_of_id:
            variants.setdefault(row.fork_of_id, []).append(row)
    slots = []
    for row in rows:
        if row.fork_of_id:
            continue
        if row.role != "assistant":
            slots.append({"root": row, "variants": [row], "active_id": row.id})
            continue
        family = [row, *sorted(variants.get(row.id, []),
                                key=lambda v: (v.created_at, v.id))]
        active_id = row.active_variant_id or row.id
        if active_id not in {v.id for v in family}:
            active_id = row.id
        slots.append({"root": row, "variants": family, "active_id": active_id})
    return slots


def _active(slot: dict) -> ProviderMessage:
    return next(v for v in slot["variants"] if v.id == slot["active_id"])


def _history_payload(slots: list[dict], system_prompt: str,
                     upto: int | None = None) -> list[dict]:
    """What a completion sees: the system prompt plus the ACTIVE variant of
    every slot before `upto` (all slots by default), capped like before."""
    chosen = slots if upto is None else slots[:upto]
    messages = [{"role": _active(s).role, "content": _active(s).content}
                for s in chosen]
    messages = messages[-HISTORY_CAP:]
    if system_prompt.strip():
        messages = [{"role": "system", "content": system_prompt}, *messages]
    return messages


async def _load(db, chat_id: str):
    chat = await db.get(ProviderChat, chat_id)
    if not chat:
        return None, None, []
    provider = await db.get(ModelProvider, chat.provider_id)
    rows = (await db.execute(
        sa.select(ProviderMessage)
        .where(ProviderMessage.chat_id == chat_id)
        .order_by(ProviderMessage.created_at, ProviderMessage.id))).scalars().all()
    return chat, provider, rows


def _provider_view(provider) -> SimpleNamespace:
    return SimpleNamespace(id=provider.id, name=provider.name, kind=provider.kind,
                           base_url=provider.base_url, api_key=provider.api_key,
                           timeout_s=getattr(provider, "timeout_s", 0) or 0)


async def _save_reply(chat_id: str, text: str, thinking: str, first_user_text: str,
                      fork_of_id: str | None = None) -> dict:
    """Persist an assistant reply — as a new variant of `fork_of_id`'s slot
    when regenerating (and make it the active one), else as a fresh slot.
    Titles an untitled chat from the first user message. Returns the row
    plus the (possibly newly set) title for the stream's done event."""
    async with session_scope() as db:
        message = ProviderMessage(chat_id=chat_id, role="assistant", content=text,
                                  thinking=thinking, fork_of_id=fork_of_id)
        db.add(message)
        await db.flush()
        row = _rows(message)
        title = ""
        if fork_of_id:
            root = await db.get(ProviderMessage, fork_of_id)
            if root is not None:
                root.active_variant_id = message.id
        else:
            chat = await db.get(ProviderChat, chat_id)
            title = chat.title if chat else ""
            if chat is not None and not title:
                title = " ".join(first_user_text.split())[:60].strip()
                if title:
                    chat.title = title
        return {"message": row, "title": title}


async def _produce(state: dict, chat_id: str, provider_view, model: str,
                 effort: str, payload: list[dict], first_user_text: str,
                 fork_of_id: str | None = None) -> None:
    """Run one generation to its end, whoever is (or is not) reading:
    events land in the state's queue and snapshot, and whatever arrived is
    persisted — complete, provider-errored, or stopped — activating the
    new variant when regenerating. The reader going away changes nothing."""
    parts: list[str] = []
    think_parts: list[str] = []
    try:
        async for event in stream_chat_events(provider_view, model, payload,
                                              effort=effort):
            if event["type"] == "thinking":
                think_parts.append(event["text"])
                state["thinking"] = "".join(think_parts)
                await state["queue"].put(
                    {"type": "thinking", "text": event["text"]})
            else:
                parts.append(event["text"])
                state["text"] = "".join(parts)
                await state["queue"].put(
                    {"type": "delta", "text": event["text"]})
    except ProviderError as exc:
        state["error"] = str(exc)
    except asyncio.CancelledError:
        state["cancelled"] = True
        current = asyncio.current_task()
        if current is not None and hasattr(current, "uncancel"):
            current.uncancel()   # the stop was honored; let the save below run
    text, thinking = "".join(parts), "".join(think_parts)
    result = None
    if text or thinking or (not state["error"] and not state["cancelled"]):
        try:
            result = await _save_reply(chat_id, text, thinking,
                                       first_user_text, fork_of_id)
        except Exception:   # the chat was deleted under the reply, a db hiccup…
            log.exception("provider reply for chat %s could not be saved", chat_id)
    if state["error"]:
        await state["queue"].put({"type": "error", "message": state["error"]})
    elif not state["cancelled"]:
        done = {"type": "done", "message": (result or {}).get("message"),
                "title": (result or {}).get("title", "")}
        if fork_of_id:
            done["root_id"] = fork_of_id
        await state["queue"].put(done)
    state["done"] = True
    _ACTIVE.pop(chat_id, None)
    await state["queue"].put(None)   # wake the drainer (its end-of-stream)


async def _drain(state: dict):
    """The SSE response body: queue items as `data:` lines until the
    producer's end-of-stream marker. A reader leaving early just stops
    draining — the producer keeps going into the snapshot."""
    while True:
        item = await state["queue"].get()
        if item is None:
            return
        yield "data: " + json.dumps(item) + "\n\n"


def _start_generation(chat_id: str, provider_view, model: str, effort: str,
                      payload: list[dict], first_user_text: str,
                      fork_of_id: str | None = None) -> dict:
    state = {"queue": asyncio.Queue(), "task": None, "thinking": "",
             "text": "", "error": None, "done": False, "cancelled": False,
             "fork_of_id": fork_of_id}
    _ACTIVE[chat_id] = state
    state["task"] = asyncio.create_task(_produce(
        state, chat_id, provider_view, model, effort, payload,
        first_user_text, fork_of_id))
    return state


def _cancel_generation(chat_id: str) -> None:
    state = _ACTIVE.get(chat_id)
    if state is not None and state["task"] is not None \
            and not state["task"].done():
        state["task"].cancel()

def _sse(gen) -> StreamingResponse:
    return StreamingResponse(
        gen, media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/provider-chats/{chat_id}/stream-state")
async def provider_chat_stream_state(chat_id: str):
    """Snapshot of the reply currently generating in this chat — the pane
    polls this after leaving and coming back mid-reply. Not generating
    (finished, stopped, or never started) answers all-empty."""
    state = _ACTIVE.get(chat_id)
    if state is None:
        return {"generating": False, "thinking": "", "text": "",
                "error": None, "fork_of_id": None}
    return {"generating": not state["done"], "thinking": state["thinking"],
            "text": state["text"], "error": state["error"],
            "fork_of_id": state["fork_of_id"]}


@router.post("/provider-chats/{chat_id}/stop")
async def stop_provider_generation(chat_id: str):
    """Stop the reply generating in this chat: the text/thinking arrived so
    far is persisted (like a dropped stream used to), the rest is not
    awaited. 404 when nothing is generating there."""
    state = _ACTIVE.get(chat_id)
    if state is None or state["task"] is None or state["task"].done():
        raise HTTPException(404, "nothing is generating in this chat")
    state["task"].cancel()
    await asyncio.gather(state["task"], return_exceptions=True)
    return {"ok": True, "stopped": True}


@router.post("/provider-chats/{chat_id}/messages")
async def send_provider_message(chat_id: str, body: ProviderMessageIn):
    content = body.content.strip()
    if not content:
        raise HTTPException(422, "the message is empty")
    async with session_scope() as db:
        chat, provider, _rows_before = await _load(db, chat_id)
        if chat is None:
            raise HTTPException(404, "chat does not exist")
        if provider is None:
            raise HTTPException(404, "provider does not exist")
        if chat_id in _ACTIVE:
            raise HTTPException(409, "this chat is already generating a reply")
        db.add(ProviderMessage(chat_id=chat_id, role="user", content=content))
        await db.flush()
        _chat, _provider, rows = await _load(db, chat_id)
        payload = _history_payload(_slots(rows), chat.system_prompt)
        # Snapshot what the stream needs: the ORM rows expire with the session.
        view = _provider_view(provider)
        model, effort = chat.model, chat.effort
    return _sse(_drain(_start_generation(
        chat_id, view, model, effort, payload, content)))


@router.post("/provider-chats/{chat_id}/messages/{message_id}/regenerate")
async def regenerate_provider_message(chat_id: str, message_id: str):
    """Re-run the exchange that produced this reply as a new variant of its
    slot (the old answer stays reachable through the variant pager). The
    history is everything before the slot — switched variants included."""
    async with session_scope() as db:
        chat, provider, rows = await _load(db, chat_id)
        if chat is None:
            raise HTTPException(404, "chat does not exist")
        if provider is None:
            raise HTTPException(404, "provider does not exist")
        slots = _slots(rows)
        idx = next((i for i, s in enumerate(slots)
                    if any(v.id == message_id for v in s["variants"])), None)
        if idx is None:
            raise HTTPException(404, "message does not exist")
        if slots[idx]["root"].role != "assistant":
            raise HTTPException(422, "only assistant replies can be regenerated")
        if chat_id in _ACTIVE:
            raise HTTPException(409, "this chat is already generating a reply")
        payload = _history_payload(slots, chat.system_prompt, upto=idx)
        view = _provider_view(provider)
        model, effort = chat.model, chat.effort
        root_id = slots[idx]["root"].id
    return _sse(_drain(_start_generation(
        chat_id, view, model, effort, payload, "", fork_of_id=root_id)))


@router.post("/provider-chats/{chat_id}/messages/{message_id}/activate-variant")
async def activate_provider_variant(chat_id: str, message_id: str,
                                    body: ActivateVariantIn):
    """Make another variant of this reply's slot the shown one."""
    async with session_scope() as db:
        chat, _provider, rows = await _load(db, chat_id)
        if chat is None:
            raise HTTPException(404, "chat does not exist")
        slot = next((s for s in _slots(rows)
                     if any(v.id == message_id for v in s["variants"])), None)
        if slot is None or slot["root"].role != "assistant":
            raise HTTPException(404, "message does not exist")
        if body.variant_id not in {v.id for v in slot["variants"]}:
            raise HTTPException(404, "variant does not exist")
        slot["root"].active_variant_id = body.variant_id
        await db.flush()
        return {"ok": True, "root_id": slot["root"].id,
                "active_variant_id": body.variant_id}


def _drop_variant(slot: dict, target: ProviderMessage,
                  kept: list[ProviderMessage]) -> None:
    """Re-root a slot after its root row goes away: the earliest surviving
    variant becomes the root (the others re-point at it) and stays/shows
    active when it (or another survivor) was the active one."""
    if target.fork_of_id or not kept:
        return
    new_root = kept[0]
    new_root.fork_of_id = None
    for variant in kept[1:]:
        variant.fork_of_id = new_root.id
    new_root.active_variant_id = (
        slot["active_id"] if slot["active_id"] in {v.id for v in kept}
        else new_root.id)


@router.delete("/provider-chats/{chat_id}/messages/{message_id}")
async def delete_provider_message(chat_id: str, message_id: str,
                                  cascade: bool = False):
    """Delete a message like a session turn, but variant-aware:

    - a user message takes its reply (and family) with it;
    - an assistant message removes only that one variant — its siblings
      stay switchable (the earliest survivor becomes the new root);
    - `cascade=true` ("this and later") removes the selected message plus
      every following SLOT (whole families), leaving the selected slot's
      other variants untouched.

    Slots — not row timestamps — define "later": a variant regenerated
    minutes ago still belongs to its question's slot, so rewinding from an
    early answer no longer catches variants regenerated later elsewhere,
    and rewinding from a late-regenerated variant still drops the
    messages that followed its question."""
    async with session_scope() as db:
        chat, _provider, rows = await _load(db, chat_id)
        if chat is None:
            raise HTTPException(404, "chat does not exist")
        if chat_id in _ACTIVE:
            raise HTTPException(409, "stop the generating reply before deleting messages")
        slots = _slots(rows)
        idx = next((i for i, s in enumerate(slots)
                    if any(v.id == message_id for v in s["variants"])), None)
        if idx is None:
            raise HTTPException(404, "message does not exist")
        slot = slots[idx]
        target = next(v for v in slot["variants"] if v.id == message_id)
        victims: set[str] = set()
        if cascade:
            victims = {target.id}
            for s in slots[idx + 1:]:
                victims |= {v.id for v in s["variants"]}
        elif target.fork_of_id:
            victims = {target.id}
        elif target.role == "user":
            victims = {target.id}
            if idx + 1 < len(slots) and slots[idx + 1]["root"].role == "assistant":
                victims |= {v.id for v in slots[idx + 1]["variants"]}
        else:
            victims = {target.id}
        if slot["root"].role == "assistant":
            kept = [v for v in slot["variants"] if v.id not in victims]
            _drop_variant(slot, target, kept)
        if victims:
            await db.execute(sa.delete(ProviderMessage)
                             .where(ProviderMessage.id.in_(victims)))
        for s in slots:      # a root whose active variant just went away shows itself
            root = s["root"]
            if root.id not in victims and root.active_variant_id in victims:
                root.active_variant_id = root.id
        _log(db, "provider_message.deleted", "provider_chat", chat_id,
             {"count": len(victims), "cascade": cascade})
    return {"deleted": len(victims)}
