"""What is told about a run, its steps, a plan or a chat — and through which channels.

One rule has the same shape everywhere (`FIELDS`), and every level says only what it wants
different. The closest one wins:

    Settings → project → flow → plan → this run of the plan → trigger → this run
    Settings → project → this chat

A step of a flow can have its own (`node["notify"]`), and that wins over the run it is in.

Two things do not depend on any of it. What waits for a human is always told — a rule only
picks the channels — because a run nobody answers stands still. And a run inside another one
(a sub-flow, one item of a list) says nothing of its own but that: the whole is told once.

A block of a plan is the trigger that starts its flow, so its rule is the trigger's. Within a
plan the start and the end of a flow are told as the flow and its block say: "start" and "end"
of the plan are about the plan.
"""
from __future__ import annotations

import asyncio
import itertools
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa

from ..config import settings
from ..db import session_scope
from ..models import (
    Agent,
    ChatSession,
    Flow,
    FlowChain,
    FlowRun,
    NodeRun,
    NotifyRule,
    PlanRun,
    PlanStepRun,
    Project,
    Trigger,
    Turn,
)
from . import notifications, versions
from .costs import run_cost
from .decide_links import link_for

WHEN = ("always", "failed", "never")
# name -> what it may be: a switch, one of WHEN, or a list of channels
FIELDS: dict[str, str] = {
    "start": "switch", "end": "when", "step_start": "switch", "step_end": "when",
    "chat_end": "when",
    "channels": "channels",                 # runs, plans and chats
    "step_channels": "channels",            # steps; nothing = as `channels`
    "decision_channels": "channels",        # what waits for a human; nothing = every channel
}
BASE: dict = {"start": False, "end": "always", "step_start": False, "step_end": "never",
              "chat_end": "never"}
KINDS: dict[str, type] = {"project": Project, "flow": Flow, "plan": FlowChain, "trigger": Trigger,
                          "run": FlowRun, "plan_run": PlanRun, "session": ChatSession}
# Steps worth a message. A decision takes no time, an approval asks by itself.
STEP_KINDS = ("agent", "script", "subflow", "foreach", "pull_request")
TOGETHER_S = 4.0                # steps that start or end within this time share one message
MAX_LINES = 20


# --------------------------------------------------------------------------- #
#  Rules
# --------------------------------------------------------------------------- #
def clean(raw: dict | None) -> dict:
    """Only what a rule may say. An empty list of channels says nothing (= as above)."""
    known = {c["id"] for c in notifications.channels()}
    out: dict = {}
    for name, kind in FIELDS.items():
        value = (raw or {}).get(name)
        if (kind == "switch" and isinstance(value, bool)) or (kind == "when" and value in WHEN):
            out[name] = value
        elif kind == "channels" and isinstance(value, list):
            ids = [i for i in dict.fromkeys(value) if isinstance(i, str) and i in known]
            if ids:
                out[name] = ids
    return out


def merge(*levels: dict | None) -> dict:
    """The rule in force, the last level the strongest. Channels deleted since do not count."""
    out = dict(BASE)
    for level in levels:
        out.update(clean(level))
    return out


async def rule_of(db, kind: str, entity_id: str | None) -> dict:
    row = await db.get(NotifyRule, (kind, entity_id)) if entity_id else None
    return dict(row.rule or {}) if row else {}


async def set_rule(db, kind: str, entity_id: str, rule: dict | None) -> dict:
    """Stores what differs from the level above; an empty rule is no row."""
    wanted = clean(rule)
    row = await db.get(NotifyRule, (kind, entity_id))
    if row is None and wanted:
        db.add(NotifyRule(entity_type=kind, entity_id=entity_id, rule=wanted))
    elif row is not None and wanted:
        row.rule = wanted
    elif row is not None:
        await db.delete(row)
    await db.flush()
    return wanted


def in_plan(flow_levels: list[dict], plan_levels: list[dict], block: dict | None = None) -> dict:
    """What holds for a flow of a plan. Its own start and end never follow the plan's."""
    alone = merge(*flow_levels, block)
    return {**merge(*flow_levels, *plan_levels, block), "start": alone["start"], "end": alone["end"]}


