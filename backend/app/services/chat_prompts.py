"""The starter library of Draft-flow prompts (chat_prompts_seed.json).

Loaded into the `chat_prompts` table on startup ONLY while the table is
empty: from then on the library belongs to the user (the Prompts tab edits,
adds and deletes freely) and a restart never overwrites or resurrects
anything. A missing/unreadable seed file logs and skips — prompts are a
convenience, never a reason the app does not come up.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import sqlalchemy as sa

from ..models import ChatPrompt

log = logging.getLogger(__name__)

SEED_PATH = Path(__file__).resolve().parent.parent / "chat_prompts_seed.json"


async def seed_chat_prompts(db) -> int:
    """Insert the seed prompts when the library is still empty. Returns how
    many were inserted (0 when the library already has prompts)."""
    existing = (await db.execute(
        sa.select(sa.func.count()).select_from(ChatPrompt))).scalar() or 0
    if existing:
        return 0
    try:
        items = json.loads(SEED_PATH.read_text(encoding="utf-8")).get("prompts") or []
    except Exception as exc:  # noqa: BLE001 — a broken seed must not block startup
        log.warning("chat prompt seed unreadable (%s) — skipping", exc)
        return 0
    for position, item in enumerate(items, start=1):
        name = str(item.get("name") or "").strip()
        body = str(item.get("body") or "")
        if not name or not body.strip():
            continue
        db.add(ChatPrompt(
            name=name[:120],
            description=str(item.get("description") or ""),
            body=body,
            position=position,
            project_id=None,
        ))
    await db.flush()
    inserted = len(items)
    if inserted:
        log.info("seeded %d chat prompt(s) from %s", inserted, SEED_PATH.name)
    return inserted
