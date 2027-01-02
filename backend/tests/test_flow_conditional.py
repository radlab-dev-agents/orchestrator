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

from datetime import UTC

from app.db import Base
from app.flows import engine as engine_mod
from app.flows.engine import _cycle_entries, _cycle_groups, _cycle_ignore, _readiness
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
    entries = _cycle_entries(nodes, edges, _cycle_groups(nodes, edges))
    st = states(boot={"status": "pending", "attempt": 0},
                inc={"status": "pending", "attempt": 0},
                gate={"status": "pending", "attempt": 0})
    # inc is entered from boot: the unrun gate predecessor must not hold it back
    assert _cycle_ignore("inc", st, entries) == frozenset({"gate"})
    # gate has no outside predecessor: it waits for inc as usual
    assert _cycle_ignore("gate", st, entries) == frozenset()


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
    from datetime import datetime

    async def seed():
        async with temp_db() as db:
            flow = Flow(name="f", graph={"nodes": [], "edges": []})
            db.add(flow)
            await db.flush()
            run = FlowRun(flow_id=flow.id, status="running", inputs={}, context={})
            db.add(run)
            await db.flush()
            first = datetime(2026, 12, 27, 11, 41, 15, tzinfo=UTC)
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
    from datetime import datetime, timedelta

    graph = {
        "nodes": [{"key": "a", "kind": "script"}, {"key": "b", "kind": "script"}],
        "edges": [{"from": "a", "to": "b"}],
    }
    run_id = asyncio.run(_seed(temp_db, graph))
    base = datetime(2026, 12, 27, 11, 41, 15, tzinfo=UTC)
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


# --------------------------------------------------------------------------- #
#  Regression: a run that went well must not go around once more
# --------------------------------------------------------------------------- #
def _review_graph(back):
    """Two checks at once, a verdict, a repair that leads back, and work after the loop."""
    return {
        "nodes": [*({"key": key, "kind": "script"} for key in
                    ("build", "tests", "review", "fix", "polish", "docs", "report")),
                  {"key": "gate", "kind": "decision",
                   "cases": [{"label": "ok", "when": "nodes.review.output.ok"}]}],
        "edges": [
            {"from": "build", "to": "tests"}, {"from": "build", "to": "review"},
            {"from": "tests", "to": "gate"}, {"from": "review", "to": "gate"},
            {"from": "gate", "to": "fix", "condition": "default"},
            {"from": "fix", "to": "polish", "condition": "on_success"},
            {"from": "polish", "to": "tests", "condition": back},
            {"from": "polish", "to": "review", "condition": back},
            {"from": "gate", "to": "docs", "condition": "ok"},
            {"from": "docs", "to": "report", "condition": "on_success"},
        ],
    }


@pytest.mark.parametrize(("back", "rounds"), [
    ("always", 1), ("on_success", 1), ("nodes.gate.output.verdict != 'x'", 1),
    ("always", 3), ("on_success", 2)])
def test_a_loop_goes_around_only_as_often_as_asked(temp_db, monkeypatch, back, rounds):
    """A repair that was skipped is not a repair: the checks before it must not run again."""
    rows, status, calls = _run_graph(temp_db, _review_graph(back), monkeypatch, {
        **{key: lambda n: {} for key in ("build", "tests", "fix", "polish", "docs", "report")},
        "review": lambda n: {"structured": {"ok": n >= rounds}}})
    assert status == "succeeded"
    repairs = {"fix": rounds - 1, "polish": rounds - 1} if rounds > 1 else {}
    assert calls == {"build": 1, "tests": rounds, "review": rounds, "docs": 1, "report": 1,
                     **repairs}
    assert rows["gate"].attempt == rounds
    assert rows["fix"].status == ("succeeded" if repairs else "skipped")


def _demanded(temp_db, graph, stamps):
    """Which settled steps the engine sends around again; stamps: key -> (start, end, attempt)."""
    from datetime import UTC, datetime, timedelta

    from app.flows.engine import FlowSupervisor, _state

    at = datetime(2026, 1, 1, tzinfo=UTC)

    async def scenario():
        flow_run_id = await _seed(temp_db, graph)
        async with temp_db() as s:
            for key, (start, end, attempt) in stamps.items():
                s.add(NodeRun(flow_run_id=flow_run_id, node_key=key, kind="script",
                              status="succeeded", attempt=attempt,
                              started_at=at + timedelta(seconds=start),
                              finished_at=at + timedelta(seconds=end)))
            await s.commit()
            states = {r.node_key: _state(r)
                      for r in (await s.execute(sa.select(NodeRun))).scalars()}
        await FlowSupervisor()._apply_loop_demands(
            flow_run_id, {n["key"]: n for n in graph["nodes"]}, graph["edges"], states)
        return {k for k, r in (await _rows(temp_db, flow_run_id))[0].items()
                if r.status == "pending"}

    return asyncio.run(scenario())


