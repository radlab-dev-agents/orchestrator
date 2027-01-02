"""What one thing tells about itself: read and set the rule of a flow, a run, a chat, …"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...services import notifications, notify_rules
from .common import _log
from .schemas import NotifyRuleIn

router = APIRouter()


def channels_out() -> list[dict]:
    """The channels to pick from — names only, an address is for Settings."""
    return [{"id": c["id"], "name": c["name"], "enabled": c["enabled"]}
            for c in notifications.channels()]


async def _find(db, kind: str, entity_id: str):
    model = notify_rules.KINDS.get(kind)
    row = await db.get(model, entity_id) if model else None
    if row is None:
        raise HTTPException(404, "there is nothing here to set notifications for")
    return row


async def _out(db, kind: str, row) -> dict:
    """`rule`: what it says itself; `inherited`: what holds where it says nothing."""
    return {"rule": notify_rules.clean(await notify_rules.rule_of(db, kind, row.id)),
            "inherited": await notify_rules.above(db, kind, row), "channels": channels_out()}


@router.get("/notify-channels")
async def notify_channels():
    return channels_out()


@router.get("/notify-rules/{kind}/{entity_id}")
async def get_notify_rule(kind: str, entity_id: str):
    async with session_scope() as db:
        return await _out(db, kind, await _find(db, kind, entity_id))


@router.put("/notify-rules/{kind}/{entity_id}")
async def set_notify_rule(kind: str, entity_id: str, body: NotifyRuleIn):
    """Replaces the rule; an empty one means: as the level above."""
    async with session_scope() as db:
        row = await _find(db, kind, entity_id)
        rule = await notify_rules.set_rule(db, kind, entity_id, body.said())
        _log(db, "notifications.rule", kind, entity_id, rule)
        return await _out(db, kind, row)
