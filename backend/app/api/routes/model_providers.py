"""Model providers (Runtime menu): Ollama and OpenAI-compatible endpoints a
provider chat talks to directly. Providers are global; their chats carry the
scope. Deleting a provider deletes its chats with it (the UI says so)."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query

from ...db import session_scope
from ...models import ModelProvider, ProviderChat, ProviderMessage
from ...services import model_providers as providers
from ...services.marks import only_archived, with_marks
from ...services.secretbox import decrypt, preview, seal
from .common import _log, _rows
from .schemas import BulkDeleteIn, ModelProviderIn, ModelProviderPatchIn, ProviderTestIn
from .tags import embed_many, embed_tags, filter_by_tags, purge_entity_tags, require_tag_ids, set_entity_tags

router = APIRouter()
log = logging.getLogger("syqenza.model_providers")


def _out(provider) -> dict:
    """Never send the key itself: a masked hint is enough for the form and the list."""
    row = _rows(provider)
    key = provider.api_key or ""
    try:
        hint = preview(decrypt(key)) if key else ""
    except ValueError:
        hint = "••••(unreadable)"  # the encryption key changed: don't break the list
    row["api_key"] = hint
    return row


def _validate_kind(kind: str) -> str:
    if kind not in providers.KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(providers.KINDS)}")
    return kind


@router.get("/model-providers")
async def list_model_providers(tag_ids: list[str] | None = Query(default=None),
                               archived: bool | None = None):
    if not isinstance(tag_ids, list):
        tag_ids = None
    async with session_scope() as db:
        stmt = sa.select(ModelProvider).order_by(ModelProvider.created_at)
        if tag_ids is not None:
            stmt = await filter_by_tags(db, stmt, "provider", tag_ids)
        stmt = only_archived(stmt, "provider", archived)
        rows = (await db.execute(stmt)).scalars().all()
        counts = dict((await db.execute(
            sa.select(ProviderChat.provider_id, sa.func.count())
            .group_by(ProviderChat.provider_id))).all())
        tags_by_id = await embed_many(db, "provider", [provider.id for provider in rows])
        out = []
        for provider in rows:
            item = _out(provider)
            item["chats"] = counts.get(provider.id, 0)
            item["tags"] = tags_by_id.get(provider.id, [])
            out.append(item)
        return await with_marks(db, "provider", out)


@router.post("/model-providers")
async def create_model_provider(body: ModelProviderIn):
    async with session_scope() as db:
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        provider = ModelProvider(
            name=body.name.strip(), kind=_validate_kind(body.kind),
            base_url=providers.normalize_host(body.base_url),
            api_key=seal(body.api_key.strip()),
            default_model=body.default_model.strip(),
            timeout_s=max(0.0, body.timeout_s))
        db.add(provider)
        _log(db, "model_provider.created", "model_provider", provider.id,
             {"name": provider.name, "kind": provider.kind})
        await db.flush()
        if body.tag_ids is not None:
            await set_entity_tags(db, "provider", provider.id, body.tag_ids)
        return await embed_tags(db, _out(provider), "provider", provider.id)


@router.get("/model-providers/{provider_id}")
async def get_model_provider(provider_id: str):
    async with session_scope() as db:
        provider = await db.get(ModelProvider, provider_id)
        if not provider:
            raise HTTPException(404, "provider does not exist")
        return await embed_tags(db, _out(provider), "provider", provider.id)


@router.patch("/model-providers/{provider_id}")
async def update_model_provider(provider_id: str, body: ModelProviderPatchIn):
    async with session_scope() as db:
        provider = await db.get(ModelProvider, provider_id)
        if not provider:
            raise HTTPException(404, "provider does not exist")
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        fields = body.model_fields_set
        if "kind" in fields and body.kind is not None:
            provider.kind = _validate_kind(body.kind)
        if "name" in fields and body.name is not None:
            provider.name = body.name.strip()
        if "base_url" in fields and body.base_url is not None:
            provider.base_url = providers.normalize_host(body.base_url)
        if "api_key" in fields and body.api_key is not None:
            provider.api_key = seal(body.api_key.strip())
        if "default_model" in fields and body.default_model is not None:
            provider.default_model = body.default_model.strip()
        if "timeout_s" in fields and body.timeout_s is not None:
            provider.timeout_s = max(0.0, body.timeout_s)
        if body.tag_ids is not None:
            await set_entity_tags(db, "provider", provider.id, body.tag_ids)
        _log(db, "model_provider.updated", "model_provider", provider.id,
             {"fields": sorted(fields)})
        await db.flush()
        return await embed_tags(db, _out(provider), "provider", provider.id)


@router.delete("/model-providers/{provider_id}")
async def delete_model_provider(provider_id: str):
    async with session_scope() as db:
        provider = await db.get(ModelProvider, provider_id)
        if not provider:
            raise HTTPException(404, "provider does not exist")
        chat_ids = (await db.execute(
            sa.select(ProviderChat.id)
            .where(ProviderChat.provider_id == provider_id))).scalars().all()
        if chat_ids:
            for cid in chat_ids:
                await purge_entity_tags(db, "chat", cid)
            await db.execute(sa.delete(ProviderMessage)
                             .where(ProviderMessage.chat_id.in_(chat_ids)))
            await db.execute(sa.delete(ProviderChat)
                             .where(ProviderChat.id.in_(chat_ids)))
        await purge_entity_tags(db, "provider", provider_id)
        await db.delete(provider)
        _log(db, "model_provider.deleted", "model_provider", provider_id,
             {"chats": len(chat_ids)})
    return {"deleted": provider_id, "chats": len(chat_ids)}


@router.post("/model-providers/bulk-delete")
async def bulk_delete_model_providers(body: BulkDeleteIn):
    """Delete many providers at once (the Providers view's select bar),
    taking their chats and messages along. Unknown ids are skipped."""
    ids = list(dict.fromkeys(body.ids))
    async with session_scope() as db:
        existing = []
        if ids:
            existing = (await db.execute(
                sa.select(ModelProvider.id)
                .where(ModelProvider.id.in_(ids)))).scalars().all()
        chats = 0
        if existing:
            chat_ids = (await db.execute(
                sa.select(ProviderChat.id)
                .where(ProviderChat.provider_id.in_(existing)))).scalars().all()
            chats = len(chat_ids)
            if chat_ids:
                for cid in chat_ids:
                    await purge_entity_tags(db, "chat", cid)
                await db.execute(sa.delete(ProviderMessage)
                                 .where(ProviderMessage.chat_id.in_(chat_ids)))
                await db.execute(sa.delete(ProviderChat)
                                 .where(ProviderChat.id.in_(chat_ids)))
            for pid in existing:
                await purge_entity_tags(db, "provider", pid)
            await db.execute(sa.delete(ModelProvider)
                             .where(ModelProvider.id.in_(existing)))
            _log(db, "model_provider.bulk_deleted", "model_provider", "",
                 {"count": len(existing), "chats": chats})
    return {"ok": True, "deleted": len(existing), "chats": chats}


@router.get("/model-providers/{provider_id}/models")
async def list_provider_models(provider_id: str):
    async with session_scope() as db:
        provider = await db.get(ModelProvider, provider_id)
        if not provider:
            raise HTTPException(404, "provider does not exist")
        try:
            models = await providers.fetch_models(provider)
        except providers.ProviderError as exc:
            raise HTTPException(502, str(exc)) from None
        return {"models": models}


@router.post("/model-providers/{provider_id}/test")
async def test_model_provider(provider_id: str, timeout: float = 10.0):
    """Reachability probe = the model list itself: ok + models, or the reason.
    The Providers view calls this with a short `timeout` to paint each card's
    online/offline pill without waiting on dead hosts."""
    timeout = min(max(timeout, 0.5), 30.0)
    async with session_scope() as db:
        provider = await db.get(ModelProvider, provider_id)
        if not provider:
            raise HTTPException(404, "provider does not exist")
        try:
            models = await providers.fetch_models(provider, timeout=timeout)
        except providers.ProviderError as exc:
            return {"ok": False, "error": str(exc), "models": []}
        return {"ok": True, "error": None, "models": models}


@router.post("/model-providers/test-connection")
async def test_provider_connection(body: ProviderTestIn):
    """Test the values currently in the add/edit form, saved or not. A null
    api_key falls back to the stored key of `provider_id` (the edit form's
    "blank = keep it"), an empty string means no key."""
    api_key = body.api_key
    timeout_s = body.timeout_s or 0
    async with session_scope() as db:
        if (api_key is None or not timeout_s) and body.provider_id:
            provider = await db.get(ModelProvider, body.provider_id)
            if not provider:
                raise HTTPException(404, "provider does not exist")
            if api_key is None:
                try:
                    api_key = decrypt(provider.api_key or "")
                except ValueError as exc:
                    return {"ok": False, "error": str(exc), "models": []}
            if not timeout_s:
                timeout_s = provider.timeout_s or 0
        view = SimpleNamespace(
            name="provider", kind=_validate_kind(body.kind),
            base_url=providers.normalize_host(body.base_url), api_key=api_key or "",
            timeout_s=timeout_s)
    try:
        models = await providers.fetch_models(view)
    except providers.ProviderError as exc:
        return {"ok": False, "error": str(exc), "models": []}
    return {"ok": True, "error": None, "models": models}
