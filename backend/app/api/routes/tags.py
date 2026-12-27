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
        try:
            tag = await tag_service.get_tag_or_404(db, tag_id)
        except TagNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        return await tag_service.serialize_tag(db, tag)


@router.patch("/tags/{tag_id}")
async def update_tag(tag_id: str, body: TagPatch):
    async with session_scope() as db:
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
