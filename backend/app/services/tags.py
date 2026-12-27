"""Tags: the persistence/service layer behind colored tags.

This module is deliberately HTTP-free: every function takes a SQLAlchemy
session as its first argument (the `session_scope()` pattern used by the
routes) and only flushes — committing stays with the caller, exactly as in
the other services. It works with both an `AsyncSession` and a plain
`Session`; the only difference is whether the session calls return
awaitables, which `_maybe_await` absorbs.

Rules (see docs/tags-acceptance-criteria.md):

- Tag names are stored trimmed and are unique case-insensitively.
- `color` is `#RRGGBB` (exactly `#` plus six hex digits). When omitted or
  `None`, a color is picked randomly from the frozen `TAG_COLOR_PALETTE`.
- Assignments live in `entity_tags`, keyed by the polymorphic pair
  `(entity_type, entity_id)`. `entity_type` is one of `agent`, `flow`,
  `plan`, `session`, `chat`; `plan` is a `FlowChain`, `session` a
  `ChatSession` and `chat` a `ProviderChat`.
- `set_entity_tags` validates the entity type, the entity and every tag id
  *before* touching any assignment, so a bad id changes nothing.
- Usage is computed live from `entity_tags`, zero-filled for all five
  entity types.
"""
from __future__ import annotations

import inspect
import random
import re
from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from ..models import (
    TAG_COLOR_PALETTE,
    Agent,
    ChatSession,
    EntityTag,
    Flow,
    FlowChain,
    ProviderChat,
    Tag,
)

__all__ = [
    "COLOR_PATTERN",
    "ENTITY_MODELS",
    "ENTITY_TYPE_MODELS",
    "ENTITY_TYPES",
    "HEX_COLOR_RE",
    "TAG_COLOR_PALETTE",
    "PALETTE",
    "DEFAULT_COLOR_PALETTE",
    "TAG_PALETTE",
    "DEFAULT_PALETTE",
    # errors
    "TagError",
    "TagValidationError",
    "InvalidColorError",
    "InvalidTagNameError",
    "DuplicateTagError",
    "DuplicateTagNameError",
    "TagConflictError",
    "TagNotFoundError",
    "UnknownTagError",
    "EntityNotFoundError",
    "UnknownEntityTypeError",
    "NotFoundError",
    # pure helpers
    "normalize_tag_name",
    "is_valid_color",
    "is_hex_color",
    "validate_color",
    "validate_hex_color",
    "random_color",
    "random_default_color",
    "default_color",
    "pick_default_color",
    "choose_random_color",
    "normalize_entity_type",
    "empty_usage",
    "zero_usage",
    "tag_embedded",
    "embedded_tag",
    "sort_tags",
    # tag CRUD
    "get_tag",
    "get_tag_by_id",
    "get_tag_or_404",
    "get_tag_by_name",
    "find_tag_by_name",
    "get_or_create_tag",
    "get_or_create_by_name",
    "find_or_create_tag",
    "ensure_tag",
    "create_tag",
    "create",
    "list_tags",
    "get_all_tags",
    "update_tag",
    "patch_tag",
    "rename_tag",
    "delete_tag",
    "remove_tag",
    # assignments
    "get_entity",
    "validate_entity",
    "validate_tag_ids",
    "set_entity_tags",
    "set_tags_for_entity",
    "replace_entity_tags",
    "assign_tags",
    "get_entity_tags",
    "list_entity_tags",
    "get_entity_tag_ids",
    "list_entity_tag_ids",
    "tags_by_entity",
    "with_tags",
    "apply_tag_filter",
    "clear_entity_tags",
    "remove_entity_tags",
    "purge_entity_tags",
    "delete_entity_tags",
    "delete_tags_for_entity",
    "entity_ids_for_tags",
    "entities_with_any_tag",
    # usage / serialization
    "usage_by_type",
    "tag_usage",
    "get_tag_usage",
    "usage_for_tag",
    "usage_counts",
    "all_usage_counts",
    "usage_for_all_tags",
    "serialize_tag",
    "tag_out",
    "tag_to_dict",
    "serialize_tags",
    "list_tag_outs",
]

