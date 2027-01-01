"""Sub-flow nodes and fan-out over a list (D3).

The flows run for real against a throwaway database: a `script` node (no
agents, no CLI) proves the parent waits for the child, the fan-out proves one
child per item, and the rest pins the guards — validation refuses recursion,
the cancel tree takes descendants down, the depth counter walks the parent
chain.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import realtime
from app.api.routes import flows as flows_routes
from app.config import settings
from app.db import Base
from app.flows import engine as engine_mod
from app.flows.engine import FlowSupervisor
from app.models import Flow, FlowRun, NodeRun, Project, utcnow
from app.services import triggers as triggers_svc


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'subflow.db'}")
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
    for module in (engine_mod, flows_routes, triggers_svc):
        monkeypatch.setattr(module, "session_scope", scope)
    monkeypatch.setattr(realtime.bus, "publish",
                        lambda *a, **k: asyncio.sleep(0))

    data = tmp_path / "data"
    for sub in ("", "worktrees", "logs", "artifacts"):
        (data / sub).mkdir(parents=True, exist_ok=True)
    previous = settings.data_dir
    object.__setattr__(settings, "data_dir", data)
    yield factory
    object.__setattr__(settings, "data_dir", previous)
    asyncio.run(engine.dispose())


def _flow(factory, name: str, nodes: list[dict], edges: list[dict] | None = None,
          inputs: dict | None = None) -> str:
    async def scenario():
        async with factory() as s:
            existing = (await s.execute(
                sa.select(Project).order_by(Project.created_at).limit(1))
                ).scalars().first()
            if existing is None:
                existing = Project(name="Default", root_path="/tmp/orch-subflow")
                s.add(existing)
                await s.flush()
            flow = Flow(name=name, project_id=existing.id,
                        graph={"nodes": nodes, "edges": edges or []})
            s.add(flow)
            await s.flush()
            await s.commit()
            return flow.id
    return asyncio.run(scenario())


def _run_flow(factory, flow_id: str, inputs: dict | None = None,
              timeout: float = 60.0) -> tuple[str, dict, list]:
    """Creates a run, drives it with a fresh supervisor, waits for the end.

    Launch and wait share ONE event loop on purpose: the supervisor is an
    asyncio task, and a loop that closed between the two would throw it away.
    """

    async def scenario():
        async with factory() as s:
            run = FlowRun(flow_id=flow_id, status="pending",
                          inputs=inputs or {}, context={"isolate": False})
            s.add(run)
            await s.flush()
            await s.commit()
            run_id = run.id
        supervisor = FlowSupervisor()
        supervisor.launch(run_id)
        waited = 0.0
        while waited < timeout:
            async with factory() as s:
                run = await s.get(FlowRun, run_id)
                if run is not None and run.status not in ("pending", "running"):
                    break
            await asyncio.sleep(0.1)
            waited += 0.1
        else:
            # Say which step is stuck: waiting for a run that never ends hangs the suite.
            await supervisor.stop()
            async with factory() as s:
                rows = (await s.execute(sa.select(NodeRun))).scalars().all()
            pytest.fail(f"the flow did not end in {timeout:.0f} s: "
                        + ", ".join(f"{r.node_key}={r.status}" for r in rows))
        # let _finish do its bookkeeping (diff, triggers) before the loop goes
        await asyncio.gather(*supervisor._tasks.values(), return_exceptions=True)
        async with factory() as s:
            run = await s.get(FlowRun, run_id)
            rows = (await s.execute(sa.select(NodeRun).where(
                NodeRun.flow_run_id == run_id))).scalars().all()
            children = list((await s.execute(sa.select(FlowRun).where(
                FlowRun.parent_run_id == run_id).order_by(
                FlowRun.created_at))).scalars().all())
        states = {r.node_key: {"status": r.status, "outputs": r.outputs or {},
                               "error": r.error} for r in rows}
        return (run.status if run else "missing"), states, children

    return asyncio.run(scenario())


CHILD_GRAPH = {"nodes": [{"key": "s", "kind": "script",
                          "command": "echo child-done"}],
               "edges": []}


def _node_states(factory, run_id: str) -> dict:
    async def scenario():
        async with factory() as s:
            rows = (await s.execute(sa.select(NodeRun).where(
                NodeRun.flow_run_id == run_id))).scalars().all()
            return {r.node_key: {"status": r.status, "outputs": r.outputs or {},
                                "error": r.error} for r in rows}
    return asyncio.run(scenario())


# --------------------------------------------------------------------------- #
#  A sub-flow node runs another flow and waits for it
# --------------------------------------------------------------------------- #
def test_subflow_node_runs_the_child_flow_and_waits(db):
    child_id = _flow(db, "child", CHILD_GRAPH["nodes"])
    parent_id = _flow(db, "parent",
                      [{"key": "call", "kind": "subflow", "flow_id": child_id}])
    status, states, children = _run_flow(db, parent_id)

    assert status == "succeeded"
    assert states["call"]["status"] == "succeeded"
    child_run_id = states["call"]["outputs"].get("child_run_id")
    assert child_run_id, "the node must record which child run it waited for"

    assert len(children) == 1
    assert children[0].id == child_run_id
    assert children[0].status == "succeeded"
    assert children[0].parent_node_id == "call"
    # the child actually ran its script
    child_states = _node_states(db, child_run_id)
    assert child_states["s"]["status"] == "succeeded"
    assert "child-done" in (child_states["s"]["outputs"].get("text") or "")


def test_subflow_inputs_reach_the_child(db):
    child_id = _flow(db, "child",
                     [{"key": "s", "kind": "script",
                       "command": "echo got-{{ inputs.order_id }}"}])
    parent_id = _flow(db, "parent",
                      [{"key": "call", "kind": "subflow", "flow_id": child_id,
                        "inputs": {"order_id": "{{ inputs.oid }}"}}])
    status, _states, children = _run_flow(db, parent_id, inputs={"oid": "42"})

    assert status == "succeeded"
    # the parent's template was rendered before the child saw it (inline
    # script commands are literal by design — the inputs are the contract)
    assert children[0].inputs == {"order_id": "42"}
    child_states = _node_states(db, children[0].id)
    assert child_states["s"]["status"] == "succeeded"


def test_a_missing_subflow_target_fails_the_node(db):
    parent_id = _flow(db, "parent",
                      [{"key": "call", "kind": "subflow",
                        "flow_id": "does-not-exist"}])
    status, states, _children = _run_flow(db, parent_id)
    assert status == "failed"
    assert states["call"]["status"] == "failed"
    assert "does not exist" in states["call"]["error"]


# --------------------------------------------------------------------------- #
#  Fan-out: one child per item
# --------------------------------------------------------------------------- #
def test_foreach_runs_one_child_per_item(db):
    child_id = _flow(db, "child",
                     [{"key": "s", "kind": "script",
                       "command": "echo tag-{{ inputs.tag }}"}])
    parent_id = _flow(db, "parent",
                      [{"key": "each", "kind": "foreach", "flow_id": child_id,
                        "items": "{{ inputs.orders }}",
                        "inputs": {"tag": "{{ item }}"},
                        "max_parallel": 2}])
    status, states, children = _run_flow(db, parent_id,
                                         inputs={"orders": ["red", "green"]})

    assert status == "succeeded"
    assert states["each"]["status"] == "succeeded"
    structured = states["each"]["outputs"].get("structured") or {}
    assert structured["count"] == 2
    assert structured["ok"] is True
    assert sorted(r["index"] for r in structured["results"]) == [0, 1]
    assert all(r["status"] == "succeeded" for r in structured["results"])

    assert len(children) == 2
    # each child got its own item rendered into inputs (inline script commands
    # are literal — the inputs are the contract between fan-out and child)
    tags = sorted(c.inputs.get("tag") for c in children)
    assert tags == ["green", "red"]
    for child in children:
        assert child.status == "succeeded"
        child_states = _node_states(db, child.id)
        assert child_states["s"]["status"] == "succeeded"


def test_foreach_starts_nothing_for_a_list_that_is_too_long(db):
    child_id = _flow(db, "child", CHILD_GRAPH["nodes"])
    for most, orders, fits in ((None, 101, False), (2, 3, False), (2, 2, True)):
        node = {"key": "each", "kind": "foreach", "flow_id": child_id,
                "items": "{{ inputs.orders }}", "inputs": {}, "max_parallel": 2}
        if most:
            node["max_items"] = most
        status, states, children = _run_flow(db, _flow(db, "parent", [node]),
                                             inputs={"orders": list(range(orders))})
        assert (status == "succeeded") is fits
        assert len(children) == (orders if fits else 0)
        if not fits:
            assert f"has {orders} items" in states["each"]["error"]


def test_foreach_with_a_broken_items_expression_fails_the_node(db):
    child_id = _flow(db, "child", CHILD_GRAPH["nodes"])
    parent_id = _flow(db, "parent",
                      [{"key": "each", "kind": "foreach", "flow_id": child_id,
                        "items": "not-a-list", "inputs": {}}])
    status, states, _children = _run_flow(db, parent_id)
    assert status == "failed"
    assert states["each"]["status"] == "failed"


# --------------------------------------------------------------------------- #
#  Validation
# --------------------------------------------------------------------------- #
def _problems(flow_id: str) -> list[str]:
    result = asyncio.run(flows_routes.validate_flow(flow_id))
    assert isinstance(result, dict)
    return result["problems"]


def test_validate_flow_rejects_broken_subflow_and_foreach(db):
    self_id = _flow(db, "self", [{"key": "a", "kind": "subflow",
                                  "flow_id": ""}])
    assert any("no sub-flow selected" in p for p in _problems(self_id))

    a_id = _flow(db, "a", [{"key": "a", "kind": "subflow", "flow_id": ""}])
    # point it at itself
    async def make_self():
        async with db() as s:
            flow = await s.get(Flow, a_id)
            flow.graph = {"nodes": [{"key": "a", "kind": "subflow",
                                     "flow_id": a_id}], "edges": []}
            await s.commit()
    asyncio.run(make_self())
    assert any("itself" in p for p in _problems(a_id))

    missing = _flow(db, "m", [{"key": "a", "kind": "subflow",
                              "flow_id": "nope"}])
    assert any("does not exist" in p for p in _problems(missing))


def test_validate_flow_rejects_recursion_between_flows(db):
    a_id = _flow(db, "rec-a", [{"key": "go", "kind": "subflow",
                                "flow_id": ""}])
    b_id = _flow(db, "rec-b", [{"key": "go", "kind": "subflow",
                                "flow_id": a_id}])

    async def point_a_at_b():
        async with db() as s:
            flow = await s.get(Flow, a_id)
            flow.graph = {"nodes": [{"key": "go", "kind": "subflow",
                                     "flow_id": b_id}], "edges": []}
            await s.commit()
    asyncio.run(point_a_at_b())
    assert any("recursion" in p for p in _problems(a_id))
    # b is fine on its own? no — b leads to a which leads to b: also recursion
    assert any("recursion" in p for p in _problems(b_id))


def test_validate_flow_checks_foreach_items_and_bounds(db):
    flow_id = _flow(db, "fe", [
        {"key": "bad", "kind": "foreach", "flow_id": "x",
         "items": "{{ oops", "inputs": {}, "max_parallel": 99},
        {"key": "np", "kind": "foreach", "flow_id": "x",
         "items": "[1, 2]", "inputs": "nope", "max_parallel": 1},
    ])
    problems = _problems(flow_id)
    assert any("items expression" in p for p in problems)
    assert any("max_parallel" in p for p in problems)
    assert any("mapping" in p for p in problems)


# --------------------------------------------------------------------------- #
#  Guards: cancel tree, depth
# --------------------------------------------------------------------------- #
def test_cancel_tree_takes_the_whole_descendant_line_down(db):
    async def scenario():
        async with db() as s:
            # the cancel route has already marked the top run — the engine's
            # loop then walks the children (this is the sequence in production)
            top = FlowRun(flow_id="f", status="cancelled",
                          finished_at=utcnow())
            s.add(top)
            await s.flush()
            mid = FlowRun(flow_id="f", status="running", parent_run_id=top.id,
                          parent_node_id="call")
            s.add(mid)
            await s.flush()
            leaf = FlowRun(flow_id="f", status="running", parent_run_id=mid.id,
                           parent_node_id="call")
            s.add(leaf)
            await s.flush()
            await s.commit()
            return top.id, mid.id, leaf.id
    top_id, mid_id, leaf_id = asyncio.run(scenario())

    supervisor = FlowSupervisor()
    asyncio.run(supervisor._cancel_tree(top_id))

    async def statuses():
        async with db() as s:
            rows = [await s.get(FlowRun, i) for i in (top_id, mid_id, leaf_id)]
            return [r.status for r in rows]
    assert asyncio.run(statuses()) == ["cancelled", "cancelled", "cancelled"]


def test_cancel_tree_is_a_noop_during_shutdown(db):
    async def scenario():
        async with db() as s:
            top = FlowRun(flow_id="f", status="running")
            s.add(top)
            await s.flush()
            child = FlowRun(flow_id="f", status="running", parent_run_id=top.id)
            s.add(child)
            await s.flush()
            await s.commit()
            return top.id, child.id
    top_id, child_id = asyncio.run(scenario())

    supervisor = FlowSupervisor()
    supervisor._stopping = True                       # a shutdown, not a cancel
    asyncio.run(supervisor._cancel_tree(top_id))

    async def status():
        async with db() as s:
            return (await s.get(FlowRun, child_id)).status
    assert asyncio.run(status()) == "running"         # left alone to resume


def test_subflow_depth_walks_the_parent_chain(db):
    async def scenario():
        async with db() as s:
            runs = []
            parent = None
            for _ in range(4):
                run = FlowRun(flow_id="f", status="running",
                              parent_run_id=parent,
                              parent_node_id="call" if parent else None)
                s.add(run)
                await s.flush()
                runs.append(run.id)
                parent = run.id
            await s.commit()
            return runs
    runs = asyncio.run(scenario())

    supervisor = FlowSupervisor()
    depths = [asyncio.run(supervisor._subflow_depth(run_id))
              for run_id in runs]
    assert depths == [0, 1, 2, 3]
    # depth 3 is the cap: a sub-flow node of the last run must refuse to spawn
    assert depths[-1] >= engine_mod.MAX_SUBFLOW_DEPTH


# --------------------------------------------------------------------------- #
#  A step starts only once its "running" is saved
# --------------------------------------------------------------------------- #
def test_a_quick_step_is_not_put_back_to_running(db, monkeypatch):
    """A step that ends at once must not lose its result to a slow save of its start.

    The save of `_start_ready` is held back long enough for a step that ends at
    once. Started before that save, the step would have its "succeeded"
    overwritten with "running", and the run would wait for it forever.
    """
    quick = engine_mod.session_scope
    start_ready = FlowSupervisor._start_ready
    starting: ContextVar[bool] = ContextVar("starting", default=False)
    begun_early: list[str] = []

    @asynccontextmanager
    async def slow_save():
        async with quick() as s:
            yield s
            if starting.get():
                await asyncio.sleep(0.3)

    async def marked(self, *args):
        token = starting.set(True)
        try:
            return await start_ready(self, *args)
        finally:
            starting.reset(token)

    async def run_node(self, node):
        starting.set(False)             # the step's own saves are not held back
        async with db() as s:
            row = await s.get(NodeRun, node["_node_run_id"])
            if row.status != "running":
                begun_early.append(node["key"])
        await original(self, node)

    original = FlowSupervisor._run_node
    monkeypatch.setattr(engine_mod, "session_scope", slow_save)
    monkeypatch.setattr(FlowSupervisor, "_start_ready", marked)
    monkeypatch.setattr(FlowSupervisor, "_run_node", run_node)

    flow_id = _flow(db, "quick", [
        {"key": "pick", "kind": "decision", "cases": [{"label": "yes", "when": "true"}]}])
    status, states, _children = _run_flow(db, flow_id, timeout=10.0)

    assert states["pick"]["status"] == "succeeded"
    assert status == "succeeded"
    assert begun_early == []
