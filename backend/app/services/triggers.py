"""Triggers: cron scheduling and firing flow runs from the outside.

Cron parsing is deliberately minimal and dependency-free: the standard five
fields (minute hour day-of-month month day-of-week) with `*`, ranges `a-b`,
steps `*/n` and comma lists — everything a scheduled pipeline needs, nothing
more. Day-of-month and day-of-week follow the classic cron rule: when BOTH are
restricted, a date matching EITHER field fires (otherwise both must match).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from ..db import session_scope
from ..models import Flow, FlowRun, Trigger, utcnow
from ..realtime import bus

log = logging.getLogger("orchestrator.triggers")

_RANGES = {          # field -> (min, max)
    "minute": (0, 59),
    "hour": (0, 23),
    "day": (1, 31),
    "month": (1, 12),
    "weekday": (0, 7),   # classic cron: 0 and 7 = Sunday (normalized below)
}
_FIELD_ORDER = ("minute", "hour", "day", "month", "weekday")


class CronError(ValueError):
    """The expression cannot be parsed."""


def _parse_field(expr: str, name: str) -> set[int]:
    lo, hi = _RANGES[name]
    values: set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise CronError(f"{name}: empty list item")
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            try:
                step = int(step_s)
            except ValueError as exc:
                raise CronError(f"{name}: bad step '{step_s}'") from exc
            if step < 1:
                raise CronError(f"{name}: step must be >= 1")
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            try:
                start, end = int(a), int(b)
            except ValueError as exc:
                raise CronError(f"{name}: bad range '{part}'") from exc
        else:
            try:
                start = end = int(part)
            except ValueError as exc:
                raise CronError(f"{name}: bad value '{part}'") from exc
        if start < lo or end > hi or start > end:
            raise CronError(f"{name}: '{part}' outside {lo}-{hi}")
        values.update(range(start, end + 1, step))
    if not values:
        raise CronError(f"{name}: matches nothing")
    return values


@dataclass(frozen=True)
class CronSchedule:
    minute: frozenset[int]
    hour: frozenset[int]
    day: frozenset[int]
    month: frozenset[int]
    weekday: frozenset[int]
    day_star: bool      # day-of-month field was '*'
    weekday_star: bool  # day-of-week field was '*'
    source: str

    def matches(self, when: datetime) -> bool:
        if when.minute not in self.minute or when.hour not in self.hour:
            return False
        if when.month not in self.month:
            return False
        day_ok = when.day in self.day
        # cron weekday: 0=Sunday … 6=Saturday; Python: Monday=0 … Sunday=6
        wd_ok = ((when.weekday() + 1) % 7) in self.weekday
        if self.day_star and self.weekday_star:
            calendar_ok = True
        elif self.day_star:
            calendar_ok = wd_ok
        elif self.weekday_star:
            calendar_ok = day_ok
        else:                       # both restricted -> classic OR semantics
            calendar_ok = day_ok or wd_ok
        return calendar_ok


def parse_cron(expr: str) -> CronSchedule:
    """Parses a five-field cron expression; raises CronError with a reason."""
    fields = (expr or "").split()
    if len(fields) != 5:
        raise CronError(
            f"expected 5 fields (minute hour day month weekday), got {len(fields)}")
    parsed: dict[str, frozenset[int]] = {}
    for name, raw in zip(_FIELD_ORDER, fields, strict=True):
        parsed[name] = frozenset(_parse_field(raw, name))
    # classic cron allows 7 for Sunday — normalize to 0 (our internal convention)
    if 7 in parsed["weekday"]:
        parsed["weekday"] = frozenset(
            (0 if d == 7 else d) for d in parsed["weekday"])
    return CronSchedule(
        minute=parsed["minute"], hour=parsed["hour"], day=parsed["day"],
        month=parsed["month"], weekday=parsed["weekday"],
        day_star=fields[2].strip() == "*", weekday_star=fields[4].strip() == "*",
        source=expr.strip())


def next_matches(schedule: CronSchedule, after: datetime, limit_days: int = 366) -> datetime | None:
    """First time strictly after `after` that matches (minute resolution)."""
    probe = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(limit_days * 24 * 60):
        if schedule.matches(probe):
            return probe
        probe += timedelta(minutes=1)
    return None


# --------------------------------------------------------------------------- #
#  Secrets (webhooks) — same pattern as the remote machines
# --------------------------------------------------------------------------- #
def new_secret() -> tuple[str, str, str]:
    """Returns (secret, sha256 hash, hint). Only the caller ever sees the secret."""
    secret = "orchwh_" + secrets.token_urlsafe(24)
    return secret, hashlib.sha256(secret.encode("utf-8")).hexdigest(), secret[:13]


def verify_secret(secret: str, stored_hash: str) -> bool:
    if not stored_hash or not secret:
        return False
    candidate = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    return hmac.compare_digest(candidate, stored_hash)


# --------------------------------------------------------------------------- #
#  Firing
# --------------------------------------------------------------------------- #
async def fire(trigger_id: str, inputs: dict | None = None,
               source: str = "api", context: dict | None = None) -> dict:
    """Starts a flow run for the trigger; merges the trigger's own inputs first.

    `context` is merged into the run's context — a `flow_run` trigger puts the upstream
    run there, so the run detail can say what it came from.

    Raises ValueError when the trigger or its flow is gone/disabled — the
    caller turns that into an HTTP status.
    """
    from ..flows.engine import supervisor  # local import: avoids a cycle

    async with session_scope() as db:
        trigger = await db.get(Trigger, trigger_id)
        if trigger is None:
            raise ValueError("trigger does not exist")
        if not trigger.enabled:
            raise ValueError("trigger is disabled")
        flow = await db.get(Flow, trigger.flow_id)
        if flow is None:
            raise ValueError("the flow of this trigger no longer exists")
        merged = {**(trigger.inputs or {}), **(inputs or {})}
        run = FlowRun(flow_id=flow.id, project_id=flow.project_id, status="pending",
                      inputs=merged, context={**(context or {}),
                                              "isolate": bool(trigger.isolate),
                                              "trigger": {"id": trigger.id,
                                                          "kind": trigger.kind,
                                                          "source": source}},
                      started_at=utcnow())
        db.add(run)
        await db.flush()             # the id is client-side generated — it exists now
        trigger.last_fired_at = utcnow()
        trigger.last_flow_run_id = run.id
        await db.flush()
        run_id, flow_name = run.id, flow.name
    supervisor.launch(run_id)
    await bus.publish("global", {"kind": "trigger.fired", "trigger_id": trigger_id,
                                 "flow_run_id": run_id, "source": source})
    log.info("trigger %s fired (%s) -> flow_run %s", trigger_id[:8], source, run_id[:8])
    return {"flow_run_id": run_id, "flow": flow_name}


# --------------------------------------------------------------------------- #
#  Chaining flows: "start this one when a run of that one finishes"
# --------------------------------------------------------------------------- #
OUTCOMES = ("any", "succeeded", "failed")


def outcome_matches(wanted: str, status: str) -> bool:
    """`any` takes every finished run; `failed` also takes `cancelled` (it did not work)."""
    wanted = (wanted or "any").strip()
    if wanted in ("", "any"):
        return True
    if wanted == "succeeded":
        return status == "succeeded"
    return status in ("failed", "cancelled")


async def fire_flow_run_triggers(flow_id: str, status: str,
                                 flow_run_id: str | None = None) -> list[str]:
    """Fires the `flow_run` triggers watching `flow_id`, after one of its runs finished.

    Called by the flow engine when a run reaches its final state. Every enabled trigger
    of another flow that watches this one and whose outcome matches starts its own run.

    Nothing to fire — the common case when nobody chains flows, and the whole point of
    «it just waits»: a flow with no run in progress has no finished run, so a dependent
    trigger stays idle instead of guessing.
    """
    if status not in ("succeeded", "failed", "cancelled"):
        return []
    async with session_scope() as db:
        rows = (await db.execute(sa.select(Trigger).where(
            Trigger.enabled.is_(True), Trigger.kind == "flow_run",
            Trigger.source_flow_id == flow_id))).scalars().all()
        due = [(t.id, t.source_outcome) for t in rows if outcome_matches(t.source_outcome,
                                                                        status)]
        watched = await db.get(Flow, flow_id) if due else None
        watched_name = watched.name if watched else ""
    fired: list[str] = []
    for trigger_id, _ in due:
        try:
            await fire(trigger_id, source="flow_run",
                       context={"upstream": {"flow_id": flow_id,
                                             "flow_name": watched_name,
                                             "flow_run_id": flow_run_id,
                                             "status": status}})
            fired.append(trigger_id)
        except ValueError as exc:      # trigger deleted in the meantime, flow gone
            log.warning("flow_run trigger %s not fired: %s", trigger_id[:8], exc)
    if fired:
        log.info("flow %s finished %s -> %s trigger(s) started a run",
                 flow_id[:8], status, len(fired))
    return fired


# --------------------------------------------------------------------------- #
#  Cron scheduler — one tick per minute, deduplicated by last_fired_at
# --------------------------------------------------------------------------- #
async def cron_tick(now: datetime | None = None) -> list[str]:
    """Fires every enabled cron trigger whose schedule matches `now` (local time).

    Dedup: a trigger never fires twice within the same minute (the loop runs
    more often than once a minute on purpose — it must not drift).
    """
    now = now or datetime.now().astimezone()
    fired: list[str] = []
    async with session_scope() as db:
        rows = (await db.execute(
            sa.select(Trigger).where(Trigger.enabled.is_(True),
                                     Trigger.kind == "cron"))).scalars().all()
        due = []
        for trigger in rows:
            try:
                schedule = parse_cron(trigger.schedule)
            except CronError as exc:
                log.warning("trigger %s has a bad cron expression (%s) — disabling",
                            trigger.id[:8], exc)
                trigger.enabled = False
                continue
            if not schedule.matches(now):
                continue
            if trigger.last_fired_at is not None:
                last = trigger.last_fired_at
                if last.tzinfo is None:
                    last = last.replace(tzinfo=UTC)
                if last.astimezone(now.tzinfo).replace(second=0, microsecond=0) == \
                        now.replace(second=0, microsecond=0):
                    continue        # already fired this minute
            due.append(trigger.id)
    for trigger_id in due:
        try:
            await fire(trigger_id, source="cron")
            fired.append(trigger_id)
        except ValueError as exc:
            log.warning("cron trigger %s not fired: %s", trigger_id[:8], exc)
    return fired


async def scheduler_loop(interval_s: float = 30.0) -> None:
    """Background loop started by the application lifespan."""
    await asyncio.sleep(15)         # never delay application startup
    while True:
        try:
            await cron_tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a scheduler must never die
            log.warning("cron tick failed: %s", exc)
        # A bare sleep, NOT contextlib.suppress(CancelledError): the lifespan cancels
        # this task on shutdown, and a suppressed cancel inside the sleep would be
        # swallowed without asyncio re-delivering it — the task would never finish
        # and uvicorn would hang forever at "Waiting for application shutdown".
        await asyncio.sleep(interval_s)
