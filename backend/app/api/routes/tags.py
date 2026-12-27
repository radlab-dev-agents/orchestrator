"""Tags: global colored labels for agents, flows, plans, sessions and chats.

Thin handlers over `services/tags.py` — all validation, uniqueness and
assignment logic lives there. Status codes are frozen: 400 for an
`entity_type` outside the five on the generic write path, 404 for unknown
tag/entity ids, 409 for case-insensitive name collisions, 422 for invalid
names/colors/payloads. POST returns 200, like every create in this codebase.
"""
from __future__ import annotations

import random

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...models import Agent, ChatSession, Flow, FlowChain, ProviderChat, Tag
from ...services import tags as tag_svc
from .common import _log
from .schemas import EntityTagsIn, TagIn, TagPatch

router = APIRouter()

# entity_type (public string) -> model, for the generic write path.
_ENTITY_MODELS = {
    "agent": Agent,
    "flow": Flow,
    "plan": FlowChain,
    "session": ChatSession,
    "chat": ProviderChat,
}


@router.get("/tags")
async def list_tags():
    """Every tag, sorted by name case-insensitively (tie-broken by id)."""
    async with session_scope() as db:
        tags = (await db.execute(sa.select(Tag))).scalars().all()
        tags = sorted(tags, key=lambda tag: (tag.name.casefold(), tag.id))
        return await tag_svc.tags_out(db, tags)


@router.post("/tags")
async def create_tag(body: TagIn):
    async with session_scope() as db:
        # 422 before 409: validate name and color, then uniqueness.
        name = await tag_svc.clean_tag_name(body.name)
        color = (random.choice(tag_svc.PALETTE) if body.color is None
                 else await tag_svc.validate_tag_color(body.color))
        await tag_svc.ensure_unique_name(db, name)
        tag = Tag(name=name, color=color)
        db.add(tag)
        await db.flush()
        _log(db, "tag.created", "tag", tag.id, {"name": name})
        return await tag_svc.tag_out(db, tag)


@router.get("/tags/{tag_id}")
async def get_tag(tag_id: str):
    async with session_scope() as db:
        tag = await db.get(Tag, tag_id)
        if not tag:
            raise HTTPException(404, "tag does not exist")
        return await tag_svc.tag_out(db, tag)


@router.patch("/tags/{tag_id}")
async def update_tag(tag_id: str, body: TagPatch):
    async with session_scope() as db:
        tag = await db.get(Tag, tag_id)
        if not tag:
            raise HTTPException(404, "tag does not exist")
        # 404, then 422, then 409. Null/omitted fields stay unchanged.
        name = (await tag_svc.clean_tag_name(body.name)
                if body.name is not None else None)
        color = (await tag_svc.validate_tag_color(body.color)
                 if body.color is not None else None)
        if name is not None:
            await tag_svc.ensure_unique_name(db, name, exclude_id=tag.id)
        if name is not None:
            tag.name = name
        if color is not None:
            tag.color = color
        _log(db, "tag.updated", "tag", tag.id)
        await db.flush()
        return await tag_svc.tag_out(db, tag)


@router.delete("/tags/{tag_id}")
async def delete_tag(tag_id: str):
    async with session_scope() as db:
        tag = await db.get(Tag, tag_id)
        if not tag:
            raise HTTPException(404, "tag does not exist")
        await db.delete(tag)   # entity_tags rows follow via ON DELETE CASCADE
        _log(db, "tag.deleted", "tag", tag_id, {})
        await db.flush()
        return {"ok": True}


@router.put("/tags/entities/{entity_type}/{entity_id}")
async def set_entity_tags(entity_type: str, entity_id: str, body: EntityTagsIn):
    """Replace the entity's tag set. Checks in order: entity_type (400),
    entity existence (404), then every tag id (404) — no change on error."""
    model = _ENTITY_MODELS.get(entity_type)
    if model is None:
        raise HTTPException(400, f"unknown entity_type: {entity_type!r} "
                                 f"(expected one of: {', '.join(_ENTITY_MODELS)})")
    async with session_scope() as db:
        if await db.get(model, entity_id) is None:
            raise HTTPException(404, f"{entity_type} does not exist")
        embedded = await tag_svc.set_entity_tags(db, entity_type, entity_id, body.tag_ids)
        _log(db, "entity.tags", entity_type, entity_id,
             {"tag_ids": list(dict.fromkeys(body.tag_ids))})
        return {"entity_type": entity_type, "entity_id": entity_id, "tags": embedded}
