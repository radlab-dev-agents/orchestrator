"""The Planned view's data — one read over triggers, chains, flows and runs.

`GET /api/planned-runs` (served from `chains.py`, which owns the route) answers the
three questions the view asks:

  * *what is scheduled?* — `items`, one per trigger: its flow, kind, next firing (cron),
    the run it follows (`flow_run`), its enabled flag, the switched-off plans holding it
    (`plan_off`) and its latest run;
  * *what was drawn?* — `chains`, every line of flows in Planned with the trigger of
    each step;
  * *what depends on what?* — `graph`, the flows that take part in either, so the front
    end reuses the read-only flow diagram (`flow-diagram.js`) to draw the whole network
    instead of a bare table.

The helpers here are the pieces the canvas and the tests use directly; the route itself
lives next to the chain endpoints it draws together with.
"""
from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa

from ...models import Flow, FlowChain, FlowRun, PlanRun, PlanStepRun, Trigger
from ...services import run_settings
from ...services import tags as tag_svc
from ...services import triggers as svc
from ...services.marks import with_marks
from ...services.triggers import CronError, parse_cron
from .common import _rows
from .triggers import _out

_ACTIVE = ("pending", "running")


def _next_times(schedule: str, timezone: str = "") -> list[str]:
    """The next ~5 firing times of a cron expression, in the trigger's own zone.

    A stored schedule that no longer parses (edited by hand, imported from an older
    backup) must not take the whole endpoint down — it simply gets no next times, and
    the view shows the expression itself. An empty zone means the computer's local
    time, so an older trigger keeps behaving exactly as it did.
    """
    try:
        parsed = parse_cron(schedule)
    except (CronError, ValueError):
        return []
    clock = svc.localizer(timezone)
    times: list[str] = []
    moment = datetime.now(UTC)
    for _ in range(5):
        moment = svc.next_matches(parsed, moment, local=clock)
        if moment is None:
            break
        times.append(clock(moment).isoformat())
    return times