async def _above_run(db, run: FlowRun) -> dict:
    """What holds for a run that says nothing itself."""
    context = run.context or {}
    levels = [notifications.general_rule(), await rule_of(db, "project", run.project_id),
              await rule_of(db, "flow", run.flow_id)]
    plan_run_id = context.get("plan_run_id")
    if not plan_run_id:
        return merge(*levels, await rule_of(db, "trigger", (context.get("trigger") or {}).get("id")))
    plan = await db.get(PlanRun, plan_run_id)
    blocks = ((plan.context or {}).get("blocks") or []) if plan else []     # as the plan started
    position = (context.get("plan_step") or {}).get("position")
    block = blocks[position] if isinstance(position, int) and position < len(blocks) else {}
    return in_plan(levels, [await rule_of(db, "plan", plan.chain_id if plan else None),
                            await rule_of(db, "plan_run", plan_run_id)], block.get("notify"))


async def above(db, kind: str, row) -> dict:
    """What holds for this thing when it says nothing itself."""
    general = notifications.general_rule()
    if kind == "project":
        return merge(general)
    if kind == "run":
        return await _above_run(db, row)
    if kind == "plan_run":
        chain = await db.get(FlowChain, row.chain_id) if row.chain_id else None
        return merge(general, await rule_of(db, "project", chain.project_id if chain else None),
                     await rule_of(db, "plan", row.chain_id))
    if kind == "trigger":
        flow = await db.get(Flow, row.flow_id)
        return merge(general, await rule_of(db, "project", flow.project_id if flow else None),
                     await rule_of(db, "flow", row.flow_id))
    return merge(general, await rule_of(db, "project", row.project_id))     # flow, plan, chat


async def in_force(db, kind: str, row) -> dict:
    """The rule of this thing with everything above it."""
    inherited = await above(db, kind, row)
    return {**inherited, **clean(await rule_of(db, kind, row.id))}


def _for_decision(rule: dict, own: Iterable[str] | None = None) -> list[str] | None:
    """Channels for a question: the step's own, else the rule's. One of them has to be on —
    a question that reaches nobody holds the run, so then every channel gets it."""
    for ids in (own, rule.get("decision_channels")):
        if ids and notifications.chosen(ids):
            return list(ids)
    return None


# --------------------------------------------------------------------------- #
#  Helpers of the messages
# --------------------------------------------------------------------------- #
def active() -> bool:
    """Is there anybody to tell? Without a channel nothing below touches the database."""
    return bool(notifications.chosen())


def _took(since: datetime | None, until: datetime | None) -> str:
    if since is None or until is None:
        return ""
    seconds = max(0, int((until - since).total_seconds()))
    if seconds < 60:
        return f"{seconds} s"
    hours, rest = divmod(seconds, 3600)
    return f"{hours} h {rest // 60} min" if hours else f"{rest // 60} min {rest % 60} s"


def _money(cost: float | None) -> str:
    return f"${cost:.2f}" if cost and cost >= 0.005 else ""


def _first_line(text: str | None, limit: int = 300) -> str:
    return next((line.strip() for line in (text or "").splitlines() if line.strip()), "")[:limit]


def _facts(*parts: str) -> str:
    return " · ".join(p for p in parts if p)


def _wanted(when: str, failed: bool) -> bool:
    return when == "always" or (when == "failed" and failed)


_line_up: tuple | None = None       # (loop, lock): events are worked out in the order they came


def _in_order() -> asyncio.Lock:
    global _line_up
    loop = asyncio.get_running_loop()
    if _line_up is None or _line_up[0] is not loop:
        _line_up = (loop, asyncio.Lock())
    return _line_up[1]


def _later(work) -> None:
    async def one() -> None:
        async with _in_order():
            await work
    notifications.soon(one())


async def _root(db, flow_run_id: str) -> FlowRun | None:
    run = await db.get(FlowRun, flow_run_id)
    seen: set[str] = set()
    while run is not None and run.parent_run_id and run.id not in seen:
        seen.add(run.id)
        run = await db.get(FlowRun, run.parent_run_id) or run
        if run.id in seen:
            break
    return run


def _run_link(run_id: str) -> str:
    return f"{settings.base_url}/#/runs/{run_id}"


def _plan_link(plan_run_id: str) -> str:
    return f"{settings.base_url}/#/planned/runs/{plan_run_id}"


# --------------------------------------------------------------------------- #
#  What waits for a human
# --------------------------------------------------------------------------- #
async def decision_channels(*, flow_run_id: str | None = None, turn_id: str | None = None,
                            node: dict | None = None) -> list[str] | None:
    """Where the question of a run, of an agent's answer, or of a step goes (None = everywhere)."""
    if not active():
        return None
    own = ((node or {}).get("notify") or {}).get("channels") if node else None
    async with session_scope() as db:
        if turn_id and not flow_run_id:
            turn = await db.get(Turn, turn_id)
            step = await db.get(NodeRun, turn.node_run_id) if turn and turn.node_run_id else None
            if step is not None:
                flow_run_id = step.flow_run_id
            elif turn is not None:
                chat = await db.get(ChatSession, turn.session_id)
                return _for_decision(await in_force(db, "session", chat)) if chat else None
        run = await _root(db, flow_run_id) if flow_run_id else None
        rule = await in_force(db, "run", run) if run else merge(notifications.general_rule())
    return _for_decision(rule, own)


