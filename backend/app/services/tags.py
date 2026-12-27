"""Tags: colored labels assignable to agents, flows, plans, sessions and chats.

All tag logic lives here; the routes stay thin. Every function takes the
caller's `db` (an `AsyncSession`) and **never commits** — the caller's
`session_scope` owns the transaction. All raise `HTTPException` directly
with the frozen codes: 400 for an unknown `entity_type` on the generic
write path, 404 for unknown tag ids, 409 for case-insensitive name
collisions, 422 for invalid names/colors.
"""
from __future__ import annotations

import re

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import EntityTag, Tag

# The five public entity_type strings, in the frozen `usage_by_type` key order.
ENTITY_TYPES = ("agent", "flow", "plan", "session", "chat")

# Frozen palette: picked with `random.choice` when a create omits/nulls `color`.
PALETTE: list[str] = ["#6366f1", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444",
                      "#8b5cf6", "#ec4899", "#14b8a6", "#f97316", "#84cc16",
                      "#06b6d4", "#eab308"]

COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MAX_NAME_LENGTH = 120


def _check_entity_type(entity_type: str) -> str:
    if entity_type not in ENTITY_TYPES:
        raise HTTPException(400, f"unknown entity_type: {entity_type!r} "
                                 f"(expected one of: {', '.join(ENTITY_TYPES)})")
    return entity_type


async def clean_tag_name(value) -> str:
    """The trimmed name, or 422: non-string, blank after trimming, over 120."""
    if not isinstance(value, str):
        raise HTTPException(422, "tag name must be a string")
    name = value.strip()
    if not name:
        raise HTTPException(422, "tag name must not be empty")
    if len(name) > MAX_NAME_LENGTH:
        raise HTTPException(422, f"tag name is too long (max {MAX_NAME_LENGTH} characters)")
    return name


async def validate_tag_color(value) -> str:
    """The color verbatim, or 422 unless it is exactly `#RRGGBB`."""
    if not isinstance(value, str) or not COLOR_RE.match(value):
        raise HTTPException(422, "color must be a #RRGGBB hex value")
    return value


async def ensure_unique_name(db: AsyncSession, name: str, *,
                             exclude_id: str | None = None) -> None:
    """409 if a *different* tag already has this (trimmed) name in any casing."""
    rows = (await db.execute(
        sa.select(Tag).where(sa.func.lower(Tag.name) == name.lower()))).scalars().all()
    for other in rows:
        if other.id != exclude_id:
            raise HTTPException(409, f"a tag named {name!r} already exists")


async def require_tags_exist(db: AsyncSession, tag_ids: list[str]) -> None:
    """404 on the first unknown id. Checks ALL ids before any mutation."""
    if not tag_ids:
        return
    found = set((await db.execute(
        sa.select(Tag.id).where(Tag.id.in_(tag_ids)))).scalars().all())
    for tag_id in tag_ids:
        if tag_id not in found:
            raise HTTPException(404, f"tag does not exist: {tag_id}")


async def set_entity_tags(db: AsyncSession, entity_type: str, entity_id: str,
                          tag_ids: list[str]) -> list[dict]:
    """Replace an entity's tag set exactly (duplicates assigned once).

    Validates `entity_type` (400) and every tag id (404) BEFORE deleting
    anything; then deletes the entity's existing rows, inserts the new ones,
    flushes, and returns the embedded tags. Does NOT verify the entity
    itself — routes load the entity first (404).
    """
    _check_entity_type(entity_type)
    await require_tags_exist(db, tag_ids)
    await db.execute(sa.delete(EntityTag).where(
        EntityTag.entity_type == entity_type, EntityTag.entity_id == entity_id))
    for tag_id in dict.fromkeys(tag_ids):
        db.add(EntityTag(entity_type=entity_type, entity_id=entity_id, tag_id=tag_id))
    await db.flush()
    return (await tags_by_entity(db, entity_type, [entity_id]))[entity_id]


async def delete_entity_tags(db: AsyncSession, entity_type: str, entity_id: str) -> None:
    """Delete this entity's assignments only — tags and other entities stay."""
    await db.execute(sa.delete(EntityTag).where(
        EntityTag.entity_type == entity_type, EntityTag.entity_id == entity_id))


