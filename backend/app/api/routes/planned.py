"""Planned runs — the scheduling network across all flows, in one read-only view.

One endpoint answers two questions the Planned view asks:
  * *what is scheduled?* — one item per trigger: its flow, kind, next firing (cron),
    the run it follows (`flow_run`), its enabled flag and its latest run;
  * *what depends on what?* — a small graph of the flows that participate in the
    scheduling, so the front end can reuse the read-only flow diagram (`flow-diagram.js`)
    to draw the whole chain instead of a bare table.

The route deliberately takes no FastAPI dependencies — like the rest of the API it opens
its own `session_scope` — so the tests call the coroutine directly.
"""
from __future__ import annotations

import sqlalchemy as sa
from fastapi import APIRouter

from ...db import session_scope
from ...models import Flow, FlowRun, Trigger, utcnow
from ...services import triggers as svc
from ...services.triggers import CronError, parse_cron
from .triggers import _out

router = APIRouter()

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


@router.get("/planned-runs")
async def list_planned_runs():
    async with session_scope() as db:
        flows = {flow.id: flow
                 for flow in (await db.execute(sa.select(Flow))).scalars().all()}
        triggers = (await db.execute(sa.select(Trigger))).scalars().all()
        runs = (await db.execute(sa.select(FlowRun))).scalars().all()

    flow_names = {flow_id: flow.name for flow_id, flow in flows.items()}

    # The run the diagram colours a flow with: the ACTIVE one when there is one,
    # otherwise the most recent by start time.
    by_flow: dict[str, list[FlowRun]] = {}
    for run in runs:
        by_flow.setdefault(run.flow_id, []).append(run)

    def _latest(flow_id: str | None) -> FlowRun | None:
        rows = by_flow.get(flow_id or "", [])
        active = [run for run in rows if run.status in _ACTIVE]
        pool = active or rows
        if not pool:
            return None
        return max(pool, key=lambda run: run.started_at or run.created_at)

    # --- items: one per trigger, enabled first, then by flow name -------------------
    items = []
    for trigger in triggers:
        item = _out(trigger, flow_names)
        item["flow_name"] = flow_names.get(trigger.flow_id, "")
        item["next_times"] = (_next_times(trigger.schedule)
                              if trigger.kind == "cron" else [])
        item["last_run"] = _run_out(_latest(trigger.flow_id))
        if trigger.kind == "flow_run":
            item["source_last_run"] = _run_out(_latest(trigger.source_flow_id))
        items.append(item)
    items.sort(key=lambda item: (not item["enabled"], str(item["flow_name"]).lower()))

    # --- graph: the flows that participate in the scheduling, plus dependency edges --
    # A disabled trigger waits in the list only: it does not add nodes or edges until
    # it is switched back on (its flow may still appear as a watched source of an
    # enabled one, or as a target of its own enabled trigger).
    enabled = [trigger for trigger in triggers if trigger.enabled]
    per_flow: dict[str, list[Trigger]] = {}
    for trigger in enabled:
        per_flow.setdefault(trigger.flow_id, []).append(trigger)

    graph_flow_ids = set(per_flow)
    for trigger in enabled:
        if trigger.kind == "flow_run" and trigger.source_flow_id in flows:
            graph_flow_ids.add(trigger.source_flow_id)

    def _summary(flow_id: str) -> str:
        """One line per flow, describing how it is scheduled — taken from the first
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
                moment = svc.next_matches(parsed, utcnow())
                if moment is not None:
                    return f"next {moment.isoformat()[:16].replace('T', ' ')}"
                return trigger.schedule or "scheduled"
            if trigger.kind == "webhook":
                return "via webhook"
        return "on demand"          # watched source only — never starts by itself

    nodes = [{"key": flow_id, "kind": "flow", "label": flows[flow_id].name,
              "summary": _summary(flow_id)}
             for flow_id in sorted(graph_flow_ids, key=lambda fid: flows[fid].name.lower())]
    edges = [{"from": trigger.source_flow_id, "to": trigger.flow_id,
              "condition": trigger.source_outcome or "any"}
             for trigger in enabled
             if trigger.kind == "flow_run" and trigger.source_flow_id
             in graph_flow_ids and trigger.flow_id in graph_flow_ids]

    # --- node_runs: colour each flow node with its latest run ------------------------
    node_runs = []
    for flow_id in graph_flow_ids:
        run = _latest(flow_id)
        if run is None:
            continue
        node_runs.append({"node_key": flow_id, "status": run.status,
                          "started_at": run.started_at.isoformat() if run.started_at else None,
                          "finished_at": run.finished_at.isoformat() if run.finished_at else None})

    return {"items": items, "graph": {"nodes": nodes, "edges": edges},
            "node_runs": node_runs}
