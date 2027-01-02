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
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

import sqlalchemy as sa

from ..db import session_scope
from ..models import AppSetting, Flow, FlowChain, FlowRun, Trigger, TriggerFiring, utcnow
from ..realtime import bus
from . import run_check, run_settings, versions

log = logging.getLogger("syqenza.triggers")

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


def normalize_zone(name: str | None) -> str:
    """Validated IANA zone name; `""` means the computer's own local time."""
    name = (name or "").strip()
    if name and name not in available_timezones():
        raise ValueError(f"unknown timezone: {name}")
    return name


def localizer(name: str | None = None) -> Callable[[datetime], datetime]:
    """`f(moment) -> the wall clock cron expressions are read in`.

    `moment` is always aware; iterating in UTC and converting for the match keeps
    DST changes honest (wall-clock arithmetic on a zoned datetime does not).
    """
    if not name:
        return datetime.astimezone          # host local zone, the historical default
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return datetime.astimezone          # a stale/imported name never breaks a tick
    return lambda moment: moment.astimezone(zone)


def next_matches(schedule: CronSchedule, after: datetime, limit_days: int = 366,
                 local: Callable[[datetime], datetime] | None = None) -> datetime | None:
    """First time strictly after `after` that matches (minute resolution).

    With `local`, `after` is a UTC moment and each probe is converted to the
    zone whose clock the cron expression reads.
    """
    probe = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(limit_days * 24 * 60):
        if schedule.matches(local(probe) if local else probe):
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
#  Switched-off plans
# --------------------------------------------------------------------------- #
async def held_triggers(db) -> dict[str, list[str]]:
    """The triggers that wait because their plan is switched off, with those plans' names.

    A plan is drawn with ordinary triggers, so its switch has to reach them. Their own
    switch is left alone (switching the plan on restores everything); they just start
    nothing by themselves — no cron, no webhook, no follow-up of a finished run. Firing
    by hand still works. A trigger that a switched-on plan uses too keeps firing.
    """
    rows = (await db.execute(sa.select(FlowChain.name, FlowChain.enabled, FlowChain.steps)
                             .order_by(FlowChain.created_at))).all()
    off: dict[str, list[str]] = {}
    on: set[str] = set()
    for name, enabled, steps in rows:
        for step in steps or []:
            trigger_id = step.get("trigger_id") if isinstance(step, dict) else None
            if not trigger_id:
                continue
            if enabled:
                on.add(trigger_id)
            else:
                off.setdefault(trigger_id, []).append(name)
    return {trigger_id: names for trigger_id, names in off.items() if trigger_id not in on}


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
        block = await run_settings.block_of(db, trigger)
        merged = {**block["inputs"], **(inputs or {})}
        # A global flow chained after another one works where that run worked.
        project_id = flow.project_id
        upstream_id = ((context or {}).get("upstream") or {}).get("flow_run_id")
        if not project_id and upstream_id:
            upstream = await db.get(FlowRun, upstream_id)
            project_id = upstream.project_id if upstream else None
        run = FlowRun(flow_id=flow.id, project_id=project_id, status="pending",
                      inputs=merged, context={**(context or {}),
                                              # as in the Run window of the flow,
                                              # unless this trigger says otherwise
                                              **run_settings.copy_context(run_settings.copy_for(
                                                  flow, block["safe_copy"])),
                                              **({"vars": block["vars"]} if block["vars"] else {}),
                                              **({"block_files": block["files"]}
                                                 if block["files"] else {}),
                                              "trigger": {"id": trigger.id,
                                                          "kind": trigger.kind,
                                                          "source": source}},
                      started_at=utcnow())
        # Nobody is here to type missing [[KEY]] values: the run is failed from the
        # start, so it shows up with the reason.
        if problem := await run_check.refusal(db, flow, merged, block["vars"]):
            run.status, run.finished_at = "failed", utcnow()
            run.error = f"Run not started. {problem}"
            run.context = {**run.context, "result": {"nodes": {}, "status": "failed"}}
        db.add(run)
        await db.flush()             # the id is client-side generated — it exists now
        await versions.stamp_run(db, run, flow)
        trigger.last_fired_at = utcnow()
        trigger.last_flow_run_id = run.id
        await _record(db, trigger.id, "refused" if problem else "started", source=source,
                      flow_run_id=run.id, note=problem or "")
        await db.flush()
        run_id, flow_name = run.id, flow.name
    if not problem:
        supervisor.launch(run_id)
    await bus.publish("global", {"kind": "trigger.fired", "trigger_id": trigger_id,
                                 "flow_run_id": run_id, "source": source})
    log.info("trigger %s fired (%s) -> flow_run %s", trigger_id[:8], source, run_id[:8])
    if problem:
        log.warning("flow_run %s not started: %s", run_id[:8], problem)
        await supervisor.refuse(run_id)
        return {"flow_run_id": run_id, "flow": flow_name, "status": "failed",
                "error": f"Run not started. {problem}"}
    return {"flow_run_id": run_id, "flow": flow_name}