def _run_out(run: FlowRun | None) -> dict | None:
    """The compact run shape the Planned view needs — not the full run row."""
    if run is None:
        return None
    return {
        "id": run.id,
        "status": run.status,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


def _out_of_run(trigger: Trigger | None, names: dict[str, str] | None = None) -> dict | None:
    """A trigger the way the Planned list shows it (the shape of `triggers._out`)."""
    return _out(trigger, names) if trigger is not None else None


def _latest_run_of(runs: list[FlowRun], flow_id: str | None) -> FlowRun | None:
    """The run a flow node is coloured with: the ACTIVE one when there is one, otherwise
    the most recent by start time."""
    rows = [run for run in runs if run.flow_id == flow_id]
    active = [run for run in rows if run.status in _ACTIVE]
    pool = active or rows
    if not pool:
        return None
    return max(pool, key=lambda run: run.started_at or run.created_at)


def _summary_of(flow_id: str, per_flow: dict[str, list[Trigger]], flow_names: dict[str, str],
                now: datetime) -> str:
    """One line per flow node, describing how it is scheduled — taken from the first
    enabled trigger that has something to say."""
    for trigger in per_flow.get(flow_id, []):
        if trigger.kind == "flow_run":
            if not trigger.source_flow_id:
                return "by hand"          # nothing to wait for — a line you start yourself
            source = flow_names.get(trigger.source_flow_id, "a deleted flow")
            return f"after {source} {trigger.source_outcome or 'any'}"
        if trigger.kind == "cron":
            try:
                parsed = parse_cron(trigger.schedule)
            except (CronError, ValueError):
                return trigger.schedule or "scheduled"
            clock = svc.localizer(trigger.timezone)
            moment = svc.next_matches(parsed, now, local=clock)
            if moment is not None:
                return f"next {clock(moment).isoformat()[:16].replace('T', ' ')}"
            return trigger.schedule or "scheduled"
        if trigger.kind == "webhook":
            return "via webhook"
    return "on demand"          # watched source only — never starts by itself


def _arrow_label(trigger: dict | None) -> str:
    """What the arrow into a flow says on the canvas — the trigger that starts it."""
    if not trigger:
        return "any"
    kind = trigger.get("kind") or "flow_run"
    if kind == "flow_run":
        return trigger.get("source_outcome") or "any"
    if kind == "cron":
        return trigger.get("schedule") or "cron"
    if kind == "webhook":
        return "webhook"
    return "any"


async def _chain_steps(db, raw_steps: list, names: dict[str, str] | None = None) -> list[dict]:
    """The stored references of the steps of a chain, each with its flow and its trigger.

    A flow deleted since the chain was drawn stays on the canvas — the node is there,
    only its `trigger` is gone — so a chain can be repaired instead of vanishing; a step
    whose trigger no longer exists (deleted by hand) keeps its place too.
    """
    if names is None:
        rows = (await db.execute(sa.select(Flow.id, Flow.name))).all()
        names = dict(rows)
    views: list[dict] = []
    for step in raw_steps:
        if not isinstance(step, dict) or not step.get("flow_id"):
            continue
        flow = await db.get(Flow, step["flow_id"])
        trigger = await db.get(Trigger, step["trigger_id"]) if step.get("trigger_id") else None
        views.append({
            "flow_id": step["flow_id"],
            "flow_name": names.get(step["flow_id"], ""),
            "missing": flow is None,
            "from_port": step.get("from_port"),
            "to_port": step.get("to_port"),
            "position": step.get("position"),
            "trigger_id": trigger.id if trigger else None,
            "trigger": _out(trigger, names) if trigger else None,
            "settings": await run_settings.block_of(db, trigger) if trigger else None,
        })
    return views


def _plan_summary(plan: PlanRun, current: str = "") -> dict:
    """One plan run the way the Planned list shows it — a line, not the whole history."""
    return {
        "id": plan.id,
        "chain_id": plan.chain_id,
        "chain_name": plan.chain_name,
        "status": plan.status,
        "position": plan.position,
        "total": plan.total,
        "current": current,            # the flow of the step it is on (or stopped at)
        "error": plan.error,
        "isolated": plan.isolated,
        "started_at": plan.started_at.isoformat() if plan.started_at else None,
        "finished_at": plan.finished_at.isoformat() if plan.finished_at else None,
        "created_at": plan.created_at.isoformat() if plan.created_at else None,
    }


async def read_plan_summaries(db, plans: list[PlanRun]) -> list[dict]:
    """The plans with the name of the flow they are on — one read for the whole list."""
    if not plans:
        return []
    ids = [plan.id for plan in plans]
    steps = (await db.execute(
        sa.select(PlanStepRun).where(PlanStepRun.plan_run_id.in_(ids))
        .order_by(PlanStepRun.plan_run_id, PlanStepRun.position))).scalars().all()
    by_plan: dict[str, list[PlanStepRun]] = {}
    for step in steps:
        by_plan.setdefault(step.plan_run_id, []).append(step)
    out: list[dict] = []
    for plan in plans:
        rows = by_plan.get(plan.id, [])
        running = next((step for step in rows if step.status == "running"), None)
        current = (running or (rows[plan.position] if plan.position < len(rows) else None))
        out.append(_plan_summary(plan, current.flow_name if current else ""))
    return out


async def shares_copy(db, chain_id: str) -> bool:
    """Do the flows of this plan share one copy when it is run as a plan?"""
    return bool((await run_settings.read(db, "plan", chain_id)).get("one_copy"))


def _chain_row(chain: FlowChain, steps: list[dict]) -> dict:
    """The chain as the canvas reads it: its fields, the steps resolved."""
    out = _rows(chain, ("id", "name", "description", "steps", "enabled", "project_id"))
    out["description"] = out.get("description") or ""
    out.pop("steps", None)          # the stored references — the resolved ones go in
    out["steps"] = steps
    return out


async def _planned_payload(db, flows: dict[str, Flow], triggers: list[Trigger],
                           runs: list[FlowRun], chains: list[FlowChain],
                           plan_runs: list[PlanRun] | None = None) -> dict:
    """The payload of `GET /api/planned-runs` — split out of the route so the drawing
    rules (which flow joins the graph, what an arrow says) can be tested on their own."""
    flow_names = {flow_id: flow.name for flow_id, flow in flows.items()}
    held = await svc.held_triggers(db)        # by switched-off plans, of every project

    missed = await svc.missed_since_last(db, [trigger.id for trigger in triggers])

    # --- items: one per trigger, the ones that fire first, then by flow name --------
    items = []
    for trigger in triggers:
        item = _out_of_run(trigger, flow_names)
        item["flow_name"] = flow_names.get(trigger.flow_id, "")
        item["project_id"] = flows[trigger.flow_id].project_id \
            if trigger.flow_id in flows else None
        item["plan_off"] = held.get(trigger.id, [])
        item["next_times"] = (_next_times(trigger.schedule, trigger.timezone)
                              if trigger.kind == "cron" and not item["plan_off"] else [])
        item["missed"] = missed.get(trigger.id, 0)       # times, since it last fired
        item["last_run"] = _run_out(_latest_run_of(runs, trigger.flow_id))
        if trigger.kind == "flow_run":
            item["source_last_run"] = _run_out(_latest_run_of(runs, trigger.source_flow_id))
        items.append(item)
    items.sort(key=lambda item: (not item["enabled"] or bool(item["plan_off"]),
                                 str(item["flow_name"]).lower()))

    # --- chains: the drawings, each step with its flow and its trigger ---------------
    # …and the last plan run of the line, so the list can say "3 of 5, running" instead
    # of pretending a chain is only a drawing.
    summaries = await read_plan_summaries(db, list(plan_runs or []))
    by_chain: dict[str | None, list[dict]] = {}
    for summary in summaries:
        by_chain.setdefault(summary["chain_id"], []).append(summary)
    tags_by_id = await tag_svc.tags_by_entity(
        db, "plan", [chain.id for chain in chains])
    chain_items = []
    for chain in chains:
        steps = await _chain_steps(db, chain.steps or [], flow_names)
        mine = by_chain.get(chain.id, [])
        active = next((plan for plan in mine
                       if plan["status"] in ("pending", "running")), None)
        chain_items.append({"id": chain.id, "name": chain.name,
                            "description": chain.description or "",
                            "enabled": chain.enabled,
                            "one_copy": await shares_copy(db, chain.id),
                            "project_id": chain.project_id,
                            "tags": tags_by_id.get(chain.id, []),
                            "steps": steps,
                            "last_plan_run": mine[0] if mine else None,
                            "active_plan_run": active})
    await with_marks(db, "plan", chain_items)

    # --- the graph: the flows of the chains plus the flows the triggers touch -------
    # A disabled trigger waits in the list only: it does not add nodes or edges until
    # it is switched back on (its flow may still appear as a watched source of an
    # enabled one, or as a target of its own enabled trigger). One held by a switched-off
    # plan keeps its flow on the diagram, but draws no arrow and promises no next run.
    enabled = [trigger for trigger in triggers if trigger.enabled]
    live = [trigger for trigger in enabled if trigger.id not in held]
    per_flow: dict[str, list[Trigger]] = {}
    for trigger in live:
        per_flow.setdefault(trigger.flow_id, []).append(trigger)

    chain_flow_ids: set[str] = set()
    chain_edges: list[dict] = []
    chained: set[str] = set()
    for chain in chain_items:
        if not chain["enabled"]:
            continue
        for index, step in enumerate(chain["steps"]):
            flow_id = step["flow_id"]
            if flow_id in flows:
                chain_flow_ids.add(flow_id)
            if not index:
                continue
            previous = chain["steps"][index - 1]["flow_id"]
            if previous not in flows or flow_id not in flows:
                continue
            trigger = step.get("trigger") or {}
            if step.get("trigger_id"):
                chained.add(step["trigger_id"])
            chain_edges.append({
                "from": previous, "to": flow_id, "chain": chain["id"],
                "trigger_id": step.get("trigger_id"),
                "kind": trigger.get("kind") or "flow_run",
                "condition": _arrow_label(step.get("trigger")),
            })

    graph_flow_ids = set(chain_flow_ids) | {trigger.flow_id for trigger in enabled}
    for trigger in enabled:
        if trigger.kind == "flow_run" and trigger.source_flow_id in flows:
            graph_flow_ids.add(trigger.source_flow_id)

    # A `flow_run` trigger no chain names is still a dependency between two flows.
    edges = chain_edges + [
        {"from": trigger.source_flow_id, "to": trigger.flow_id, "chain": None,
         "trigger_id": trigger.id, "kind": "flow_run",
         "condition": trigger.source_outcome or "any"}
        for trigger in live
        if trigger.kind == "flow_run" and trigger.id not in chained
        and trigger.source_flow_id in graph_flow_ids and trigger.flow_id in graph_flow_ids]

    nodes = [{"key": flow_id, "kind": "flow", "label": flows[flow_id].name,
              "summary": _summary_of(flow_id, per_flow, flow_names, datetime.now(UTC))}
             for flow_id in sorted(graph_flow_ids, key=lambda fid: flows[fid].name.lower())]

    # --- node_runs: colour each flow node with its latest run ------------------------
    node_runs = []
    for flow_id in graph_flow_ids:
        run = _latest_run_of(runs, flow_id)
        if run is None:
            continue
        node_runs.append({"node_key": flow_id, "run_id": run.id, "status": run.status,
                          "started_at": run.started_at.isoformat() if run.started_at else None,
                          "finished_at": run.finished_at.isoformat() if run.finished_at else None})

    return {"items": items, "chains": chain_items,
            # the plans that ran — newest first, capped by the route that reads them
            "plan_runs": summaries,
            # The graph is what the read-only diagram draws: the flow nodes, the arrows
            # between them and the lines to frame — `chains` travels inside it because
            # that is where `flow-diagram.js` looks for the frames.
            "graph": {"nodes": nodes, "edges": edges, "chains": chain_items},
            "node_runs": node_runs}