def test_a_lost_race_after_a_loop_is_not_another_round(temp_db):
    graph = {"nodes": [{"key": k, "kind": "script"} for k in ("a", "b", "slow")]
             + [{"key": "first", "kind": "script", "join": "any"}],
             "edges": [{"from": "a", "to": "b"},
                       {"from": "b", "to": "a", "condition": "on_failure"},
                       {"from": "b", "to": "first"}, {"from": "b", "to": "slow"},
                       {"from": "slow", "to": "first"}]}
    done = {"a": (0, 1, 1), "b": (2, 3, 1), "first": (4, 5, 1)}
    assert _demanded(temp_db, graph, {**done, "slow": (6, 9, 1)}) == set()


def test_a_step_started_again_after_the_race_is_another_round(temp_db):
    graph = {"nodes": [{"key": k, "kind": "script"} for k in ("a", "b")]
             + [{"key": "first", "kind": "script", "join": "any"}],
             "edges": [{"from": "a", "to": "b"},
                       {"from": "b", "to": "a", "condition": "on_failure"},
                       {"from": "b", "to": "first"}]}
    assert _demanded(temp_db, graph, {
        "a": (6, 7, 2), "b": (8, 9, 2), "first": (4, 5, 1)}) == {"first"}


@pytest.mark.parametrize("order", [("plan", "impl", "review"), ("review", "impl", "plan")])
def test_a_step_with_an_arrow_from_outside_still_waits_inside_the_loop(
        temp_db, monkeypatch, order):
    """`review` reads the plan too; that must not let it start before the work it reviews."""
    seen = []
    graph = {"nodes": [*({"key": k, "kind": "script"} for k in order),
                       {"key": "gate", "kind": "decision",
                        "cases": [{"label": "ok", "when": "nodes.review.output.ok"}]}],
             "edges": [{"from": "plan", "to": "impl"}, {"from": "plan", "to": "review"},
                       {"from": "impl", "to": "review"}, {"from": "review", "to": "gate"},
                       {"from": "gate", "to": "impl", "condition": "default"}]}

    def step(key):
        return lambda n: seen.append(key) or {}

    _, status, _ = _run_graph(temp_db, graph, monkeypatch, {
        "plan": step("plan"), "impl": step("impl"),
        "review": lambda n: seen.append("review") or {"structured": {"ok": n >= 2}}})
    assert status == "succeeded"
    assert seen == ["plan", "impl", "review", "impl", "review"]


def test_a_loop_entered_in_the_middle_does_not_wait_for_itself():
    """Every order of steps gets into the loop: nobody waits in a circle."""
    from itertools import permutations

    edges = [{"from": "out", "to": "a"}, {"from": "out", "to": "d"}, {"from": "a", "to": "b"},
             {"from": "c", "to": "b"}, {"from": "b", "to": "c"}, {"from": "d", "to": "c"},
             {"from": "c", "to": "a", "condition": "on_failure"},
             {"from": "c", "to": "d", "condition": "on_failure"}]
    for order in permutations("abcd"):
        nodes = {k: {"key": k, "kind": "script"} for k in ("out", *order)}
        entries = _cycle_entries(nodes, edges, _cycle_groups(nodes, edges))
        went = {"out"}
        while ready := [k for k in order if k not in went and all(
                e["from"] in went or e["from"] in entries.get(k, ())
                for e in edges if e["to"] == k)]:
            went.update(ready)
        assert went == set(nodes), order


# --------------------------------------------------------------------------- #
#  Regression: nothing leads out of a step that never ran
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("condition", ["always", "", "on_success", "on_failure",
                                       "nodes.a.status != 'x'"])
def test_no_edge_out_of_a_skipped_step_is_taken(condition):
    st = states(a={"status": "skipped"})
    edge = [{"from": "a", "to": "b", "condition": condition}]
    assert _readiness(edge, st, build_context({}, st, {})) == (False, True, "")