# --------------------------------------------------------------------------- #
#  Chaining flows: "start this one when a run of that one finishes"
# --------------------------------------------------------------------------- #
OUTCOMES = ("any", "succeeded", "failed")


async def would_cycle(db, flow_id: str, source_flow_id: str | None, *,
                      ignore_trigger_id: str | None = None) -> list[str] | None:
    """Would “`flow_id` starts when `source_flow_id` finishes” close a loop?

    Returns the path that would close (the flows, in order, starting at `flow_id` and
    ending at `source_flow_id`) or `None` when there is nothing to worry about. The walk
    follows the enabled `flow_run` triggers: an arrow `A -> B` means "when a run of A
    finishes, a run of B starts", so from `flow_id` we look for a way to already get to
    `source_flow_id`.

    Why it matters: two flows pointing at each other used to be accepted and then ran
    forever, one run starting the other, with nothing in the UI to stop the pile. A loop
    is now refused where it is drawn — in the Triggers modal and on the Planned canvas
    alike (both go through here), with the path in the message so it is obvious which
    arrow to remove.

    `ignore_trigger_id` is the trigger being edited: it is about to be rewritten, so its
    current arrow must not count as a way around.
    """
    if not source_flow_id or flow_id == source_flow_id:
        return None
    rows = (await db.execute(sa.select(Trigger.id, Trigger.flow_id, Trigger.source_flow_id)
                             .where(Trigger.kind == "flow_run",
                                    Trigger.enabled.is_(True)))).all()
    nexts: dict[str, set[str]] = {}
    for trigger_id, target, source in rows:
        if ignore_trigger_id and trigger_id == ignore_trigger_id:
            continue
        if source:
            nexts.setdefault(source, set()).add(target)     # source finished -> target starts
    # breadth-first from `flow_id`: the first path that reaches `source_flow_id` is a loop
    paths: dict[str, list[str]] = {flow_id: [flow_id]}
    queue = [flow_id]
    while queue:
        node = queue.pop(0)
        for nxt in sorted(nexts.get(node, ())):
            if nxt in paths:
                continue
            paths[nxt] = [*paths[node], nxt]
            if nxt == source_flow_id:
                return paths[nxt]
            queue.append(nxt)
    return None


def outcome_matches(wanted: str, status: str) -> bool:
    """`any` takes every finished run; `failed` also takes `cancelled` (it did not work)."""
    wanted = (wanted or "any").strip()
    if wanted in ("", "any"):
        return True
    if wanted == "succeeded":
        return status == "succeeded"
    return status in ("failed", "cancelled")


async def plan_owned_triggers(db, flow_run_id: str | None) -> set[str]:
    """The triggers a **plan run** is driving itself — never fired by a finished run.

    A flow run started by a plan (see `flows/plans.py`) carries `context.plan_run_id`.
    Its chain already knows which flow comes next and starts it when the time is right,
    so the ambient `flow_run` triggers *of that same chain* must stay out of the way —
    otherwise every step of a plan would be started twice, once by the executor and once
    by the arrow's own trigger.

    Triggers outside that chain are untouched: a plan's flows still feed whatever else
    was scheduled to follow them.
    """
    if not flow_run_id:
        return set()
    from ..models import PlanRun  # local: models is a big import here

    run = await db.get(FlowRun, flow_run_id)
    plan_run_id = ((run.context or {}).get("plan_run_id") if run is not None else None)
    if not plan_run_id:
        return set()
    plan = await db.get(PlanRun, plan_run_id)
    if plan is None:
        return set()
    driven = (plan.context or {}).get("driven_triggers")
    if driven is not None:                 # the snapshot taken when the plan started
        return {trigger_id for trigger_id in driven if trigger_id}
    if not plan.chain_id:                  # an older row: read the drawing instead
        return set()
    chain = await db.get(FlowChain, plan.chain_id)
    if chain is None:
        return set()
    return {step.get("trigger_id") for step in (chain.steps or [])
            if isinstance(step, dict) and step.get("trigger_id")}


async def _started_before(db, trigger_id: str, upstream_run_id: str | None,
                          status: str) -> FlowRun | None:
    """The run this trigger already started for this very run of the watched flow, or None.

    A run can end more than once: a step is run again or left out, and it goes on. What waits
    for it starts once. Only a start after a failure that was cancelled does not count when
    the run ends well after all: nobody got what they waited for.
    """
    if not upstream_run_id:
        return None
    rows = (await db.execute(sa.select(FlowRun).where(
        FlowRun.context["trigger"]["id"].as_string() == trigger_id,
        FlowRun.context["upstream"]["flow_run_id"].as_string() == upstream_run_id)
        .order_by(FlowRun.created_at.desc()))).scalars().all()
    for run in rows:
        after_failure = ((run.context or {}).get("upstream") or {}).get("status") != "succeeded"
        if not (status == "succeeded" and after_failure and run.status == "cancelled"):
            return run
    return None


