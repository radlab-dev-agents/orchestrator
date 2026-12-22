"""Shared helpers of the REST API: row serialization, audit log, slugs."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...models import AuditLog


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
def _rows(obj: Any, fields: list[str] | None = None) -> dict:
    keys = fields or [c.name for c in obj.__table__.columns]
    out = {}
    for key in keys:
        value = getattr(obj, key, None)
        if hasattr(value, "isoformat"):
            value = value.isoformat()
        out[key] = value
    return out


def _log(db: AsyncSession, action: str, entity: str, entity_id: str,
         meta: dict | None = None) -> None:
    db.add(AuditLog(action=action, entity=entity, entity_id=entity_id, meta=meta or {}))


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:50] or "agent"


_COPY_SUFFIX = re.compile(r" \(copy \d{2,}\)$")


def copy_name(name: str, taken: set[str], limit: int) -> str:
    """The name of a duplicate: "Name (copy 00)", then 01, 02, … — the first free one.

    A copy of a copy counts on instead of stacking suffixes; `limit` is the
    column's length, the base name gives way to the suffix.
    """
    base = _COPY_SUFFIX.sub("", name)
    number = 0
    while True:
        suffix = f" (copy {number:02d})"
        candidate = base[:limit - len(suffix)].rstrip() + suffix
        if candidate not in taken:
            return candidate
        number += 1
