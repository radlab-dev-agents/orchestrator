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
"""Tags: global colored labels and their assignments to the five entity types.

Thin HTTP layer over `services/tags.py` (which owns every rule and raises its
own error types). The mapping here is the frozen contract of
`docs/tags-api-spec.md` §9: unknown ids 404, name collisions 409, invalid
name/color 422, an unknown `entity_type` on the generic PUT 400. All handlers
open their own `session_scope()` and return 200, like the rest of the API.

The helpers below are shared by the five entity route modules so `tag_ids`
behaves identically everywhere: validate before mutating, replace on a list,
leave untouched on `null`/omitted, and embed `tags` in every response.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...services import tags as tag_service
from ...services.tags import (
    DuplicateTagError,
    EntityNotFoundError,
    TagNotFoundError,
    TagValidationError,
    UnknownEntityTypeError,
    UnknownTagError,
)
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

# --------------------------------------------------------------------------- #
#  Error mapping: service errors -> HTTP status
# --------------------------------------------------------------------------- #
def _as_http(exc: Exception) -> HTTPException:
    if isinstance(exc, UnknownEntityTypeError):
        return HTTPException(400, str(exc))
    if isinstance(exc, (TagNotFoundError, UnknownTagError, EntityNotFoundError)):
        return HTTPException(404, str(exc))
    if isinstance(exc, DuplicateTagError):
        return HTTPException(409, str(exc))
    if isinstance(exc, TagValidationError):
        return HTTPException(422, str(exc))
    return HTTPException(400, str(exc))


# --------------------------------------------------------------------------- #
#  Shared helpers for the entity routes
# --------------------------------------------------------------------------- #
async def require_tag_ids(db, tag_ids: list[str]) -> None:
    """404 on the first unknown tag id — call before any mutation."""
    try:
        await tag_service.validate_tag_ids(db, tag_ids)
    except (TagNotFoundError, UnknownTagError) as exc:
        raise HTTPException(404, str(exc)) from exc


async def set_entity_tags(db, entity_type: str, entity_id: str, tag_ids: list[str]) -> None:
    """Replace an entity's tags, converting service errors to HTTP ones."""
    try:
        await tag_service.set_entity_tags(db, entity_type, entity_id, tag_ids)
    except Exception as exc:  # mapped below; only service errors reach here
        raise _as_http(exc) from exc


async def filter_by_tags(db, stmt, entity_type: str, tag_ids: list[str]):
    """List-endpoint `tag_ids` filter: unknown id -> 404, else OR EXISTS."""
    try:
        return await tag_service.apply_tag_filter(db, stmt, entity_type, tag_ids)
    except (TagNotFoundError, UnknownTagError) as exc:
        raise HTTPException(404, str(exc)) from exc


async def embed_tags(db, row: dict, entity_type: str, entity_id: str) -> dict:
    """Sets `row["tags"]` to the entity's embedded tags (always present)."""
    return await tag_service.with_tags(db, row, entity_type, entity_id)


async def embed_many(db, entity_type: str, entity_ids) -> dict[str, list[dict]]:
    """`{entity_id: embedded tags}` for a list response, in one query."""
    return await tag_service.tags_by_entity(db, entity_type, entity_ids)


async def purge_entity_tags(db, entity_type: str, entity_id: str) -> None:
    """Drop one entity's assignments (entity deletion; tags themselves stay)."""
    await tag_service.purge_entity_tags(db, entity_type, entity_id)


# --------------------------------------------------------------------------- #
#  Tag CRUD
# --------------------------------------------------------------------------- #
@router.get("/tags")
async def list_tags():
    async with session_scope() as db:
        return await tag_service.serialize_tags(db, await tag_service.list_tags(db))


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
        try:
            tag = await tag_service.create_tag(db, body.name, color=body.color)
        except (DuplicateTagError, TagValidationError) as exc:
            raise _as_http(exc) from exc
        _log(db, "tag.created", "tag", tag.id, {"name": tag.name})
        await db.flush()
        return await tag_service.serialize_tag(db, tag)


@router.get("/tags/{tag_id}")
async def get_tag(tag_id: str):
    async with session_scope() as db:
        tag = await db.get(Tag, tag_id)
        if not tag:
            raise HTTPException(404, "tag does not exist")
        return await tag_svc.tag_out(db, tag)
        try:
            tag = await tag_service.get_tag_or_404(db, tag_id)
        except TagNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        return await tag_service.serialize_tag(db, tag)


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
        try:
            tag = await tag_service.get_tag_or_404(db, tag_id)
            # Precedence: 404, then 422, then 409 — validate the color before
            # the service checks the name clash.
            if body.color is not None:
                tag_service.validate_color(body.color)
            tag = await tag_service.update_tag(db, tag, name=body.name, color=body.color)
        except (TagNotFoundError, DuplicateTagError, TagValidationError) as exc:
            raise _as_http(exc) from exc
        _log(db, "tag.updated", "tag", tag.id, {"name": tag.name})
        await db.flush()
        return await tag_service.serialize_tag(db, tag)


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
        try:
            await tag_service.delete_tag(db, tag_id)
        except TagNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        _log(db, "tag.deleted", "tag", tag_id, {})
    return {"ok": True}


# --------------------------------------------------------------------------- #
#  Generic assignment write path
# --------------------------------------------------------------------------- #
@router.put("/tags/entities/{entity_type}/{entity_id}")
async def set_tags_for_entity(entity_type: str, entity_id: str, body: EntityTagsIn):
    async with session_scope() as db:
        try:
            # 400 before the entity/tag 404s: the type is checked first.
            tag_service.normalize_entity_type(entity_type)
            tags = await tag_service.set_entity_tags(db, entity_type, entity_id,
                                                     body.tag_ids)
        except (UnknownEntityTypeError, TagNotFoundError, UnknownTagError,
                EntityNotFoundError) as exc:
            raise _as_http(exc) from exc
        return {
            "entity_type": tag_service.normalize_entity_type(entity_type),
            "entity_id": entity_id,
            "tags": [tag_service.tag_embedded(tag) for tag in tags],
        }