# --------------------------------------------------------------------------- #
#  Constants
# --------------------------------------------------------------------------- #
# Re-exported from models.py so there is exactly one frozen palette; the
# names below are the same list under the aliases callers use.
PALETTE = TAG_COLOR_PALETTE
DEFAULT_COLOR_PALETTE = TAG_COLOR_PALETTE
TAG_PALETTE = TAG_COLOR_PALETTE
DEFAULT_PALETTE = TAG_COLOR_PALETTE

ENTITY_TYPES: tuple[str, ...] = ("agent", "flow", "plan", "session", "chat")

ENTITY_TYPE_MODELS: dict[str, type] = {
    "agent": Agent,
    "flow": Flow,
    "plan": FlowChain,
    "session": ChatSession,
    "chat": ProviderChat,
}
ENTITY_MODELS = ENTITY_TYPE_MODELS

COLOR_PATTERN = r"#[0-9A-Fa-f]{6}"
HEX_COLOR_RE = re.compile(rf"^{COLOR_PATTERN}$")


# --------------------------------------------------------------------------- #
#  Errors — the routes map these to 404 / 409 / 422; unit callers can catch
#  them as LookupError / ValueError too.
# --------------------------------------------------------------------------- #
class TagError(Exception):
    """Base class for tag-service errors; `status_code` is the HTTP mapping."""

    status_code = 400


class TagValidationError(TagError, ValueError):
    status_code = 422


class InvalidColorError(TagValidationError):
    """A supplied color is not `#RRGGBB`."""


class InvalidTagNameError(TagValidationError):
    """A tag name is missing, empty or whitespace-only."""


class DuplicateTagError(TagError, ValueError):
    status_code = 409


# Aliases for the same conflict.
DuplicateTagNameError = DuplicateTagError
TagConflictError = DuplicateTagError


class TagNotFoundError(TagError, LookupError):
    status_code = 404


# An unknown tag id inside a `tag_ids` list is a tag-not-found, not a
# separate kind of error.
UnknownTagError = TagNotFoundError


class EntityNotFoundError(TagError, LookupError):
    status_code = 404


class UnknownEntityTypeError(TagError, ValueError):
    status_code = 422


# Generic not-found, for callers that do not care which side was missing.
NotFoundError = TagNotFoundError


# --------------------------------------------------------------------------- #
#  Session plumbing — AsyncSession and Session both work.
# --------------------------------------------------------------------------- #
async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value


async def _execute(session, stmt):
    return await _maybe_await(session.execute(stmt))


async def _get(session, model, pk):
    return await _maybe_await(session.get(model, pk))


async def _flush(session):
    await _maybe_await(session.flush())


async def _rollback(session):
    await _maybe_await(session.rollback())


async def _delete(session, obj):
    await _maybe_await(session.delete(obj))


# --------------------------------------------------------------------------- #
#  Pure helpers (no session)
# --------------------------------------------------------------------------- #
def normalize_tag_name(name) -> str:
    """The stored form of a tag name: trimmed, non-empty."""
    if not isinstance(name, str) or not name.strip():
        raise InvalidTagNameError("a tag name is required")
    return name.strip()


def is_valid_color(color) -> bool:
    """True only for `#` plus exactly six hex digits."""
    return isinstance(color, str) and HEX_COLOR_RE.match(color) is not None


# Same predicate under the other natural name.
is_hex_color = is_valid_color


def validate_color(color) -> str:
    """Returns `color` verbatim when valid, raises InvalidColorError else."""
    if not is_valid_color(color):
        raise InvalidColorError(f"color must be #RRGGBB, got {color!r}")
    return color


validate_hex_color = validate_color


def random_color() -> str:
    """A random member of the frozen palette."""
    return random.choice(TAG_COLOR_PALETTE)


random_default_color = random_color
default_color = random_color
pick_default_color = random_color
choose_random_color = random_color


