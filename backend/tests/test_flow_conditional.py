"""Conditional edges, decision nodes and conditional cycles.

Three promises:

* an edge condition may be an arbitrary expression over earlier nodes'
  outputs (feature 1);
* a cycle is legal when it passes a conditional edge or a decision branch,
  and the engine walks it until the condition turns false — bounded by
  `max_iterations` (feature 2);
* a `decision` node picks a case by expression and routes its outgoing
  edges by label / `default` (feature 3).
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import Base
from app.flows import engine as engine_mod
from app.flows.engine import _cycle_groups, _cycle_ignore, _readiness
from app.flows.order import conditional_cycle_problems, decision_problems, max_iterations_problems
from app.flows.templates import build_context, validate_condition
from app.models import Flow, FlowRun, NodeRun


def states(**overrides):
    base = {key: {"status": "succeeded", "outputs": {}, "kind": "script",
                  "attempt": 1, "started_at": None, "finished_at": None}
            for key in overrides}
    for key, value in overrides.items():
        base[key].update(value)
    return base


# --------------------------------------------------------------------------- #
#  Validation: expressions, decisions, cycles
# --------------------------------------------------------------------------- #
def test_validate_condition_accepts_expressions_and_keywords():
    assert validate_condition("nodes.scan.output.critical > 0") == ""
    assert validate_condition("always") == ""
    assert validate_condition("") == ""


def test_validate_condition_rejects_dunder_and_broken_syntax():
    assert "__class__" in validate_condition("nodes.x.output.__class__")
    assert "invalid" in validate_condition("nodes.x.output ==")
    assert "__import__" in validate_condition("__import__('os')")


def _cycle_graph(last_condition):
    return {
        "nodes": [{"key": "fix", "kind": "script"}, {"key": "test", "kind": "script"}],
        "edges": [{"from": "fix", "to": "test"},
                  {"from": "test", "to": "fix", "condition": last_condition}],
    }


def test_an_unconditional_cycle_is_rejected_with_a_readable_message():
    problems = conditional_cycle_problems(_cycle_graph("always"))
    assert len(problems) == 1
    assert "conditional" in problems[0] and "fix" in problems[0]


def test_a_cycle_through_an_expression_edge_is_legal():
    graph = _cycle_graph("nodes.test.output.failed > 0")
    assert conditional_cycle_problems(graph) == []


def test_a_cycle_through_a_decision_branch_is_legal():
    graph = {
        "nodes": [{"key": "fix", "kind": "script"},
                  {"key": "gate", "kind": "decision",
                   "cases": [{"label": "again", "when": "nodes.fix.output.bad"}]}],
        "edges": [{"from": "fix", "to": "gate"},
                  {"from": "gate", "to": "fix", "condition": "again"}],
    }
    assert conditional_cycle_problems(graph) == []
    assert decision_problems(graph) == []


def test_decision_problems_catch_bad_labels_and_edges():
    graph = {
        "nodes": [{"key": "gate", "kind": "decision", "cases": [
            {"label": "always", "when": "true"},
            {"label": "loop", "when": "nodes.x.output.__class__"}]},
            {"key": "x", "kind": "script"}],
        "edges": [{"from": "gate", "to": "x", "condition": "nope"},
                  {"from": "x", "to": "gate", "condition": "default"}],
    }
    problems = decision_problems(graph)
    joined = " ".join(problems)
    assert "reserved" in joined          # label 'always'
    assert "nope" in joined              # edge condition is not a case label
    assert "'default' is only" in joined  # default from a non-decision node


def test_max_iterations_must_be_a_sane_integer():
    bad = {"nodes": [{"key": "a", "kind": "script", "max_iterations": 0},
                     {"key": "b", "kind": "script", "max_iterations": "many"},
                     {"key": "c", "kind": "script", "max_iterations": 101}],
           "edges": []}
    assert len(max_iterations_problems(bad)) == 3
    good = {"nodes": [{"key": "a", "kind": "script", "max_iterations": 10}], "edges": []}
    assert max_iterations_problems(good) == []


# --------------------------------------------------------------------------- #
#  Readiness: decision verdicts, expression edges, cycle entry
# --------------------------------------------------------------------------- #
def test_readiness_routes_by_decision_verdict():
    st = states(gate={"kind": "decision", "outputs": {"verdict": "loop"}})
    ctx = build_context({}, st, {})
    ready, skip, _ = _readiness([{"from": "gate", "to": "fix", "condition": "loop"}], st, ctx)
    assert (ready, skip) == (True, False)
    ready, skip, _ = _readiness([{"from": "gate", "to": "done", "condition": "default"}], st, ctx)
    assert (ready, skip) == (False, True)
    # no case matched -> verdict None -> the default edge is the taken one
    st = states(gate={"kind": "decision", "outputs": {"verdict": None}})
    ctx = build_context({}, st, {})
    ready, skip, _ = _readiness([{"from": "gate", "to": "done", "condition": "default"}], st, ctx)
    assert (ready, skip) == (True, False)


def test_readiness_evaluates_custom_expression_edges():
    st = states(a={"outputs": {"structured": {"count": 2}}})
    ctx = build_context({}, st, {})
    edge = [{"from": "a", "to": "b", "condition": "nodes.a.output.count >= 2"}]
    assert _readiness(edge, st, ctx)[:2] == (True, False)
    edge = [{"from": "a", "to": "b", "condition": "nodes.a.output.count > 5"}]
    assert _readiness(edge, st, ctx)[:2] == (False, True)


def test_cycle_entry_ignores_only_unrun_in_cycle_predecessors():
    nodes = {"boot": {"key": "boot", "kind": "script"},
             "inc": {"key": "inc", "kind": "script"},
             "gate": {"key": "gate", "kind": "decision"}}
    edges = [{"from": "boot", "to": "inc"}, {"from": "inc", "to": "gate"},
             {"from": "gate", "to": "inc", "condition": "again"}]
    groups = _cycle_groups(nodes, edges)
    st = states(boot={"status": "pending", "attempt": 0},
                inc={"status": "pending", "attempt": 0},
                gate={"status": "pending", "attempt": 0})
    order = list(nodes)
    # inc is entered from boot: the unrun gate predecessor must not hold it back
    assert _cycle_ignore("inc", [e for e in edges if e["to"] == "inc"], st, groups, order) \
        == frozenset({"gate"})
    # gate has no outside predecessor: it waits for inc as usual
    assert _cycle_ignore("gate", [e for e in edges if e["to"] == "gate"], st, groups, order) \
        == frozenset()


# --------------------------------------------------------------------------- #
#  End to end: the real scheduler, faked agent/script executions
# --------------------------------------------------------------------------- #
@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cond.db'}")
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


def _install_fakes(monkeypatch, outputs_by_key):
    """Every agent/script execution succeeds with `outputs_by_key[key](n)`."""
    calls: dict[str, int] = {}

    async def fake(node):
        calls[node["key"]] = calls.get(node["key"], 0) + 1
        outputs = outputs_by_key[node["key"]](calls[node["key"]])
        await engine_mod.supervisor._set_node(
            node["_node_run_id"], node["_flow_run_id"], "succeeded", outputs=outputs)

    monkeypatch.setattr(engine_mod.supervisor, "_run_agent_node", fake)
    monkeypatch.setattr(engine_mod.supervisor, "_run_script_node", fake)
    return calls


async def _seed(factory, graph):
    async with factory() as db:
        flow = Flow(name="f", graph=graph)
        db.add(flow)
        await db.flush()
        run = FlowRun(flow_id=flow.id, status="pending", inputs={}, context={})
        db.add(run)
        await db.flush()
        run_id = run.id
        await db.commit()
    return run_id


async def _rows(factory, run_id):
    async with factory() as db:
        rows = (await db.execute(sa.select(NodeRun).where(
            NodeRun.flow_run_id == run_id))).scalars().all()
        run = await db.get(FlowRun, run_id)
        return ({r.node_key: r for r in rows}, run.status)


def _run_graph(factory, graph, monkeypatch, outputs_by_key):
    calls = _install_fakes(monkeypatch, outputs_by_key)
    run_id = asyncio.run(_seed(factory, graph))

    async def go():
        await asyncio.wait_for(engine_mod.supervisor._run(run_id), timeout=60)

    asyncio.run(go())
    rows, run_status = asyncio.run(_rows(factory, run_id))
    return rows, run_status, calls


def test_decision_routes_by_the_previous_output(temp_db, monkeypatch):
    graph = {
        "nodes": [
            {"key": "scan", "kind": "script"},
            {"key": "gate", "kind": "decision", "cases": [
                {"label": "clean", "when": "nodes.scan.output.critical == 0"},
                {"label": "fix", "when": "nodes.scan.output.critical > 0"}]},
            {"key": "report", "kind": "script"},
            {"key": "fix_it", "kind": "script"},
        ],
        "edges": [
            {"from": "scan", "to": "gate"},
            {"from": "gate", "to": "report", "condition": "clean"},
            {"from": "gate", "to": "fix_it", "condition": "fix"},
        ],
    }
    rows, run_status, _ = _run_graph(temp_db, graph, monkeypatch, {
        "scan": lambda n: {"structured": {"critical": 2}},
        "report": lambda n: {}, "fix_it": lambda n: {},
    })
    assert run_status == "succeeded"
    assert rows["gate"].outputs["verdict"] == "fix"
    assert rows["fix_it"].status == "succeeded"
    assert rows["report"].status == "skipped"


def test_decision_without_a_match_and_without_default_succeeds(temp_db, monkeypatch):
    graph = {
        "nodes": [
            {"key": "scan", "kind": "script"},
            {"key": "gate", "kind": "decision", "cases": [
                {"label": "clean", "when": "nodes.scan.output.critical == 0"}]},
            {"key": "report", "kind": "script"},
        ],
        "edges": [
            {"from": "scan", "to": "gate"},
            {"from": "gate", "to": "report", "condition": "clean"},
        ],
    }
    rows, run_status, _ = _run_graph(temp_db, graph, monkeypatch, {
        "scan": lambda n: {"structured": {"critical": 3}}, "report": lambda n: {},
    })
    assert run_status == "succeeded"
    assert rows["gate"].status == "succeeded"
    assert rows["gate"].outputs["verdict"] is None
    assert rows["report"].status == "skipped"


def _loop_graph(when, max_iterations=10):
    return {
        "nodes": [
            {"key": "boot", "kind": "script"},
            {"key": "inc", "kind": "script", "max_iterations": max_iterations},
            {"key": "gate", "kind": "decision",
             "cases": [{"label": "again", "when": when}]},
            {"key": "finish", "kind": "script"},
        ],
        "edges": [
            {"from": "boot", "to": "inc"},
            {"from": "inc", "to": "gate"},
            {"from": "gate", "to": "inc", "condition": "again"},
            {"from": "gate", "to": "finish", "condition": "default"},
        ],
    }


def test_conditional_loop_runs_until_the_condition_turns_false(temp_db, monkeypatch):
    graph = _loop_graph("nodes.inc.output.count < 3")
    rows, run_status, calls = _run_graph(temp_db, graph, monkeypatch, {
        "boot": lambda n: {}, "inc": lambda n: {"structured": {"count": n}},
        "finish": lambda n: {},
    })
    assert run_status == "succeeded"
    assert calls["inc"] == 3 and rows["inc"].attempt == 3
    assert rows["gate"].attempt == 3
    assert rows["gate"].outputs["verdict"] is None
    assert rows["finish"].status == "succeeded"


def test_a_loop_that_never_converges_stops_at_max_iterations(temp_db, monkeypatch):
    graph = _loop_graph("nodes.inc.output.count >= 1", max_iterations=3)
    rows, run_status, calls = _run_graph(temp_db, graph, monkeypatch, {
        "boot": lambda n: {}, "inc": lambda n: {"structured": {"count": n}},
        "finish": lambda n: {},
    })
    assert run_status == "failed"
    assert calls["inc"] == 3 and rows["inc"].attempt == 3
    assert rows["inc"].status == "failed"
    assert "max_iterations" in rows["inc"].error


# --------------------------------------------------------------------------- #
#  Regression: the double `finished_at` write must not restart a linear graph
# --------------------------------------------------------------------------- #
def test_set_node_keeps_first_finished_at(temp_db, monkeypatch):
    from datetime import datetime, timezone

    async def seed():
        async with temp_db() as db:
            flow = Flow(name="f", graph={"nodes": [], "edges": []})
            db.add(flow)
            await db.flush()
            run = FlowRun(flow_id=flow.id, status="running", inputs={}, context={})
            db.add(run)
            await db.flush()
            first = datetime(2026, 12, 27, 11, 41, 15, tzinfo=timezone.utc)
            row = NodeRun(flow_run_id=run.id, node_key="a", kind="agent",
                          status="running", attempt=1, finished_at=first)
            db.add(row)
            await db.commit()
            return run.id, row.id

    run_id, node_run_id = asyncio.run(seed())

    async def second_write():
        await engine_mod.supervisor._set_node(
            node_run_id, run_id, "failed", error="turn: failed")

    asyncio.run(second_write())

    async def read():
        async with temp_db() as db:
            return await db.get(NodeRun, node_run_id)

    row = asyncio.run(read())
    assert row.status == "failed" and row.error == "turn: failed"
    # SQLite returns naive datetimes; the wall-clock value is what must survive.
    assert row.finished_at.replace(tzinfo=None) == datetime(2026, 12, 27, 11, 41, 15)


def test_linear_graph_is_not_reset_by_newer_predecessor(temp_db, monkeypatch):
    from datetime import datetime, timedelta, timezone

    graph = {
        "nodes": [{"key": "a", "kind": "script"}, {"key": "b", "kind": "script"}],
        "edges": [{"from": "a", "to": "b"}],
    }
    run_id = asyncio.run(_seed(temp_db, graph))
    base = datetime(2026, 12, 27, 11, 41, 15, tzinfo=timezone.utc)
    nodes = {n["key"]: n for n in graph["nodes"]}
    states = {
        "a": {"status": "succeeded", "outputs": {}, "kind": "script", "attempt": 1,
              "node_run_id": "a", "started_at": base, "finished_at": base + timedelta(seconds=1)},
        # b started before a's second `finished_at` write — the race that used
        # to reset b into `pending` and loop the whole run.
        "b": {"status": "succeeded", "outputs": {}, "kind": "script", "attempt": 1,
              "node_run_id": "b", "started_at": base + timedelta(milliseconds=500),
              "finished_at": base + timedelta(seconds=2)},
    }
    changed = asyncio.run(engine_mod.supervisor._apply_loop_demands(
        run_id, nodes, graph["edges"], states))
    assert changed is False
