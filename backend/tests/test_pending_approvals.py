"""The unified pending-approvals list behind the amber chips (project section,
flows list, runs list).

Two kinds share one endpoint: approval gates of runs that are still open, and
pending tool approvals from the bridge — each with enough context (flow, run,
session) for the UI to say *where* the decision is needed. Filters narrow the
list the way each view is scoped.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import approvals as approvals_mod
from app.db import Base
from app.models import Agent, Approval, ChatSession, Flow, FlowRun, NodeRun, Turn

PROJECT = "11111111-1111-4111-8111-111111111111"
OTHER_PROJECT = "22222222-2222-4222-8222-222222222222"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pending.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    asyncio.run(prepare())
    monkeypatch.setattr(approvals_mod, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


def _seed(factory, project_id: str = PROJECT, *, gate_status: str = "waiting",
          run_status: str = "running", tool_status: str = "pending",
          title: str = "Review chat") -> dict:
    """One project's worth of pending work: a flow run parked on an approval
    gate plus a chat turn with a pending tool approval."""
    async def scenario():
        async with factory() as s:
            agent = Agent(name="A", slug=f"a-{project_id[:8]}", engine="demo")
            s.add(agent)
            await s.flush()
            session = ChatSession(agent_id=agent.id, project_id=project_id,
                                  title=title)
            s.add(session)
            await s.flush()
            turn = Turn(session_id=session.id, prompt="go", status="running")
            s.add(turn)
            flow = Flow(project_id=project_id, name="Release",
                        graph={"nodes": [{"key": "gate", "kind": "approval",
                                          "label": "Ship it",
                                          "message": "Sure about prod?"}],
                               "edges": []})
            s.add(flow)
            await s.flush()
            run = FlowRun(flow_id=flow.id, project_id=project_id,
                          status=run_status)
            s.add(run)
            await s.flush()
            node = NodeRun(flow_run_id=run.id, node_key="gate",
                           kind="approval", status=gate_status)
            s.add(node)
            await s.flush()
            approval = Approval(turn_id=turn.id, tool_name="Bash",
                               status=tool_status)
            s.add(approval)
            await s.flush()
            await s.commit()
            return {"run_id": run.id, "flow_id": flow.id,
                    "gate_id": node.id, "tool_id": approval.id,
                    "session_id": session.id}
    return asyncio.run(scenario())


def test_pending_lists_gates_and_tools_with_context(env):
    factory = env
    ids = _seed(factory)

    async def scenario():
        return await approvals_mod.pending_approvals(project_id=PROJECT)
    rows = asyncio.run(scenario())
    assert len(rows) == 2
    gate = next(r for r in rows if r["kind"] == "gate")
    tool = next(r for r in rows if r["kind"] == "tool")
    assert gate["id"] == ids["gate_id"]
    assert gate["flow_name"] == "Release"
    assert gate["label"] == "Ship it"            # from the graph, not the key
    assert gate["message"] == "Sure about prod?"
    assert gate["run_id"] == ids["run_id"]
    assert tool["id"] == ids["tool_id"]
    assert tool["tool_name"] == "Bash"
    assert tool["session_title"] == "Review chat"
    assert tool["session_id"] == ids["session_id"]
    assert tool["flow_id"] is None and tool["run_id"] is None   # a chat call


def test_pending_filters_by_project_run_and_flow(env):
    factory = env
    mine = _seed(factory, PROJECT)
    _seed(factory, OTHER_PROJECT, title="Other chat")

    async def scenario():
        by_project = await approvals_mod.pending_approvals(project_id=OTHER_PROJECT)
        by_run = await approvals_mod.pending_approvals(run_id=mine["run_id"])
        by_flow = await approvals_mod.pending_approvals(flow_id=mine["flow_id"])
        return by_project, by_run, by_flow
    by_project, by_run, by_flow = asyncio.run(scenario())
    # project: only the other project's two items, and its chat — not mine
    assert len(by_project) == 2
    assert {r["session_title"] for r in by_project if r["kind"] == "tool"} == {"Other chat"}
    # run: the gate of that run — the chat tool approval has no run
    assert [r["kind"] for r in by_run] == ["gate"]
    assert by_run[0]["id"] == mine["gate_id"]
    # flow: the gate of that flow — the chat tool approval belongs to no flow
    assert [r["kind"] for r in by_flow] == ["gate"]


def test_decided_and_finished_items_are_gone(env):
    factory = env
    _seed(factory, PROJECT, gate_status="succeeded", run_status="succeeded",
          tool_status="approved")

    async def scenario():
        return await approvals_mod.pending_approvals(project_id=PROJECT)
    assert asyncio.run(scenario()) == []


def test_a_finished_run_stops_counting_even_with_a_parked_node(env):
    """A waiting node inside a dead run is history, not a decision."""
    factory = env
    _seed(factory, PROJECT, gate_status="waiting", run_status="failed",
          tool_status="pending")

    async def scenario():
        return await approvals_mod.pending_approvals(project_id=PROJECT)
    rows = asyncio.run(scenario())
    assert [r["kind"] for r in rows] == ["tool"]     # only the live tool call
