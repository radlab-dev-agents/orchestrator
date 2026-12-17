"""Shared helpers of the REST API: row serialization, audit log, slugs."""
from __future__ import annotations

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
    import re
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:50] or "agent"
