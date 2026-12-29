"""Rerun from a node, and the order the run executes its steps in.

Two user-facing promises:

* the run diagram can start the run again **from** a chosen agent or command, and
  only that node plus everything depending on it runs a second time;
* the step list under the diagram follows the execution order, not the order in
  which the rows happened to be created.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import Base
from app.flows import engine as engine_mod
from app.flows.order import downstream_of, execution_order, rerun_plan, steps
from app.models import Flow, FlowRun, NodeRun, Turn


def graph(*nodes: str, edges: list[tuple[str, str]], kinds: dict | None = None) -> dict:
    kinds = kinds or {}
    return {
        "nodes": [{"key": key, "kind": kinds.get(key, "agent"), "label": key.upper()}
                  for key in nodes],
        "edges": [{"from": a, "to": b} for a, b in edges],
    }


# --------------------------------------------------------------------------- #
#  Execution order
# --------------------------------------------------------------------------- #
def test_a_chain_keeps_its_natural_order():
    g = graph("a", "b", "c", edges=[("a", "b"), ("b", "c")])
    assert execution_order(g) == ["a", "b", "c"]
    assert steps(g) == {"a": 1, "b": 2, "c": 3}


def test_a_node_always_comes_after_everything_it_depends_on():
    # drawn out of order on purpose: `code` is declared before `plan`
    g = {
        "nodes": [{"key": "code"}, {"key": "plan"}, {"key": "review"}, {"key": "start"}],
        "edges": [{"from": "start", "to": "plan"}, {"from": "plan", "to": "code"},
                  {"from": "code", "to": "review"}],
    }
    assert execution_order(g) == ["start", "plan", "code", "review"]


def test_parallel_branches_keep_the_graph_order_within_a_wave():
    g = graph("a", "b", "c", "d", edges=[("a", "b"), ("a", "c"), ("b", "d"), ("c", "d")])
    assert execution_order(g) == ["a", "b", "c", "d"]           # deterministic
    assert steps(g)["d"] == 4


def test_independent_nodes_keep_the_graph_order():
    g = graph("x", "y", "z", edges=[])
    assert execution_order(g) == ["x", "y", "z"]


def test_a_cycle_does_not_hang_and_keeps_every_node():
    g = graph("a", "b", "c", edges=[("a", "b"), ("b", "c"), ("c", "b")])
    order = execution_order(g)
    assert sorted(order) == ["a", "b", "c"]
    assert order[0] == "a"                                     # the source still comes first


def test_edges_pointing_nowhere_are_ignored():
    g = graph("a", edges=[("a", "ghost"), ("ghost", "a")])
    assert execution_order(g) == ["a"]


def test_an_empty_graph_is_not_an_error():
    assert execution_order({}) == []
    assert execution_order(None) == []


# --------------------------------------------------------------------------- #
#  Rerun plan
# --------------------------------------------------------------------------- #
def test_rerun_covers_the_node_and_everything_below_it():
    g = graph("plan", "code", "review", "ship",
              edges=[("plan", "code"), ("code", "review"), ("review", "ship")])
    assert downstream_of(g, "code") == ["code", "review", "ship"]


def test_rerun_does_not_touch_the_steps_above_or_their_neighbours():
    g = graph("plan", "design", "code", "docs",
              edges=[("plan", "code"), ("plan", "docs"), ("design", "code")])
    assert downstream_of(g, "plan") == ["plan", "code", "docs"]
    assert "design" not in downstream_of(g, "plan")


def test_a_diamond_is_rerun_once():
    g = graph("a", "b", "c", "d", edges=[("a", "b"), ("a", "c"), ("b", "d"), ("c", "d")])
    assert downstream_of(g, "a") == ["a", "b", "c", "d"]


def test_a_note_is_never_a_step_and_never_a_station():
    g = graph("plan", "note1", "code", edges=[("plan", "note1"), ("note1", "code")],
              kinds={"note1": "note"})
    # The flow does not pass through a note: `code` does not depend on `plan` just
    # because the note is drawn between them (flow_edges).
    assert downstream_of(g, "plan") == ["plan"]
    # numbering must not skip: a note between two steps is not a step
    assert execution_order(g) == ["plan", "code"]
    assert steps(g) == {"plan": 1, "code": 2}


def test_the_last_node_reruns_alone():
    g = graph("a", "b", edges=[("a", "b")])
    assert downstream_of(g, "b") == ["b"]


def test_rerun_plan_reports_the_steps_in_order():
    g = graph("a", "b", "c", edges=[("a", "b"), ("b", "c")])
    plan = rerun_plan(g, "b")
    assert plan["rerun"] == ["b", "c"]
    assert plan["steps"] == {"b": 2, "c": 3}
    assert plan["label"] == "B"


def test_a_note_cannot_be_a_rerun_start():
    g = graph("note1", "code", edges=[("note1", "code")], kinds={"note1": "note"})
    with pytest.raises(ValueError):
        rerun_plan(g, "note1")


# --------------------------------------------------------------------------- #
#  apply_rerun against a real (temporary) database
# --------------------------------------------------------------------------- #
@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'flow.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(prepare())
    monkeypatch.setattr(engine_mod, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


async def _seed(factory, g: dict) -> tuple[str, dict[str, str]]:
    """A finished run: `plan` succeeded, `code` failed, `review` never started."""
    async with factory() as db:
        flow = Flow(name="f", graph=g)
        db.add(flow)
        await db.flush()
        run = FlowRun(flow_id=flow.id, status="failed", inputs={}, context={},
                      error="node code failed")
        db.add(run)
        await db.flush()
        ids = {}
        for key, status in (("plan", "succeeded"), ("code", "failed"), ("review", "pending")):
            node = NodeRun(flow_run_id=run.id, node_key=key, kind="agent", status=status,
                           outputs={"text": f"{key} output"} if status == "succeeded" else {},
                           error="boom" if status == "failed" else "")
            db.add(node)
            await db.flush()
            ids[key] = node.id
        await db.commit()
        return run.id, ids


def test_rerun_resets_only_the_chosen_node_and_what_depends_on_it(temp_db, monkeypatch):
    g = graph("plan", "code", "review", edges=[("plan", "code"), ("code", "review")])
    run_id, _ids = asyncio.run(_seed(temp_db, g))
    launched: list[str] = []
    monkeypatch.setattr(engine_mod.supervisor, "launch", lambda rid: launched.append(rid))

    result = asyncio.run(engine_mod.apply_rerun(run_id, "code"))

    assert result["rerun"] == ["code", "review"]
    assert launched == [run_id]

    async def read():
        async with temp_db() as db:
            rows = {r.node_key: r for r in
                    (await db.execute(__import__("sqlalchemy").select(NodeRun))).scalars().all()}
            run = await db.get(FlowRun, run_id)
            return rows, run

    rows, run = asyncio.run(read())
    # upstream: untouched
    assert rows["plan"].status == "succeeded"
    assert rows["plan"].outputs == {"text": "plan output"}
    # rerun set: cleared and queued again
    for key in ("code", "review"):
        assert rows[key].status == "pending"
        assert rows[key].outputs == {}
        assert rows[key].error == ""
        assert rows[key].finished_at is None
    # the run itself is running again, with a clean error
    assert run.status == "running"
    assert run.finished_at is None
    assert run.error == ""


def test_rerun_stops_the_node_that_is_running_and_its_turn(temp_db, monkeypatch):
    g = graph("plan", "code", edges=[("plan", "code")])
    run_id, ids = asyncio.run(_seed(temp_db, g))

    async def mark_running():
        async with temp_db() as db:
            node = await db.get(NodeRun, ids["code"])
            node.status = "running"
            turn = Turn(session_id="s1", seq=1, prompt="x", status="failed",
                        node_run_id=node.id)
            db.add(turn)
            await db.flush()
            node.turn_id = turn.id
            await db.commit()
            return turn.id

    turn_id = asyncio.run(mark_running())
    cancelled: list[str] = []
    monkeypatch.setattr(engine_mod.supervisor, "launch", lambda _rid: None)
    monkeypatch.setattr("app.runner.runner.request_cancel",
                        lambda turn: _record(cancelled, turn))

    result = asyncio.run(engine_mod.apply_rerun(run_id, "code"))

    assert cancelled == [turn_id]
    assert result["cancelled_turns"] == 1
    assert "code" in result["rerun"]


async def _record(bucket: list[str], turn_id: str) -> bool:
    bucket.append(turn_id)
    return True


def test_rerun_of_an_unknown_node_is_refused(temp_db):
    g = graph("a", edges=[])
    run_id, _ = asyncio.run(_seed(temp_db, g))
    with pytest.raises(engine_mod.RerunError):
        asyncio.run(engine_mod.apply_rerun(run_id, "nope"))


def test_rerun_measures_duration_from_the_rerun(temp_db, monkeypatch):
    """After a rerun the run's started_at is the rerun moment, not the first
    launch — otherwise the displayed duration spans the idle gap between the
    original attempt and the rerun."""
    from datetime import UTC, datetime, timedelta

    g = graph("plan", "code", edges=[("plan", "code")])
    launched: list[str] = []
    monkeypatch.setattr(engine_mod.supervisor, "launch", lambda rid: launched.append(rid))

    async def seed_timed():
        async with temp_db() as db:
            flow = Flow(name="f", graph=g)
            db.add(flow)
            await db.flush()
            old_start = datetime.now(UTC) - timedelta(hours=2)
            run = FlowRun(flow_id=flow.id, status="failed", inputs={}, context={},
                          started_at=old_start, finished_at=old_start + timedelta(minutes=3))
            db.add(run)
            await db.flush()
            db.add(NodeRun(flow_run_id=run.id, node_key="plan", kind="agent",
                           status="succeeded"))
            db.add(NodeRun(flow_run_id=run.id, node_key="code", kind="agent",
                           status="failed", error="boom"))
            await db.commit()
            return run.id, old_start

    run_id, old_start = asyncio.run(seed_timed())
    before = datetime.now(UTC)
    asyncio.run(engine_mod.apply_rerun(run_id, "code"))

    async def read():
        async with temp_db() as db:
            return await db.get(FlowRun, run_id)

    run = asyncio.run(read())
    assert run.started_at.replace(tzinfo=UTC) >= before - timedelta(seconds=1)
    assert run.started_at.replace(tzinfo=UTC) > old_start + timedelta(hours=1)
    assert run.finished_at is None


def test_list_flow_runs_filters_by_several_flows(temp_db, monkeypatch):
    """`GET /flow-runs?flow_id=a&flow_id=b` — the Runs view's flow filter."""
    from app.api.routes import flows as flows_routes

    @asynccontextmanager
    async def scope():
        async with temp_db() as db:
            yield db

    monkeypatch.setattr(flows_routes, "session_scope", scope)

    async def seed():
        async with temp_db() as db:
            flows = [Flow(name="a", graph={"nodes": [], "edges": []}),
                     Flow(name="b", graph={"nodes": [], "edges": []}),
                     Flow(name="c", graph={"nodes": [], "edges": []})]
            db.add_all(flows)
            await db.flush()
            runs = [FlowRun(flow_id=flows[0].id, status="succeeded", inputs={}, context={}),
                    FlowRun(flow_id=flows[1].id, status="failed", inputs={}, context={}),
                    FlowRun(flow_id=flows[2].id, status="succeeded", inputs={}, context={})]
            db.add_all(runs)
            await db.flush()
            await db.commit()
            return [f.id for f in flows]

    a_id, b_id, c_id = asyncio.run(seed())

    async def listed(**kwargs):
        return await flows_routes.list_flow_runs(**kwargs)

    # (flow_id=None spelled out: bypassing FastAPI, the Query() default is an object)
    everything = asyncio.run(listed(flow_id=None))
    assert {r["flow_id"] for r in everything} == {a_id, b_id, c_id}
    two = asyncio.run(listed(flow_id=[a_id, b_id]))
    assert {r["flow_id"] for r in two} == {a_id, b_id}
    one = asyncio.run(listed(flow_id=a_id))            # a bare string still works
    assert [r["flow_id"] for r in one] == [a_id]
    # by the state the engine gave the run
    done = asyncio.run(listed(flow_id=None, status=["succeeded"]))
    assert {r["flow_id"] for r in done} == {a_id, c_id}
    ended = asyncio.run(listed(flow_id=None, status=["succeeded", "failed"]))
    assert len(ended) == 3


