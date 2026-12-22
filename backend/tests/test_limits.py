"""Concurrency limits: parallel flow steps, total / per-flow / per-chat limits,
the queue of flow runs, and waiting for a busy remote machine.

The flows run for real — the queue runner, the flow supervisor and the `demo`
engine as a subprocess — against a throwaway database.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app.api.routes import flows as flows_routes
from app.api.routes import sessions as sessions_routes
from app.api.routes import system as system_routes
from app.api.routes.schemas import LimitsIn, SessionIn, TurnIn
from app.config import settings
from app.flows import engine as engine_mod
from app.models import Flow, FlowRun, NodeRun, Turn
from app.runners.hub import RunnerConn, RunnerHub
from app.services.limits import get_limits, set_limits
from app_harness import app_env_fixture, make_agent, make_flow, run_app, wait_for_runs  # noqa: F401


def _fanout(agent_id: str, width: int = 3) -> dict:
    """a1 → a2 … a(1+width): the case the user reported."""
    nodes = [{"key": f"a{i}", "kind": "agent", "agent_id": agent_id, "prompt": f"step {i}"}
             for i in range(1, width + 2)]
    edges = [{"from": "a1", "to": node["key"]} for node in nodes[1:]]
    return {"nodes": nodes, "edges": edges}


async def _start(supervisor, flow_id: str) -> str:
    async with db_mod.session_scope() as s:
        flow = await s.get(Flow, flow_id)
        run = FlowRun(flow_id=flow_id, project_id=flow.project_id, status="pending",
                      inputs={}, context={})
        s.add(run)
        await s.flush()
        run_id = run.id
    supervisor.launch(run_id)
    return run_id


async def _limits(**values) -> None:
    async with db_mod.session_scope() as s:
        await set_limits(s, **values)


# --------------------------------------------------------------------------- #
#  Parallel steps of one flow
# --------------------------------------------------------------------------- #
def test_steps_sharing_one_agent_run_in_parallel(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Solo")           # concurrency_limit = 1: chats only
        await _limits(max_agents=10)
        run_id = await _start(supervisor, await make_flow("fan", _fanout(agent)))
        return await wait_for_runs([run_id])

    seen = run_app(monkeypatch, scenario)
    assert seen["final"] == ["succeeded"]
    assert seen["turns"] == 3                        # a2, a3, a4 side by side


@pytest.mark.parametrize("limits, peak", [
    ({"max_agents": 10, "max_agents_per_flow": 2}, 2),
    ({"max_agents": 1}, 1),
])
def test_limits_hold_back_steps_without_failing_them(app_env, monkeypatch, limits, peak):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Solo")
        await _limits(**limits)
        run_id = await _start(supervisor, await make_flow("fan", _fanout(agent)))
        seen = await wait_for_runs([run_id])
        async with db_mod.session_scope() as s:
            seen["nodes"] = (await s.execute(sa.select(NodeRun.status))).scalars().all()
        return seen

    seen = run_app(monkeypatch, scenario)
    assert seen["final"] == ["succeeded"]
    assert seen["nodes"] == ["succeeded"] * 4
    assert seen["turns"] == peak
    assert seen["queued"]


def test_the_run_view_says_why_a_step_waits(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Solo")
        await _limits(max_agents=10, max_agents_per_flow=1)
        run_id = await _start(supervisor, await make_flow("fan", _fanout(agent, 2)))
        waiting = []
        for _ in range(300):
            data = await flows_routes.get_flow_run(run_id)
            waiting = [n for n in data["node_runs"] if n.get("queued") and n.get("waiting_for")]
            if waiting:
                break
            await asyncio.sleep(0.05)
        await wait_for_runs([run_id])
        return waiting

    waiting = run_app(monkeypatch, scenario)
    assert waiting and "limit per flow: 1" in waiting[0]["waiting_for"]


# --------------------------------------------------------------------------- #
#  Several flow runs
# --------------------------------------------------------------------------- #
def test_flow_runs_above_the_limit_wait_as_pending(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Solo")
        await _limits(max_agents=10, max_flows=1)
        flow_id = await make_flow("one", {"nodes": [_fanout(agent)["nodes"][0]], "edges": []})
        first, second = await _start(supervisor, flow_id), await _start(supervisor, flow_id)
        await asyncio.sleep(0.3)
        data = await flows_routes.get_flow_run(second)
        seen = await wait_for_runs([first, second])
        return data, seen

    data, seen = run_app(monkeypatch, scenario)
    assert data["flow_run"]["status"] == "pending"
    assert "limit of running flows" in data["waiting_for"]
    assert seen["final"] == ["succeeded", "succeeded"]
    assert seen["runs"] == 1
    assert ("running", "pending") in seen["statuses"]      # the older one went first


def test_a_sub_flow_does_not_wait_for_the_place_its_parent_holds(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Solo")
        await _limits(max_flows=1)
        child = await make_flow("child", {"nodes": [_fanout(agent)["nodes"][0]], "edges": []})
        parent = await make_flow("parent", {
            "nodes": [{"key": "call", "kind": "subflow", "flow_id": child}], "edges": []})
        return await wait_for_runs([await _start(supervisor, parent)])

    assert run_app(monkeypatch, scenario)["final"] == ["succeeded"]


def test_cancelling_a_waiting_run_leaves_the_queue_free(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Solo")
        await _limits(max_flows=1)
        flow_id = await make_flow("one", {"nodes": [_fanout(agent)["nodes"][0]], "edges": []})
        first, second, third = [await _start(supervisor, flow_id) for _ in range(3)]
        await asyncio.sleep(0.3)
        await flows_routes.cancel_flow_run(second)
        return await wait_for_runs([first, second, third])

    assert run_app(monkeypatch, scenario)["final"] == ["succeeded", "cancelled", "succeeded"]


async def _turn_running(run_id: str) -> None:
    while True:
        async with db_mod.session_scope() as s:
            rows = (await s.execute(sa.select(Turn.status).join(
                NodeRun, NodeRun.turn_id == Turn.id).where(
                NodeRun.flow_run_id == run_id))).scalars().all()
        if "running" in rows:
            return
        await asyncio.sleep(0.02)


def _hold_after(monkeypatch, supervisor, name: str, only: list[str]):
    """Keep the loop of run `only[0]` alive right after one call of `name`."""
    held, release = asyncio.Event(), asyncio.Event()
    real = getattr(supervisor, name)

    async def holding(run_id, *args):
        result = await real(run_id, *args)
        if run_id in only and not held.is_set():
            held.set()
            await release.wait()
        return result

    monkeypatch.setattr(supervisor, name, holding)
    return held, release


def test_a_rerun_seen_by_the_old_loop_still_waits_for_a_place(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Solo")
        await _limits(max_agents=10, max_flows=1)
        flow_id = await make_flow("one", {"nodes": [_fanout(agent)["nodes"][0]], "edges": []})
        watched: list[str] = []
        # held inside one round, the loop never sees the cancel — only the rerun
        held, release = _hold_after(monkeypatch, supervisor, "_start_ready", watched)
        watched.append(await _start(supervisor, flow_id))
        await held.wait()
        await _turn_running(watched[0])
        second = await _start(supervisor, flow_id)
        await flows_routes.cancel_flow_run(watched[0])
        await _turn_running(second)                    # it took the free place
        await engine_mod.apply_rerun(watched[0], "a1")
        release.set()
        return await asyncio.wait_for(wait_for_runs([watched[0], second]), 30)

    seen = run_app(monkeypatch, scenario)
    assert seen["final"] == ["succeeded", "succeeded"]
    assert seen["turns"] == 1 and seen["runs"] == 1
    assert any(first == "running" for first, _ in seen["statuses"])   # counted


def test_a_rerun_while_the_old_loop_is_leaving_is_not_lost(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Solo")
        flow_id = await make_flow("one", {"nodes": [_fanout(agent)["nodes"][0]], "edges": []})
        watched: list[str] = []
        held, release = _hold_after(monkeypatch, supervisor, "_cancel_tree", watched)
        watched.append(await _start(supervisor, flow_id))
        await _turn_running(watched[0])
        await flows_routes.cancel_flow_run(watched[0])
        await held.wait()                              # cleaned up, about to return
        await engine_mod.apply_rerun(watched[0], "a1")
        release.set()
        return await asyncio.wait_for(wait_for_runs(watched), 20)

    assert run_app(monkeypatch, scenario)["final"] == ["succeeded"]


# --------------------------------------------------------------------------- #
#  Chats keep the agent's own limit
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("own, peak", [(1, 1), (2, 2)])
def test_chats_follow_the_agents_own_limit(app_env, monkeypatch, own, peak):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "Solo", concurrency_limit=own)
        await _limits(max_agents=10)
        turns = []
        for title in ("a", "b"):
            session = await sessions_routes.create_session(SessionIn(agent_id=agent, title=title))
            turns.append(await sessions_routes.create_turn(session["id"], TurnIn(prompt=title)))
        ids, top = [t["id"] for t in turns], 0
        while True:
            async with db_mod.session_scope() as s:
                states = [(await s.get(Turn, i)).status for i in ids]
            top = max(top, states.count("running"))
            if all(state in ("succeeded", "failed") for state in states):
                return states, top
            await asyncio.sleep(0.05)

    states, top = run_app(monkeypatch, scenario)
    assert states == ["succeeded", "succeeded"]
    assert top == peak


# --------------------------------------------------------------------------- #
#  The settings themselves
# --------------------------------------------------------------------------- #
def test_limits_default_to_the_env_value_and_are_saved_field_by_field(app_env, monkeypatch):
    async def scenario():
        await db_mod.init_db()
        async with db_mod.session_scope() as s:
            default = await get_limits(s)
        await system_routes.save_limits(LimitsIn(max_agents_per_flow=4))
        await system_routes.save_limits(LimitsIn(max_agents=7))
        info = await system_routes.system_info()
        await db_mod.engine.dispose()
        return default, info

    default, info = asyncio.run(scenario())
    assert (default.max_agents, default.max_agents_per_flow, default.max_flows) == (
        max(1, settings.max_concurrent_turns), 0, 0)
    assert info["limits"] == {"max_agents": 7, "max_agents_per_flow": 4, "max_flows": 0}
    assert info["max_concurrent_turns"] == 7


@pytest.mark.parametrize("values", [{"max_agents": 0}, {"max_flows": -1},
                                    {"max_agents_per_flow": 101}])
def test_limits_out_of_range_are_refused(values):
    with pytest.raises(ValidationError):
        LimitsIn(**values)


# --------------------------------------------------------------------------- #
#  Remote machines
# --------------------------------------------------------------------------- #
class _Socket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_json(self, message: dict) -> None:
        self.sent.append(message["payload"]["turn_id"])


async def _no_events(_event: dict) -> None:
    return None


def _busy_machine():
    hub = RunnerHub()
    hub.SLOT_POLL_S = 0.01
    socket = _Socket()
    conn = RunnerConn("m1", socket, capabilities={"max_concurrency": 1})
    return hub, conn, socket


def test_a_busy_machine_is_waited_for():
    async def scenario():
        hub, conn, socket = _busy_machine()
        await hub.attach(conn)
        first = asyncio.create_task(hub.dispatch("m1", {"turn_id": "t1"}, _no_events, 5))
        second = asyncio.create_task(hub.dispatch("m1", {"turn_id": "t2"}, _no_events, 5))
        await asyncio.sleep(0.05)
        before = list(socket.sent)
        conn.inflight["t1"].set_result({"status": "succeeded"})
        await first
        await asyncio.sleep(0.05)
        conn.inflight["t2"].set_result({"status": "succeeded"})
        return before, socket.sent, await second

    before, sent, result = asyncio.run(scenario())
    assert before == ["t1"] and sent == ["t1", "t2"]
    assert result == {"status": "succeeded"}


def test_stop_ends_the_wait_for_a_busy_machine():
    async def scenario():
        hub, conn, socket = _busy_machine()
        await hub.attach(conn)
        first = asyncio.create_task(hub.dispatch("m1", {"turn_id": "t1"}, _no_events, 5))
        second = asyncio.create_task(hub.dispatch("m1", {"turn_id": "t2"}, _no_events, 5))
        await asyncio.sleep(0.05)
        assert await hub.cancel("m1", "t2")
        with pytest.raises(RuntimeError, match="stopped while waiting"):
            await second
        conn.inflight["t1"].set_result({"status": "succeeded"})
        await first
        return socket.sent

    assert asyncio.run(scenario()) == ["t1"]