async def fire_flow_run_triggers(flow_id: str, status: str,
                                 flow_run_id: str | None = None) -> list[str]:
    """Fires the `flow_run` triggers watching `flow_id`, after one of its runs finished.

    Called by the flow engine when a run reaches its final state. Every enabled trigger
    of another flow that watches this one and whose outcome matches starts its own run,
    unless its plan is switched off (see `held_triggers`) or it already started one for
    this run (see `_started_before`) — then its history says so.

    Nothing to fire — the common case when nobody chains flows, and the whole point of
    «it just waits»: a flow with no run in progress has no finished run, so a dependent
    trigger stays idle instead of guessing.

    One exception, and it is why this is worth a paragraph: when the finished run belongs
    to a **plan run**, the triggers of that plan's own chain are skipped — the plan
    executor starts those flows itself (see `plan_owned_triggers`).
    """
    if status not in ("succeeded", "failed", "cancelled"):
        return []
    async with session_scope() as db:
        rows = (await db.execute(sa.select(Trigger).where(
            Trigger.enabled.is_(True), Trigger.kind == "flow_run",
            Trigger.source_flow_id == flow_id))).scalars().all()
        driven = await plan_owned_triggers(db, flow_run_id)
        held = await held_triggers(db) if rows else {}
        due = [(t.id, t.source_outcome) for t in rows
               if t.id not in driven and t.id not in held
               and outcome_matches(t.source_outcome, status)]
        for trigger_id, outcome in list(due):
            if before := await _started_before(db, trigger_id, flow_run_id, status):
                due.remove((trigger_id, outcome))
                await _record(db, trigger_id, "skipped", source="flow_run", flow_run_id=before.id,
                              note=f"the same run ended again ({status}), it had already started this one")
                log.info("trigger %s not fired again: flow_run %s ended once more",
                         trigger_id[:8], flow_run_id)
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
#  The history of a trigger, with the times it missed
# --------------------------------------------------------------------------- #
KEEP_FIRINGS = 200              # per trigger
LOOK_BACK = timedelta(days=31)  # how far back missed times are counted
TICK_KEY = "scheduler"          # AppSetting: until when the schedule was watched
_MINUTE = timedelta(minutes=1)


async def _record(db, trigger_id: str, status: str, **values) -> None:
    db.add(TriggerFiring(trigger_id=trigger_id, status=status, **values))
    await db.flush()
    old = sa.select(TriggerFiring.id).where(TriggerFiring.trigger_id == trigger_id) \
        .order_by(TriggerFiring.at.desc()).offset(KEEP_FIRINGS).limit(1000)
    ids = (await db.execute(old)).scalars().all()
    if ids:
        await db.execute(sa.delete(TriggerFiring).where(TriggerFiring.id.in_(ids)))


async def firings(db, trigger_id: str, limit: int = 50) -> list[dict]:
    """The latest firings of a trigger, each with how its run went."""
    rows = (await db.execute(
        sa.select(TriggerFiring, FlowRun.status)
        .outerjoin(FlowRun, FlowRun.id == TriggerFiring.flow_run_id)
        .where(TriggerFiring.trigger_id == trigger_id)
        .order_by(TriggerFiring.at.desc()).limit(limit))).all()
    return [{"id": row.id, "at": row.at.isoformat(), "status": row.status,
             "source": row.source, "count": row.count, "note": row.note,
             "since": row.since.isoformat() if row.since else None,
             # the run may have been deleted since
             "flow_run_id": row.flow_run_id if run_status else None, "run_status": run_status}
            for row, run_status in rows]


async def missed_since_last(db, trigger_ids: list[str]) -> dict[str, int]:
    """How many times each trigger missed since it last fired."""
    rows = await db.execute(
        sa.select(TriggerFiring.trigger_id, sa.func.sum(TriggerFiring.count))
        .join(Trigger, Trigger.id == TriggerFiring.trigger_id)
        .where(TriggerFiring.trigger_id.in_(trigger_ids), TriggerFiring.status == "missed",
               sa.or_(Trigger.last_fired_at.is_(None),
                      TriggerFiring.at > Trigger.last_fired_at))
        .group_by(TriggerFiring.trigger_id))
    return {trigger_id: int(count) for trigger_id, count in rows}