def test_list_flow_runs_latest_gives_every_flow_its_newest_run(temp_db, monkeypatch):
    """The list of flows: a busy flow must not push the last run of a quiet one out."""
    from app.api.routes import flows as flows_routes

    @asynccontextmanager
    async def scope():
        async with temp_db() as db:
            yield db

    monkeypatch.setattr(flows_routes, "session_scope", scope)
    now = datetime.now(UTC)

    async def seed():
        async with temp_db() as db:
            quiet = Flow(name="quiet", graph={"nodes": [], "edges": []})
            busy = Flow(name="busy", graph={"nodes": [], "edges": []})
            db.add_all([quiet, busy])
            await db.flush()
            db.add(FlowRun(flow_id=quiet.id, status="failed", inputs={}, context={},
                           created_at=now - timedelta(days=30)))
            db.add_all([FlowRun(flow_id=busy.id, status="failed" if n else "succeeded", inputs={},
                                context={}, created_at=now - timedelta(minutes=n)) for n in range(6)])
            await db.commit()
            return quiet.id, busy.id

    quiet_id, busy_id = asyncio.run(seed())
    rows = asyncio.run(flows_routes.list_flow_runs(flow_id=None, limit=2, latest=True))
    assert {r["flow_id"]: r["status"] for r in rows} == {quiet_id: "failed", busy_id: "succeeded"}
    # the status narrows the newest runs: it does not dig out an older one that fits
    failed = asyncio.run(flows_routes.list_flow_runs(flow_id=None, latest=True, status=["failed"]))
    assert [r["flow_id"] for r in failed] == [quiet_id]