async def told_about_answer(turn_id: str) -> tuple[list[str] | None, str]:
    """(channels, address in the app) for news about one answer of an agent."""
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if turn is None:
            return None, ""
        step = await db.get(NodeRun, turn.node_run_id) if turn.node_run_id else None
        if step is not None:
            run = await _root(db, step.flow_run_id)
            rule = await in_force(db, "run", run) if run else {}
            return rule.get("channels"), _run_link(step.flow_run_id)
        chat = await db.get(ChatSession, turn.session_id)
        rule = await in_force(db, "session", chat) if chat else {}
        return rule.get("channels"), f"{settings.base_url}/#/sessions/{turn.session_id}"


# --------------------------------------------------------------------------- #
#  A run: it starts, it ends
# --------------------------------------------------------------------------- #
def run_started(flow_run_id: str) -> None:
    """The first step of a run begins (the engine calls this once per start)."""
    if active():
        _later(_run_started(flow_run_id))


def _why(run: FlowRun) -> str:
    """What started it, when it was not a click."""
    context = run.context or {}
    kind = (context.get("trigger") or {}).get("kind")
    if kind == "cron":
        return "started on schedule"
    if kind == "webhook":
        return "started by a webhook"
    if kind == "flow_run":
        before = (context.get("upstream") or {}).get("flow_name") or "another flow"
        return f"started after «{before}»"
    return ""


def _called(run: FlowRun, flow: Flow | None) -> str:
    """«Flow», or «Plan» → «Flow» for a flow of a plan."""
    name = f"«{flow.name if flow else run.id}»"
    plan_name = (run.context or {}).get("plan_name")
    return f"«{plan_name}» → {name}" if plan_name else f"Flow {name}"


async def _run_started(flow_run_id: str) -> None:
    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if run is None or run.parent_run_id:
            return
        plan_run_id = (run.context or {}).get("plan_run_id")
        plan = await db.get(PlanRun, plan_run_id) if plan_run_id else None
        if plan is not None and not (plan.context or {}).get("start_told"):
            plan.context = {**(plan.context or {}), "start_told": True}
            whole = await in_force(db, "plan_run", plan)
            if whole["start"]:
                notifications.notify_soon(
                    "plan.started", f"Plan «{plan.chain_name or 'Plan'}» started",
                    {"plan_run_id": plan.id, "message": f"{plan.total} flows, one after another"},
                    _plan_link(plan.id), channels=whole.get("channels"))
        rule = await in_force(db, "run", run)
        flow = await db.get(Flow, run.flow_id)
        title = f"{_called(run, flow)} started"
        data = {"flow_run_id": run.id, "flow_id": run.flow_id, "message": _why(run)}
    if rule["start"]:
        notifications.notify_soon("flow.started", title, data, _run_link(flow_run_id),
                                  channels=rule.get("channels"))


def run_ended(flow_run_id: str) -> None:
    if active():
        _later(_run_ended(flow_run_id))


async def _run_ended(flow_run_id: str) -> None:
    await _flush(flow_run_id)                   # its last steps are told before its end
    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if run is None or run.parent_run_id or run.status not in ("succeeded", "failed"):
            return                              # part of a whole, or run again meanwhile
        rule = await in_force(db, "run", run)
        failed = run.status == "failed"
        if not _wanted(rule["end"], failed):
            return
        flow = await db.get(Flow, run.flow_id)
        called, context = _called(run, flow), run.context or {}
        steps = [r.status for r in (await db.execute(sa.select(NodeRun).where(
            NodeRun.flow_run_id == run.id, NodeRun.kind.in_(STEP_KINDS)))).scalars()]
        done = sum(s == "succeeded" for s in steps)
        cost = (await run_cost(db, run.id))["cost_usd"]
        ready = not failed and run.git_status == "ready-to-merge"
        if ready and context.get("plan_run_id"):        # one copy for the plan is merged as a whole
            plan = await db.get(PlanRun, context["plan_run_id"])
            ready = not (plan and (plan.context or {}).get("worktree_branch"))
        lines = [_facts(f"{done} of {len(steps)} steps done" if steps else "",
                        _took(run.started_at, run.finished_at), _money(cost)),
                 _first_line(run.error) if failed else "",
                 f"Merged into {context['merged_into']}" if context.get("merged_into") else "",
                 f"Not merged: {_first_line(context['merge_error'])}"
                 if context.get("merge_error") and not context.get("merged") else ""]
        data = {"flow_run_id": run.id, "flow_id": run.flow_id, "status": run.status,
                "error": (run.error or "")[:300], "cost_usd": cost,
                "message": "\n".join(line for line in lines if line)}
    app_link = _run_link(flow_run_id)
    if ready:
        notifications.notify_soon("flow.ready_to_merge", f"{called} is ready to merge", data,
                                  link_for("merge_run", flow_run_id), app_link=app_link,
                                  channels=rule.get("channels"))
    else:
        notifications.notify_soon("flow.finished", f"{called} {run.status}", data, app_link,
                                  channels=rule.get("channels"))