def normalize_entity_type(entity_type) -> str:
    """The canonical (lower-case) entity type, or UnknownEntityTypeError."""
    if not isinstance(entity_type, str) or entity_type.strip().lower() not in ENTITY_TYPE_MODELS:
        raise UnknownEntityTypeError(
            f"unknown entity type {entity_type!r} (expected one of {', '.join(ENTITY_TYPES)})")
    return entity_type.strip().lower()


def empty_usage() -> dict[str, int]:
    """Usage with all five keys, zero-filled, in ENTITY_TYPES order."""
    return {entity_type: 0 for entity_type in ENTITY_TYPES}


zero_usage = empty_usage


def sort_tags(tags: Iterable[Tag]) -> list[Tag]:
    """Tags sorted by name case-insensitively — the display order everywhere."""
    return sorted(tags, key=lambda tag: (tag.name or "").lower())


def tag_embedded(tag: Tag) -> dict:
    """The `{id, name, color}` shape embedded on entity responses."""
    return {"id": tag.id, "name": tag.name, "color": tag.color}


embedded_tag = tag_embedded


# --------------------------------------------------------------------------- #
#  Lookups
# --------------------------------------------------------------------------- #
async def get_tag(session, tag_id):
    """The tag with this id, or None."""
    if not tag_id:
        return None
    return await _get(session, Tag, tag_id)


get_tag_by_id = get_tag


async def get_tag_or_404(session, tag_id) -> Tag:
    tag = await get_tag(session, tag_id)
    if tag is None:
        raise TagNotFoundError(f"tag does not exist: {tag_id!r}")
    return tag


async def get_tag_by_name(session, name, *, case_insensitive: bool = True):
    """The tag with this name (trimmed), or None. Case-insensitive by default."""
    if not isinstance(name, str) or not name.strip():
        return None
    name = name.strip()
    if case_insensitive:
        stmt = sa.select(Tag).where(sa.func.lower(Tag.name) == name.lower())
    else:
        stmt = sa.select(Tag).where(Tag.name == name)
    return (await _execute(session, stmt)).scalars().first()


find_tag_by_name = get_tag_by_name


async def get_entity(session, entity_type, entity_id):
    """The entity row for `(entity_type, entity_id)`, or None.

    Raises UnknownEntityTypeError for a type outside the five taggable ones.
    """
    model = ENTITY_TYPE_MODELS[normalize_entity_type(entity_type)]
    if not entity_id:
        return None
    return await _get(session, model, entity_id)


async def validate_entity(session, entity_type, entity_id):
    """The entity row, raising instead of returning None when it is missing."""
    entity = await get_entity(session, entity_type, entity_id)
    if entity is None:
        raise EntityNotFoundError(
            f"{normalize_entity_type(entity_type)} does not exist: {entity_id!r}")
    return entity


async def validate_tag_ids(session, tag_ids) -> list[Tag]:
    """Deduplicated tags for `tag_ids` (first occurrence wins).

    Raises UnknownTagError when any id is unknown — before anything is
    written, so callers can rely on "all or nothing".
    """
    if tag_ids is None:
        raise TagValidationError("tag_ids is required")
    unique_ids = list(dict.fromkeys(tag_ids))
    if not unique_ids:
        return []
    rows = (await _execute(
        session, sa.select(Tag).where(Tag.id.in_(unique_ids)))).scalars().all()
    by_id = {tag.id: tag for tag in rows}
    missing = [tag_id for tag_id in unique_ids if tag_id not in by_id]
    if missing:
        raise UnknownTagError(f"unknown tag id(s): {', '.join(map(str, missing))}")
    return [by_id[tag_id] for tag_id in unique_ids]


# --------------------------------------------------------------------------- #
#  Tag CRUD
# --------------------------------------------------------------------------- #
async def create_tag(session, name, color=None) -> Tag:
    """Creates a tag. Duplicate (case-insensitive) names raise DuplicateTagError."""
    name = normalize_tag_name(name)
    if color is not None:
        validate_color(color)
    if await get_tag_by_name(session, name) is not None:
        raise DuplicateTagError(f"a tag named {name!r} already exists")
    tag = Tag(name=name, color=color if color is not None else random_color())
    session.add(tag)
    try:
        await _flush(session)
    except IntegrityError as exc:  # lost a race against the unique index
        await _rollback(session)
        raise DuplicateTagError(f"a tag named {name!r} already exists") from exc
    return tag