@pytest.mark.parametrize("status", ["skipped", "failed"])
def test_default_is_not_taken_from_a_decision_that_did_not_decide(status):
    st = states(gate={"kind": "decision", "status": status})
    edge = [{"from": "gate", "to": "fix", "condition": "default"}]
    assert _readiness(edge, st, build_context({}, st, {})) == (False, True, "")


@pytest.mark.parametrize("out_of_verify", ["always", "on_success"])
def test_a_failed_check_repairs_only_its_own_loop_and_then_goes_on(
        temp_db, monkeypatch, out_of_verify):
    """The second loop is passed over while the first one repairs, then runs as usual."""
    seen = []

    async def fake(node):
        key = node["key"]
        seen.append(key)
        status = "failed" if key == "tests" and seen.count(key) == 1 else "succeeded"
        await engine_mod.supervisor._set_node(
            node["_node_run_id"], node["_flow_run_id"], status,
            outputs={"structured": {"issues": []}})

    monkeypatch.setattr(engine_mod.supervisor, "_run_script_node", fake)
    graph = {
        "nodes": [*({"key": k, "kind": "script"} for k in
                    ("tests", "fix_tests", "verify", "fix_rest", "full", "commit")),
                  {"key": "gate", "kind": "decision",
                   "cases": [{"label": "clean", "when": "len(nodes.verify.output.issues) == 0"}]}],
        "edges": [{"from": a, "to": b, "condition": c} for a, b, c in (
            ("tests", "fix_tests", "on_failure"), ("fix_tests", "tests", "on_success"),
            ("tests", "verify", "on_success"), ("tests", "full", "on_success"),
            ("verify", "gate", out_of_verify), ("gate", "fix_rest", "default"),
            ("full", "fix_rest", "on_failure"), ("fix_rest", "verify", "on_success"),
            ("fix_rest", "full", "on_success"), ("gate", "commit", "clean"),
            ("full", "commit", "on_success"))]}
    run_id = asyncio.run(_seed(temp_db, graph))

    async def go():
        await asyncio.wait_for(engine_mod.supervisor._run(run_id), timeout=60)

    asyncio.run(go())
    rows, status = asyncio.run(_rows(temp_db, run_id))
    assert status == "succeeded"
    assert seen[:3] == ["tests", "fix_tests", "tests"]
    assert sorted(seen[3:5]) == ["full", "verify"]
    assert seen[5:] == ["commit"]
    assert rows["fix_rest"].status == "skipped"


# --------------------------------------------------------------------------- #
#  Regression: what comes after a loop waits until the loop is over
# --------------------------------------------------------------------------- #
def _timed_run(temp_db, monkeypatch, graph, *, bad=None, slow=None):
    """Run the graph; `bad`: key -> how many first rounds say {"ok": False}, `slow`: key -> s.

    Returns (rows, run status, log of ("start" | "end", key))."""
    log, rounds = [], {}

    async def fake(node):
        key = node["key"]
        rounds[key] = rounds.get(key, 0) + 1
        log.append(("start", key))
        await asyncio.sleep((slow or {}).get(key, 0))
        log.append(("end", key))
        await engine_mod.supervisor._set_node(
            node["_node_run_id"], node["_flow_run_id"], "succeeded",
            outputs={"structured": {"ok": rounds[key] > (bad or {}).get(key, 0)}})

    monkeypatch.setattr(engine_mod.supervisor, "_run_script_node", fake)
    run_id = asyncio.run(_seed(temp_db, graph))

    async def go():
        await asyncio.wait_for(engine_mod.supervisor._run(run_id), timeout=60)

    asyncio.run(go())
    rows, status = asyncio.run(_rows(temp_db, run_id))
    return rows, status, log


def _epics_graph(last_edge="default"):
    """Two parts side by side, each checked and repaired in a loop, then one step for both."""
    nodes, edges = [{"key": "plan", "kind": "script"}], []
    for name in ("a", "b"):
        nodes += [{"key": f"{name}_{step}", "kind": "script"}
                  for step in ("impl", "verify", "fix", "commit")]
        nodes.append({"key": f"{name}_gate", "kind": "decision", "cases": [
            {"label": "pass", "when": f"nodes.{name}_verify.output.ok"},
            {"label": "fail", "when": f"not nodes.{name}_verify.output.ok"}]})
        edges += [{"from": f"{name}_{x}" if x != "plan" else x, "to": f"{name}_{y}",
                   "condition": c} for x, y, c in (
            ("plan", "impl", "always"), ("impl", "verify", "always"),
            ("verify", "gate", "always"), ("gate", "commit", "pass"), ("gate", "fix", "fail"),
            ("gate", "commit", last_edge), ("fix", "verify", "always"))]
        edges.append({"from": f"{name}_commit", "to": "join", "condition": "always"})
    nodes += [{"key": "join", "kind": "script"}, {"key": "after", "kind": "script"}]
    edges.append({"from": "join", "to": "after"})
    return {"nodes": nodes, "edges": edges}