def missed_times(schedules: dict[str, tuple[CronSchedule, datetime]], until: datetime,
                 local=datetime.astimezone) -> dict[str, tuple[int, datetime, datetime]]:
    """For each schedule, the times after its own `since` and before the minute of `until`:
    how many, the first and the last.

    `local` is either one `moment -> wall clock` function (all triggers share it, as
    they did before zones were per trigger), or a `{trigger_id: function}` map — each
    cron then reads the clock of its own zone.
    """
    clocks = (dict.fromkeys(schedules, local) if callable(local)
              else {key: local.get(key, datetime.astimezone) for key in schedules})
    end = until.astimezone(UTC).replace(second=0, microsecond=0)
    starts = {key: max(since.astimezone(UTC), end - LOOK_BACK).replace(second=0, microsecond=0)
              for key, (_, since) in schedules.items()}
    found: dict[str, tuple[int, datetime, datetime]] = {}
    moment = min(starts.values(), default=end) + _MINUTE
    while moment < end:
        for key, (schedule, _) in schedules.items():
            if moment > starts[key] and schedule.matches(clocks[key](moment)):
                count, first, _last = found.get(key, (0, moment, moment))
                found[key] = (count + 1, first, moment)
        moment += _MINUTE
    return found


async def _note_missed(db, schedules: dict[str, tuple[CronSchedule, datetime]],
                       now: datetime, clocks: dict[str, Callable[[datetime], datetime]]) -> None:
    """Writes down the times that passed since the last tick, and that this one happened.

    They are only written down, not made up for: a run hours late may do harm, so
    whether to start it is left to the user.
    """
    row = await db.get(AppSetting, TICK_KEY)
    last = datetime.fromisoformat(row.value["at"]) if row and row.value.get("at") else None
    minute = now.replace(second=0, microsecond=0)
    if last and minute <= last <= now:            # this minute is already seen to
        return
    if row is None:
        row = AppSetting(key=TICK_KEY, value={})
        db.add(row)
    row.value = {"at": now.astimezone(UTC).isoformat()}
    if last is None or last > now:                # the first tick ever, or a clock set back
        return
    # a thread: a month of minutes takes a moment, and nothing else may wait for it
    missed = await asyncio.to_thread(
        missed_times, {key: (schedule, max(last, created))
                       for key, (schedule, created) in schedules.items()}, now, clocks)
    for trigger_id, (count, first, latest) in missed.items():
        log.warning("cron trigger %s missed %s time(s), the last at %s",
                    trigger_id[:8], count, latest)
        await _record(db, trigger_id, "missed", source="cron", at=latest, since=first,
                      count=count)


# --------------------------------------------------------------------------- #
#  Cron scheduler — one tick per minute, deduplicated by last_fired_at
# --------------------------------------------------------------------------- #
async def cron_tick(now: datetime | None = None) -> list[str]:
    """Fires every enabled cron trigger whose schedule matches `now` in its own zone.

    A trigger whose plan is switched off is passed over (see `held_triggers`).

    Dedup: a trigger never fires twice within the same minute (the loop runs
    more often than once a minute on purpose — it must not drift).
    """
    zone = now.tzinfo if now else None      # None = the zone of this computer
    now = now or datetime.now().astimezone()
    fired: list[str] = []
    async with session_scope() as db:
        rows = (await db.execute(
            sa.select(Trigger).where(Trigger.enabled.is_(True),
                                     Trigger.kind == "cron"))).scalars().all()
        held = await held_triggers(db) if rows else {}
        due = []
        watched: dict[str, tuple[CronSchedule, datetime]] = {}
        # One clock per trigger: an explicit IANA zone, or the host's zone (the
        # historical default). `cron_tick(now)` from tests pins that default to
        # `now.tzinfo`, so a tick stays deterministic.
        clocks: dict[str, Callable[[datetime], datetime]] = {}
        host_clock = (lambda moment: moment.astimezone(zone)) if zone else datetime.astimezone
        for trigger in (row for row in rows if row.id not in held):
            try:
                schedule = parse_cron(trigger.schedule)
            except CronError as exc:
                log.warning("trigger %s has a bad cron expression (%s) — disabling",
                            trigger.id[:8], exc)
                trigger.enabled = False
                continue
            watched[trigger.id] = (schedule, trigger.created_at)
            clocks[trigger.id] = localizer(trigger.timezone) if trigger.timezone else host_clock
            if not schedule.matches(clocks[trigger.id](now)):
                continue
            last = trigger.last_fired_at
            if last and last.astimezone(UTC).replace(second=0, microsecond=0) == \
                    now.astimezone(UTC).replace(second=0, microsecond=0):
                continue            # already fired this minute
            due.append(trigger.id)
        await _note_missed(db, watched, now, clocks)
    for trigger_id in due:
        try:
            await fire(trigger_id, source="cron")
            fired.append(trigger_id)
        except Exception as exc:  # noqa: BLE001 — the others are still to be fired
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