create = create_tag


async def get_or_create_tag(session, name, color=None) -> Tag:
    """The existing tag with this name (any casing), or a new one.

    An existing tag is returned unchanged — a supplied `color` is ignored
    for it. A new tag gets `color` when given, else a random palette color.
    """
    name = normalize_tag_name(name)
    existing = await get_tag_by_name(session, name)
    if existing is not None:
        return existing
    if color is not None:
        validate_color(color)
    tag = Tag(name=name, color=color if color is not None else random_color())
    session.add(tag)
    try:
        await _flush(session)
    except IntegrityError:
        # Another writer created it first; the unique index caught it.
        await _rollback(session)
        existing = await get_tag_by_name(session, name)
        if existing is not None:
            return existing
        raise
    return tag


get_or_create_by_name = get_or_create_tag
find_or_create_tag = get_or_create_tag
ensure_tag = get_or_create_tag


async def list_tags(session) -> list[Tag]:
    """Every tag, sorted by name case-insensitively."""
    return (await _execute(
        session, sa.select(Tag).order_by(sa.func.lower(Tag.name)))).scalars().all()


get_all_tags = list_tags


async def update_tag(session, tag_or_id, name=None, color=None) -> Tag:
    """Renames and/or recolors a tag; `None` leaves a field unchanged.

    Omitting `color` never re-randomizes it. A name taken by a *different*
    tag in any casing raises DuplicateTagError; renaming to the tag's own
    name in another casing succeeds.
    """
    if isinstance(tag_or_id, Tag):
        tag = tag_or_id
    else:
        tag = await get_tag_or_404(session, tag_or_id)
    new_name = new_color = None
    if name is not None:
        new_name = normalize_tag_name(name)
        clash = await get_tag_by_name(session, new_name)
        if clash is not None and clash.id != tag.id:
            raise DuplicateTagError(f"a tag named {new_name!r} already exists")
    if color is not None:
        new_color = validate_color(color)
    if new_name is not None:
        tag.name = new_name
    if new_color is not None:
        tag.color = new_color
    try:
        await _flush(session)
    except IntegrityError as exc:
        await _rollback(session)
        raise DuplicateTagError(f"a tag named {tag.name!r} already exists") from exc
    return tag


patch_tag = update_tag


async def rename_tag(session, tag_id, name) -> Tag:
    return await update_tag(session, tag_id, name=name)


async def delete_tag(session, tag_id) -> bool:
    """Deletes a tag and only its assignments. Returns True when deleted.

    Assignments are removed explicitly (not just left to the FK cascade),
    so this holds even where foreign-key enforcement is switched off.
    """
    tag = await get_tag_or_404(session, tag_id)
    await _execute(session, sa.delete(EntityTag).where(EntityTag.tag_id == tag.id))
    await _delete(session, tag)
    await _flush(session)
    return True


remove_tag = delete_tag


# --------------------------------------------------------------------------- #
#  Assignments
# --------------------------------------------------------------------------- #
async def set_entity_tags(session, entity_type, entity_id, tag_ids) -> list[Tag]:
    """Replaces an entity's tags with exactly `tag_ids` (deduplicated).

    Validates the entity type, the entity and every tag id before writing
    anything — an unknown entity or tag id raises and leaves the current
    assignments (and any other pending change) untouched. Returns the
    assigned tags sorted by name case-insensitively.
    """
    entity_type = normalize_entity_type(entity_type)
    await validate_entity(session, entity_type, entity_id)
    tags = await validate_tag_ids(session, tag_ids)  # all-or-nothing check
    await _execute(session, sa.delete(EntityTag).where(
        EntityTag.entity_type == entity_type, EntityTag.entity_id == entity_id))
    for tag in tags:
        session.add(EntityTag(entity_type=entity_type, entity_id=entity_id,
                              tag_id=tag.id))
    await _flush(session)
    return sort_tags(tags)