async def tags_by_entity(db: AsyncSession, entity_type: str,
                         entity_ids: list[str]) -> dict[str, list[dict]]:
    """Batch: `{entity_id: [embedded tags]}`; missing ids map to `[]`.

    Embedded tags carry exactly `id`, `name`, `color`, sorted by
    `name.casefold()`, tie-broken by `id`.
    """
    result: dict[str, list[dict]] = {entity_id: [] for entity_id in entity_ids}
    if not entity_ids:
        return result
    rows = (await db.execute(
        sa.select(EntityTag.entity_id, Tag.id, Tag.name, Tag.color)
        .join(Tag, Tag.id == EntityTag.tag_id)
        .where(EntityTag.entity_type == entity_type,
               EntityTag.entity_id.in_(entity_ids)))).all()
    for entity_id, tag_id, name, color in rows:
        result.setdefault(entity_id, []).append(
            {"id": tag_id, "name": name, "color": color})
    for embedded in result.values():
        embedded.sort(key=lambda tag: (tag["name"].casefold(), tag["id"]))
    return result


async def with_tags(db: AsyncSession, row: dict, entity_type: str, entity_id: str) -> dict:
    """Set `row["tags"]` to the entity's embedded tags (always present)."""
    row["tags"] = (await tags_by_entity(db, entity_type, [entity_id]))[entity_id]
    return row


async def _usage_by_tag(db: AsyncSession, tag_ids: list[str]) -> dict[str, dict[str, int]]:
    """Distinct-entity counts per type, one query: `{tag_id: {entity_type: n}}`."""
    counts: dict[str, dict[str, int]] = {}
    if not tag_ids:
        return counts
    rows = (await db.execute(
        sa.select(EntityTag.tag_id, EntityTag.entity_type,
                  sa.func.count(sa.func.distinct(EntityTag.entity_id)))
        .where(EntityTag.tag_id.in_(tag_ids))
        .group_by(EntityTag.tag_id, EntityTag.entity_type))).all()
    for tag_id, entity_type, n in rows:
        counts.setdefault(tag_id, {})[entity_type] = n
    return counts


def _usage_out(per_type: dict[str, int]) -> dict[str, int]:
    """Zero-filled, exactly the five keys in the frozen order."""
    return {entity_type: per_type.get(entity_type, 0) for entity_type in ENTITY_TYPES}


async def tag_out(db: AsyncSession, tag: Tag) -> dict:
    """TagOut (§5), usage computed live."""
    usage = await _usage_by_tag(db, [tag.id])
    return {
        "id": tag.id,
        "name": tag.name,
        "color": tag.color,
        "created_at": tag.created_at.isoformat() if tag.created_at else None,
        "updated_at": tag.updated_at.isoformat() if tag.updated_at else None,
        "usage_by_type": _usage_out(usage.get(tag.id, {})),
    }


async def tags_out(db: AsyncSession, tags: list[Tag]) -> list[dict]:
    """Batch TagOuts — one usage query for the whole list."""
    usage = await _usage_by_tag(db, [tag.id for tag in tags])
    return [{
        "id": tag.id,
        "name": tag.name,
        "color": tag.color,
        "created_at": tag.created_at.isoformat() if tag.created_at else None,
        "updated_at": tag.updated_at.isoformat() if tag.updated_at else None,
        "usage_by_type": _usage_out(usage.get(tag.id, {})),
    } for tag in tags]


async def apply_tag_filter(db: AsyncSession, stmt, entity_type: str,
                           tag_ids: list[str]):
    """Validate every filter id (404), then AND an EXISTS subquery on
    `entity_tags` — OR across the given ids. Routes call it only when
    `tag_ids` is not None, so an absent parameter stays unfiltered."""
    await require_tags_exist(db, tag_ids)
    exists = sa.select(EntityTag).where(
        EntityTag.entity_type == entity_type,
        EntityTag.tag_id.in_(tag_ids)).exists()
    return stmt.where(exists)
