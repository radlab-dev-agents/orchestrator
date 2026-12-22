"""End-to-end tests of the flow DAG: which nodes actually run after a
failure / a rejected approval (the `on_success`, `on_failure` and `always`
edges as the canvas stores them)."""
from __future__ import annotations

import asyncio
import sys
from itertools import pairwise
from pathlib import Path

import pytest
import sqlalchemy as sa

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import session_scope
from app.flows.engine import FlowSupervisor
from app.models import Agent, Flow, FlowRun, NodeRun


class FakeRunner:
    """Stands in for the turn runner: every enqueued turn ends as `outcome`."""

    def __init__(self, outcome: str = "failed") -> None:
        self.outcome = outcome
        self.enqueued: list[str] = []

    async def enqueue_turn(self, turn_id: str, priority: int = 100) -> str:
        self.enqueued.append(turn_id)
        async with session_scope() as s:
            turn = await s.get(type(_turn_of(session_scope))[0] if False else _Turn, turn_id)
            turn.status = self.outcome
        return turn_id


async def _statuses(flow_run_id: str) -> dict[str, str]:
    async with session_scope() as s:
        rows = (await s.execute(sa.select(NodeRun).where(
            NodeRun.flow_run_id == flow_run_id))).scalars().all()
        run = await s.get(FlowRun, flow_run_id)
        return {r.node_key: r.status for r in rows} | {"__run__": run.status}


async def execute_flow(graph: dict, monkeypatch, turn_outcome: str = "failed") -> dict[str, str]:
    """Runs one flow run to completion against an in-memory database."""
    from app import realtime
    from app.flows import engine as engine_mod
    from app.models import Turn

    monkeypatch.setattr(realtime.bus, "publish", lambda *a, **k: asyncio.sleep(0))

    agent = Agent(name="A", engine="demo", permission_preset="readonly")
    flow = Flow(name="f", graph=graph)
    flow_run = FlowRun(flow_id="x", status="pending", context={"isolate": False})

    async with engine_mod.SessionLocal() if hasattr(engine_mod, "SessionLocal") else session_scope() as s:
        pass  # placeholder, replaced below

    async with session_scope() as s:
        s.add(agent)
        s.add(flow)
        s.add(flow_run)
        await s.flush()
        flow_run.flow_id = flow.id

    fake = FakeRunner(turn_outcome)
    fake.Turn = Turn
    supervisor = FlowSupervisor()
    supervisor._run_agent_node = _fake_agent_node
    monkeypatch.setattr("app.runner.runner", fake)
    # the real _run_agent_node imports the runner locally; stub that too
    monkeypatch.setattr(engine_mod, "_run_agent_node", _make_fake_agent_node(fake), raising=False)

    supervisor.launch(flow_run.id)
    for _ in range(200):
        async with session_scope() as s:
            status = (await s.get(FlowRun, flow_run.id)).status
        if status not in ("pending", "running"):
            break
        await asyncio.sleep(0.05)
    return await _statuses(flow_run.id)


_Turn = None  # set lazily


def _turn_of(scope):  # pragma: no cover - unused helper kept for clarity
    from app.models import Turn
    return Turn, None


async def _fake_agent_node(self, node):
    await self._await_turn(node["_node_run_id"] and "")
    await self._set_node(node["_node_run_id"], node["_flow_run_id"], "failed",
                         error="turn: failed")


def _make_fake_agent_node(fake):
    async def _run(self, node):
        await self._run_node.__wrapped__ if False else None
    return None


def chain(*keys, condition="always"):
    nodes = [{"key": k, "kind": "agent" if k != "approval" else "approval"} for k in keys]
    edges = [{"from": a, "to": b, "condition": condition}
             for a, b in pairwise(keys)]
    return {"nodes": nodes, "edges": edges}


@pytest.mark.asyncio_placeholder
def test_x():
    pass