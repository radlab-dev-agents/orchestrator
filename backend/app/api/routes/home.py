"""What Home and the Dashboard need and no other page has: what starts next, and the
tiles somebody arranged for themselves.

The dashboard is one layout for the whole application, kept in `app_settings`, so it looks
the same in every browser. What a tile shows is the browser's business: here a tile is a
type, a width and its own options.
"""
from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from fastapi import APIRouter

from ...db import session_scope
from ...models import AppSetting, Flow, FlowChain, Trigger
from ...services import triggers as svc
from .common import _log
from .schemas import DashboardIn

router = APIRouter()

KEY = "dashboard"

# Finding the next time walks minute by minute, for a rare schedule through a year of them.
# The pages that ask refresh every few seconds, and the answer holds until that time comes.
_next: dict[tuple[str, str], datetime | None] = {}


def _next_time(schedule: str, timezone: str, now: datetime) -> datetime | None:
    key = (schedule, timezone)
    known = _next.get(key)
    if known is None or known <= now:
        try:
            parsed = svc.parse_cron(schedule)
        except (svc.CronError, ValueError):
            return None
        if len(_next) > 500:
            _next.clear()
        known = _next[key] = svc.next_matches(parsed, now, local=svc.localizer(timezone))
    return known


@router.get("/upcoming")
async def upcoming(project_id: str | None = None, limit: int = 6):
    """What will start by itself: set times first, the nearest on top, then what waits for
    another flow or a webhook. A plan is one line, whatever it consists of; switched-off
    triggers and plans are left out."""
    now = datetime.now(UTC)
    async with session_scope() as db:
        flows = {row.id: row for row in (await db.execute(
            sa.select(Flow.id, Flow.name, Flow.project_id))).all()}
        triggers = (await db.execute(
            sa.select(Trigger).where(Trigger.enabled.is_(True)))).scalars().all()
        held = await svc.held_triggers(db) if triggers else {}
        chains = (await db.execute(
            sa.select(FlowChain).where(FlowChain.enabled.is_(True)))).scalars().all()
    heads: dict[str, FlowChain] = {}        # the trigger a plan starts with
    inside: set[str] = set()                # its other arrows: they follow, they do not start
    for chain in chains:
        ids = [step.get("trigger_id") for step in chain.steps or [] if isinstance(step, dict)]
        if ids and ids[0]:
            heads.setdefault(ids[0], chain)
        inside.update(i for i in ids[1:] if i)

    out = []
    for trigger in triggers:
        flow = flows.get(trigger.flow_id)
        if flow is None or trigger.id in held or (trigger.id in inside and trigger.id not in heads):
            continue
        if project_id and flow.project_id not in (project_id, None):
            continue
        plan = heads.get(trigger.id)
        source = flows.get(trigger.source_flow_id or "")
        moment = None
        if trigger.kind == "cron":
            moment = _next_time(trigger.schedule, trigger.timezone, now)
            if moment is None:
                continue
        elif trigger.kind == "flow_run" and source is None:
            continue                        # waits for nothing: started by hand only
        out.append({
            "id": trigger.id, "kind": trigger.kind, "name": trigger.name,
            "flow_id": flow.id, "flow_name": flow.name,
            "plan": {"id": plan.id, "name": plan.name, "flows": len(plan.steps or [])}
            if plan else None,
            "next": moment.isoformat() if moment else None,
            "schedule": trigger.schedule, "timezone": trigger.timezone,
            "source_flow_name": source.name if source else "",
            "source_outcome": trigger.source_outcome or "any",
        })
    order = {"cron": 0, "flow_run": 1, "webhook": 2}
    out.sort(key=lambda row: (order.get(row["kind"], 3), row["next"] or "", row["flow_name"].lower()))
    return out[:max(1, min(limit, 50))]


def _dashboard_out(row: AppSetting | None) -> dict:
    value = (row.value or {}) if row else {}
    tiles = value.get("tiles")
    return {"tiles": tiles if isinstance(tiles, list) else None,      # None = the default ones
            "start_page": bool(value.get("start_page"))}


@router.get("/dashboard")
async def get_dashboard():
    async with session_scope() as db:
        return _dashboard_out(await db.get(AppSetting, KEY))


@router.patch("/dashboard")
async def save_dashboard(body: DashboardIn):
    """The tiles (null = back to the default ones) and whether the app opens on them.
    A field left out keeps its value."""
    values = body.model_dump(exclude_unset=True)
    async with session_scope() as db:
        row = await db.get(AppSetting, KEY)
        if row is None:
            row = AppSetting(key=KEY, value={})
            db.add(row)
        row.value = {**(row.value or {}), **values}
        if "start_page" in values:
            _log(db, "dashboard.start_page", "settings", KEY, {"on": bool(body.start_page)})
        await db.flush()
        return _dashboard_out(row)