set_tags_for_entity = set_entity_tags
replace_entity_tags = set_entity_tags
assign_tags = set_entity_tags


async def get_entity_tags(session, entity_type, entity_id, *,
                          validate_entity_exists: bool = False) -> list[Tag]:
    """An entity's tags, sorted by name case-insensitively ([] when untagged)."""
    entity_type = normalize_entity_type(entity_type)
    if validate_entity_exists:
        await validate_entity(session, entity_type, entity_id)
    rows = (await _execute(session, sa.select(Tag).join(
        EntityTag, EntityTag.tag_id == Tag.id).where(
        EntityTag.entity_type == entity_type,
        EntityTag.entity_id == entity_id))).scalars().all()
    return sort_tags(rows)


list_entity_tags = get_entity_tags


async def get_entity_tag_ids(session, entity_type, entity_id) -> list[str]:
    """An entity's tag ids, in the same name-sorted order as get_entity_tags."""
    return [tag.id for tag in await get_entity_tags(session, entity_type, entity_id)]


list_entity_tag_ids = get_entity_tag_ids


async def tags_by_entity(session, entity_type, entity_ids) -> dict[str, list[dict]]:
    """Embedded tags for many entities of one type, in one query.

    `{entity_id: [{id, name, color}, ...]}` sorted by name case-insensitively;
    ids without assignments map to `[]` (never absent, never `None`).
    """
    entity_type = normalize_entity_type(entity_type)
    entity_ids = list(dict.fromkeys(entity_ids))
    grouped: dict[str, list[Tag]] = {entity_id: [] for entity_id in entity_ids}
    if entity_ids:
        rows = (await _execute(session, sa.select(
            EntityTag.entity_id, Tag).join(
            Tag, Tag.id == EntityTag.tag_id).where(
            EntityTag.entity_type == entity_type,
            EntityTag.entity_id.in_(entity_ids)))).all()
        for entity_id, tag in rows:
            grouped.setdefault(entity_id, []).append(tag)
    return {entity_id: [tag_embedded(tag) for tag in sort_tags(tags)]
            for entity_id, tags in grouped.items()}


async def with_tags(session, row: dict, entity_type: str, entity_id: str) -> dict:
    """Sets `row["tags"]` to the entity's embedded tags (in place, returns row)."""
    row["tags"] = (await tags_by_entity(session, entity_type, [entity_id])).get(entity_id, [])
    return row


async def apply_tag_filter(session, stmt, entity_type: str, tag_ids):
    """Restricts a list statement to entities having ANY of `tag_ids` (OR).

    Validates every id first (unknown -> UnknownTagError, before anything is
    returned), then ANDs an EXISTS subquery on `entity_tags` onto the
    statement. Callers only invoke it when `tag_ids` is not None.
    """
    entity_type = normalize_entity_type(entity_type)
    await validate_tag_ids(session, tag_ids)
    model = ENTITY_TYPE_MODELS[entity_type]
    exists = sa.exists().where(
        EntityTag.entity_type == entity_type,
        EntityTag.entity_id == model.id,
        EntityTag.tag_id.in_(list(dict.fromkeys(tag_ids))))
    return stmt.where(exists)


async def clear_entity_tags(session, entity_type, entity_id) -> list:
    """Removes all of an entity's tags (the entity must exist). Returns []."""
    entity_type = normalize_entity_type(entity_type)
    await validate_entity(session, entity_type, entity_id)
    await _execute(session, sa.delete(EntityTag).where(
        EntityTag.entity_type == entity_type, EntityTag.entity_id == entity_id))
    await _flush(session)
    return []


async def purge_entity_tags(session, entity_type, entity_id) -> None:
    """Drops an entity's assignments without requiring the entity to exist.

    For entity deletion: the row is going away, so requiring it to still be
    present would be backwards. This only ever touches `entity_tags`.
    """
    entity_type = normalize_entity_type(entity_type)
    await _execute(session, sa.delete(EntityTag).where(
        EntityTag.entity_type == entity_type, EntityTag.entity_id == entity_id))
    await _flush(session)