def plan_ended(plan_run_id: str) -> None:
    if active():
        _later(_plan_ended(plan_run_id))


async def _plan_ended(plan_run_id: str) -> None:
    async with session_scope() as db:
        plan = await db.get(PlanRun, plan_run_id)
        if plan is None or plan.status not in ("succeeded", "failed"):
            return
        rule = await in_force(db, "plan_run", plan)
        steps = (await db.execute(sa.select(PlanStepRun).where(
            PlanStepRun.plan_run_id == plan_run_id))).scalars().all()
        run_ids = [s.flow_run_id for s in steps if s.flow_run_id]
        runs = [await db.get(FlowRun, i) for i in run_ids]
        cost = sum([(await run_cost(db, i))["cost_usd"] for i in run_ids])
    for run_id in run_ids:
        await _flush(run_id)
    failed = plan.status == "failed"
    if not _wanted(rule["end"], failed):
        return
    done = sum(s.status == "succeeded" for s in steps)
    message = "\n".join(line for line in (
        _facts(f"{done} of {len(steps)} flows done", _took(plan.started_at, plan.finished_at),
               _money(cost)), _first_line(plan.error) if failed else "") if line)
    data = {"plan_run_id": plan_run_id, "status": plan.status, "error": (plan.error or "")[:300],
            "cost_usd": cost, "message": message}
    name, app_link = plan.chain_name or "Plan", _plan_link(plan_run_id)
    if not failed and (plan.context or {}).get("worktree_branch") \
            and any(r and r.git_status == "ready-to-merge" for r in runs):
        notifications.notify_soon("plan.ready_to_merge", f"Plan «{name}» is ready to merge", data,
                                  link_for("merge_plan", plan_run_id), app_link=app_link,
                                  channels=rule.get("channels"))
    else:
        notifications.notify_soon("plan.finished", f"Plan «{name}» {plan.status}", data, app_link,
                                  channels=rule.get("channels"))


# --------------------------------------------------------------------------- #
#  Steps
# --------------------------------------------------------------------------- #
@dataclass
class _Batch:
    flow_run_id: str
    title: str                                  # «Flow» or «Plan» → «Flow»
    channels: list[str] | None
    lines: list[tuple[int, str, dict]] = field(default_factory=list)
    opened: float = field(default_factory=time.monotonic)


_batches: dict[tuple, _Batch] = {}
_ends_told: set[tuple] = set()                  # the end of one try is told once
_count = itertools.count()


def step_started(flow_run_id: str, node: dict, attempt: int) -> None:
    if active() and (node.get("kind") or "agent") in STEP_KINDS:
        _later(_step(flow_run_id, node["key"], {"event": "started", "attempt": attempt}, node))


def step_ended(flow_run_id: str, row: NodeRun) -> None:
    """Called with the row just saved: by the time this is told, a loop may have reset it."""
    if active() and row.kind in STEP_KINDS and row.status in ("succeeded", "failed"):
        this = (row.id, row.attempt, row.started_at)
        if this in _ends_told:
            return
        if len(_ends_told) > 5000:
            _ends_told.clear()
        _ends_told.add(this)
        _later(_step(flow_run_id, row.node_key, {
            "event": row.status, "attempt": row.attempt, "turn_id": row.turn_id,
            "took": _took(row.started_at, row.finished_at), "error": _first_line(row.error, 200)}))