def test_the_step_after_two_branches_waits_for_the_repair_in_one_of_them(temp_db, monkeypatch):
    """The gate said "fail", so the commit was passed over and the join started without it."""
    rows, status, log = _timed_run(temp_db, monkeypatch, _epics_graph(), bad={"a_verify": 2})
    assert status == "succeeded"
    started = [key for what, key in log if what == "start"]
    assert started.count("a_verify") == 3 and started.count("a_fix") == 2
    assert [started.count(k) for k in ("a_commit", "b_commit", "join", "after")] == [1, 1, 1, 1]
    assert started[-3:] == ["a_commit", "join", "after"]
    assert rows["b_fix"].status == "skipped"


def test_a_loop_goes_around_while_another_branch_still_works(temp_db, monkeypatch):
    rows, status, log = _timed_run(temp_db, monkeypatch, _epics_graph(),
                                   bad={"a_verify": 1}, slow={"b_impl": 6})
    assert status == "succeeded"
    assert rows["a_verify"].attempt == 2
    last_check = max(i for i, entry in enumerate(log) if entry == ("end", "a_verify"))
    assert last_check < log.index(("end", "b_impl"))


def test_a_loop_goes_around_while_a_human_is_asked_elsewhere(temp_db, monkeypatch):
    graph = _epics_graph()
    for node in graph["nodes"]:
        if node["key"] == "b_impl":
            node["kind"] = "approval"

    async def nobody(*_args, **_how):
        return None

    async def fake(node):
        seen.append(node["key"])
        await engine_mod.supervisor._set_node(
            node["_node_run_id"], node["_flow_run_id"], "succeeded",
            outputs={"structured": {"ok": seen.count("a_verify") > 1}})

    seen = []
    monkeypatch.setattr(engine_mod.supervisor, "_ask_human", nobody)
    monkeypatch.setattr(engine_mod.supervisor, "_run_script_node", fake)
    run_id = asyncio.run(_seed(temp_db, graph))

    async def go():
        task = asyncio.create_task(engine_mod.supervisor._run(run_id))
        for _ in range(200):
            await asyncio.sleep(0.1)
            if "a_commit" in seen:
                break
        await asyncio.sleep(1.5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    rows, _ = asyncio.run(_rows(temp_db, run_id))
    assert seen.count("a_verify") == 2 and seen.count("a_commit") == 1
    assert rows["b_impl"].status == "waiting" and "join" not in seen


def test_a_loop_that_gives_up_lets_the_run_end(temp_db, monkeypatch):
    graph = _epics_graph()
    for node in graph["nodes"]:
        if node["key"] == "a_verify":
            node["max_iterations"] = 2
    rows, status, _ = _timed_run(temp_db, monkeypatch, graph, bad={"a_verify": 9})
    assert status == "failed"
    assert "max_iterations" in rows["a_verify"].error
    assert rows["a_commit"].status == "skipped"


def test_a_step_fed_from_inside_a_loop_runs_once_when_the_loop_is_over(temp_db, monkeypatch):
    graph = {"nodes": [*({"key": k, "kind": "script"} for k in ("impl", "check", "docs")),
                       {"key": "gate", "kind": "decision",
                        "cases": [{"label": "ok", "when": "nodes.check.output.ok"}]}],
             "edges": [{"from": "impl", "to": "check"}, {"from": "check", "to": "gate"},
                       {"from": "gate", "to": "impl", "condition": "default"},
                       {"from": "impl", "to": "docs"}]}
    _, status, log = _timed_run(temp_db, monkeypatch, graph, bad={"check": 1})
    assert status == "succeeded"
    assert [k for what, k in log if what == "start"] == ["impl", "check", "impl", "check", "docs"]


def test_join_any_does_not_take_the_word_of_an_unfinished_round():
    edges = [{"from": "a", "to": "x"}, {"from": "b", "to": "x"}]
    st = states(a={}, b={"status": "running"})
    context = build_context({}, st, {})
    assert _readiness(edges, st, context, "any") == (True, False, "")
    assert _readiness(edges, st, context, "any", frozenset(), frozenset("a")) == (False, False, "")