remove_entity_tags = clear_entity_tags
delete_entity_tags = purge_entity_tags
delete_tags_for_entity = purge_entity_tags


async def entity_ids_for_tags(session, entity_type, tag_ids) -> list[str]:
    """Distinct ids of entities of `entity_type` having ANY of `tag_ids` (OR).

    Unknown tag ids raise UnknownTagError; an empty list matches nothing.
    """
    entity_type = normalize_entity_type(entity_type)
    await validate_tag_ids(session, tag_ids)
    if not tag_ids:
        return []
    rows = (await _execute(session, sa.select(EntityTag.entity_id).where(
        EntityTag.entity_type == entity_type,
        EntityTag.tag_id.in_(list(dict.fromkeys(tag_ids)))).distinct())).scalars().all()
    return list(rows)


entities_with_any_tag = entity_ids_for_tags


# --------------------------------------------------------------------------- #
#  Usage and serialization
# --------------------------------------------------------------------------- #
async def _usage_rows(session, tag_id=None):
    """(tag_id, entity_type, count) rows, grouped by type; `tag_id` optional."""
    stmt = sa.select(
        EntityTag.tag_id, EntityTag.entity_type,
        sa.func.count(sa.distinct(EntityTag.entity_id))).group_by(
        EntityTag.tag_id, EntityTag.entity_type)
    if tag_id is not None:
        stmt = stmt.where(EntityTag.tag_id == tag_id)
    return (await _execute(session, stmt)).all()


def _usage_from_rows(rows) -> dict[str, int]:
    usage = empty_usage()
    for _tag_id, entity_type, count in rows:
        if entity_type in usage:
            usage[entity_type] = int(count or 0)
    return usage


async def usage_by_type(session, tag_id) -> dict[str, int]:
    """Live counts for one tag: all five entity types, zero-filled."""
    return _usage_from_rows(await _usage_rows(session, tag_id))


tag_usage = usage_by_type
get_tag_usage = usage_by_type
usage_for_tag = usage_by_type


async def usage_counts(session, tag_id=None):
    """With a `tag_id`: that tag's five-key usage dict.

    Without one: `{tag_id: five-key usage}` for every tag that has at
    least one assignment (untagged tags are absent — use `usage_by_type`
    for the zero-filled form).
    """
    if tag_id is not None:
        return await usage_by_type(session, tag_id)
    grouped: dict[str, dict[str, int]] = {}
    for row_tag_id, entity_type, count in await _usage_rows(session):
        usage = grouped.setdefault(row_tag_id, empty_usage())
        if entity_type in usage:
            usage[entity_type] = int(count or 0)
    return grouped


all_usage_counts = usage_counts
usage_for_all_tags = usage_counts


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


async def serialize_tag(session, tag=None, *, usage=None) -> dict:
    """The `TagOut` shape: id, name, color, timestamps and live usage.

    Called as `serialize_tag(session, tag)` it computes usage live; called
    as `serialize_tag(tag)` (or with `usage=` given) it needs no session
    and reports the supplied/zero-filled usage.
    """
    if isinstance(session, Tag) and tag is None:
        tag, session = session, None
    if usage is None:
        usage = await usage_by_type(session, tag.id) if session is not None else empty_usage()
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
        "created_at": _iso(tag.created_at),
        "updated_at": _iso(tag.updated_at),
        "usage_by_type": usage,
    }


tag_out = serialize_tag
tag_to_dict = serialize_tag


async def serialize_tags(session, tags) -> list[dict]:
    """`TagOut` dicts for many tags, with one grouped usage query."""
    grouped = await usage_counts(session)
    out = []
    for tag in tags:
        out.append({
            "id": tag.id,
            "name": tag.name,
            "color": tag.color,
            "created_at": _iso(tag.created_at),
            "updated_at": _iso(tag.updated_at),
            "usage_by_type": grouped.get(tag.id, empty_usage()),
        })
    return out


list_tag_outs = serialize_tags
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
