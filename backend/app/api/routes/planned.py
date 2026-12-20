"""The Planned view's data — one read over triggers, chains, flows and runs.

`GET /api/planned-runs` (served from `chains.py`, which owns the route) answers the
three questions the view asks:

  * *what is scheduled?* — `items`, one per trigger: its flow, kind, next firing (cron),
    the run it follows (`flow_run`), its enabled flag and its latest run;
  * *what was drawn?* — `chains`, every line of flows in Planned with the trigger of
    each step;
  * *what depends on what?* — `graph`, the flows that take part in either, so the front
    end reuses the read-only flow diagram (`flow-diagram.js`) to draw the whole network
    instead of a bare table.

The helpers here are the pieces the canvas and the tests use directly; the route itself
lives next to the chain endpoints it draws together with.
"""
from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa

from ...models import Flow, FlowChain, FlowRun, Trigger, utcnow
from ...services import triggers as svc
from ...services.triggers import CronError, parse_cron
from .common import _rows
from .triggers import _out

_ACTIVE = ("pending", "running")


def _next_times(schedule: str) -> list[str]:
    """The next ~5 firing times of a cron expression (ISO strings).

    A stored schedule that no longer parses (edited by hand, imported from an older
    backup) must not take the whole endpoint down — it simply gets no next times, and
    the view shows the expression itself.
    """
    try:
        parsed = parse_cron(schedule)
    except (CronError, ValueError):
        return []
    times: list[str] = []
    moment = utcnow()
    for _ in range(5):
        moment = svc.next_matches(parsed, moment)
        if moment is None:
            break
        times.append(moment.isoformat())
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
            source = flow_names.get(trigger.source_flow_id or "", "?")
            return f"after {source} {trigger.source_outcome or 'any'}"
        if trigger.kind == "cron":
            try:
                parsed = parse_cron(trigger.schedule)
            except (CronError, ValueError):
                return trigger.schedule or "scheduled"
            moment = svc.next_matches(parsed, now)
            if moment is not None:
                return f"next {moment.isoformat()[:16].replace('T', ' ')}"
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
            "trigger_id": trigger.id if trigger else None,
            "trigger": _out(trigger, names) if trigger else None,
        })
    return views


def _chain_row(chain: FlowChain, steps: list[dict]) -> dict:
    """The chain as the canvas reads it: its fields, the steps resolved."""
    out = _rows(chain, ("id", "name", "steps", "enabled"))
    out.pop("steps", None)          # the stored references — the resolved ones go in
    out["steps"] = steps
    return out


async def _planned_payload(db, flows: dict[str, Flow], triggers: list[Trigger],
                           runs: list[FlowRun], chains: list[FlowChain]) -> dict:
    """The payload of `GET /api/planned-runs` — split out of the route so the drawing
    rules (which flow joins the graph, what an arrow says) can be tested on their own."""
    flow_names = {flow_id: flow.name for flow_id, flow in flows.items()}

    # --- items: one per trigger, enabled first, then by flow name -------------------
    items = []
    for trigger in triggers:
        item = _out_of_run(trigger, flow_names)
        item["flow_name"] = flow_names.get(trigger.flow_id, "")
        item["next_times"] = (_next_times(trigger.schedule)
                              if trigger.kind == "cron" else [])
        item["last_run"] = _run_out(_latest_run_of(runs, trigger.flow_id))
        if trigger.kind == "flow_run":
            item["source_last_run"] = _run_out(_latest_run_of(runs, trigger.source_flow_id))
        items.append(item)
    items.sort(key=lambda item: (not item["enabled"], str(item["flow_name"]).lower()))

    # --- chains: the drawings, each step with its flow and its trigger ---------------
    chain_items = []
    for chain in chains:
        steps = await _chain_steps(db, chain.steps or [], flow_names)
        chain_items.append({"id": chain.id, "name": chain.name, "enabled": chain.enabled,
                            "steps": steps})

    # --- the graph: the flows of the chains plus the flows the triggers touch -------
    # A disabled trigger waits in the list only: it does not add nodes or edges until
    # it is switched back on (its flow may still appear as a watched source of an
    # enabled one, or as a target of its own enabled trigger).
    enabled = [trigger for trigger in triggers if trigger.enabled]
    per_flow: dict[str, list[Trigger]] = {}
    for trigger in enabled:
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

    graph_flow_ids = set(chain_flow_ids) | set(per_flow)
    for trigger in enabled:
        if trigger.kind == "flow_run" and trigger.source_flow_id in flows:
            graph_flow_ids.add(trigger.source_flow_id)

    # A `flow_run` trigger no chain names is still a dependency between two flows.
    edges = chain_edges + [
        {"from": trigger.source_flow_id, "to": trigger.flow_id, "chain": None,
         "trigger_id": trigger.id, "kind": "flow_run",
         "condition": trigger.source_outcome or "any"}
        for trigger in enabled
        if trigger.kind == "flow_run" and trigger.id not in chained
        and trigger.source_flow_id in graph_flow_ids and trigger.flow_id in graph_flow_ids]

    nodes = [{"key": flow_id, "kind": "flow", "label": flows[flow_id].name,
              "summary": _summary_of(flow_id, per_flow, flow_names, utcnow())}
             for flow_id in sorted(graph_flow_ids, key=lambda fid: flows[fid].name.lower())]

    # --- node_runs: colour each flow node with its latest run ------------------------
    node_runs = []
    for flow_id in graph_flow_ids:
        run = _latest_run_of(runs, flow_id)
        if run is None:
            continue
        node_runs.append({"node_key": flow_id, "status": run.status,
                          "started_at": run.started_at.isoformat() if run.started_at else None,
                          "finished_at": run.finished_at.isoformat() if run.finished_at else None})

    return {"items": items, "chains": chain_items,
            # The graph is what the read-only diagram draws: the flow nodes, the arrows
            # between them and the lines to frame — `chains` travels inside it because
            # that is where `flow-diagram.js` looks for the frames.
            "graph": {"nodes": nodes, "edges": edges, "chains": chain_items},
            "node_runs": node_runs}