async def _step(flow_run_id: str, key: str, what: dict, node: dict | None = None) -> None:
    async with session_scope() as db:
        run = await db.get(FlowRun, flow_run_id)
        if run is None or run.parent_run_id:
            return
        rule = await in_force(db, "run", run)
        flow = await db.get(Flow, run.flow_id)
        if node is None:
            graph = await versions.graph_for_run(db, run, flow)
            node = next((n for n in graph.get("nodes") or [] if n.get("key") == key), {})
        own = node.get("notify") if isinstance(node.get("notify"), dict) else {}
        started, failed = what["event"] == "started", what["event"] == "failed"
        if started:
            wanted = own["start"] if isinstance(own.get("start"), bool) else rule["step_start"]
        else:
            wanted = _wanted(own["end"] if own.get("end") in WHEN else rule["step_end"], failed)
        if not wanted:
            return
        turn = await db.get(Turn, what["turn_id"]) if what.get("turn_id") else None
        plan_name = (run.context or {}).get("plan_name")
        title = f"«{flow.name if flow else run.id}»"
        if plan_name:
            title = f"«{plan_name}» → {title}"
    label = node.get("label") or key
    again = f", try {what['attempt']}" if (what.get("attempt") or 0) > 1 else ""
    if started:
        line = f"▶ {label}{again} started"
    else:
        facts = _facts(what.get("took", ""), _money(turn.cost_usd if turn else 0))
        line = f"{'✗' if failed else '✓'} {label}{again} {'failed' if failed else 'done'}" \
               + (f" ({facts})" if facts else "") \
               + (f": {what['error']}" if failed and what.get("error") else "")
    own_ids = clean({"channels": own.get("channels")}).get("channels")
    channels = own_ids or rule.get("step_channels") or rule.get("channels")
    slot = (id(asyncio.get_running_loop()), flow_run_id, tuple(channels or ()))
    batch = _batches.get(slot)
    if batch is None:
        batch = _batches[slot] = _Batch(flow_run_id, title, channels)
        notifications.soon(_flush_later(slot, batch))
    batch.lines.append((next(_count), line, {"key": key, "label": label, **{
        k: v for k, v in what.items() if k != "turn_id" and v}}))


async def _flush_later(slot: tuple, batch: _Batch) -> None:
    await asyncio.sleep(TOGETHER_S)
    if _batches.get(slot) is batch:
        _send_batch(slot)


async def _flush(flow_run_id: str) -> None:
    for slot in [s for s, b in _batches.items() if b.flow_run_id == flow_run_id]:
        _send_batch(slot)


def _send_batch(slot: tuple) -> None:
    batch = _batches.pop(slot)
    lines = [line for _, line, _ in sorted(batch.lines, key=lambda item: item[0])]
    data = {"flow_run_id": batch.flow_run_id, "steps": [facts for _, _, facts in batch.lines]}
    if len(lines) == 1:
        title = f"{batch.title}: {lines[0]}"
    else:
        events = {facts["event"] for _, _, facts in batch.lines}
        word = {("started",): "started", ("succeeded",): "done", ("failed",): "failed"}.get(
            tuple(events), "changed")
        title = f"{batch.title}: {len(lines)} steps {word}"
        rest = len(lines) - MAX_LINES
        data["message"] = "\n".join(lines[:MAX_LINES] + ([f"… and {rest} more"] if rest > 0 else []))
    notifications.notify_soon("step.update", title, data, _run_link(batch.flow_run_id),
                              channels=batch.channels)


# --------------------------------------------------------------------------- #
#  Chats
# --------------------------------------------------------------------------- #
def chat_answered(turn_id: str) -> None:
    """An answer outside a flow ended. Only that it did: what it says stays in the app."""
    if active():
        _later(_chat_answered(turn_id))


async def _chat_answered(turn_id: str) -> None:
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        chat = await db.get(ChatSession, turn.session_id) if turn else None
        if chat is None or turn.node_run_id or turn.status not in ("succeeded", "failed", "timeout"):
            return
        rule = await in_force(db, "session", chat)
        failed = turn.status != "succeeded"
        if not _wanted(rule["chat_end"], failed):
            return
        agent = await db.get(Agent, chat.agent_id)
    message = "\n".join(line for line in (
        _facts(agent.name if agent else "", _took(turn.started_at, turn.finished_at),
               _money(turn.cost_usd)), _first_line(turn.error) if failed else "") if line)
    notifications.notify_soon(
        "chat.answered", f"{'No answer' if failed else 'Answer ready'}: {chat.title or 'Chat'}",
        {"session_id": chat.id, "turn_id": turn.id, "status": turn.status, "message": message},
        f"{settings.base_url}/#/sessions/{chat.id}", channels=rule.get("channels"))
