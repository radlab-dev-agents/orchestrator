"""Notes are sticky notes: drawn, never run, and never a step of the flow.

Three promises, all of them user-visible:

* an edge touching a note is an **annotation** — drawn as a dashed line with no
  arrowhead and no condition, and invisible to the scheduling;
* a note never makes a node wait for it (an agent with a note in front of it must
  start, not be skipped — that was the bug);
* the flow never *passes through* a note: `agent -> note -> agent` does not connect
  the two agents.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes.flows import _graph, validate_flow
from app.db import Base
from app.flows import engine as engine_mod
from app.flows.order import downstream_of, execution_order, flow_edges, incoming_edges, steps
from app.models import Flow, FlowRun, NodeRun


def nodes(**kinds: str) -> list[dict]:
    return [{"key": key, "kind": kind, "label": key.upper()} for key, kind in kinds.items()]


def note(key: str = "note1") -> dict:
    return {"key": key, "kind": "note", "label": key.upper(), "note": "a sticky note"}


# --------------------------------------------------------------------------- #
#  What an edge to a note is
# --------------------------------------------------------------------------- #
def test_an_edge_to_a_note_is_not_a_transition():
    g = {"nodes": [{"key": "code", "kind": "agent"}, note()],
         "edges": [{"from": "note1", "to": "code"}]}
    assert flow_edges(g) == []
    assert incoming_edges({n["key"]: n for n in g["nodes"]}, g["edges"], "code") == []


def test_a_real_transition_stays_a_transition():
    g = {"nodes": [{"key": "plan", "kind": "agent"}, {"key": "code", "kind": "agent"}, note()],
         "edges": [{"from": "plan", "to": "code"}, {"from": "code", "to": "note1"},
                   {"from": "note1", "to": "plan"}]}
    assert flow_edges(g) == [{"from": "plan", "to": "code"}]


def test_a_note_never_passes_the_flow_on():
    g = {"nodes": [{"key": "plan", "kind": "agent"}, note(), {"key": "code", "kind": "agent"}],
         "edges": [{"from": "plan", "to": "note1"}, {"from": "note1", "to": "code"}]}
    assert execution_order(g) == ["plan", "code"]      # both are roots now
    assert steps(g) == {"plan": 1, "code": 2}
    assert downstream_of(g, "plan") == ["plan"]        # a rerun must not reach `code`
    assert downstream_of(g, "code") == ["code"]


def test_a_note_between_two_steps_does_not_order_them():
    # `code` is declared first on purpose: without the note edge the graph order decides
    g = {"nodes": [{"key": "code", "kind": "agent"}, {"key": "plan", "kind": "agent"}, note()],
         "edges": [{"from": "plan", "to": "note1"}, {"from": "note1", "to": "code"}]}
    assert execution_order(g) == ["code", "plan"]
    g["edges"].append({"from": "plan", "to": "code"})   # ... and with a transition it does
    assert execution_order(g) == ["plan", "code"]


def test_an_agent_that_only_has_a_note_in_front_is_not_held_back():
    g = {"nodes": [{"key": "code", "kind": "agent"}, note()],
         "edges": [{"from": "note1", "to": "code"}]}
    incoming = incoming_edges({n["key"]: n for n in g["nodes"]}, g["edges"], "code")
    ready, skip, error = engine_mod._readiness(
        incoming, {}, engine_mod.build_context({}, {}, {"id": "r"}))
    assert (ready, skip, error) == (True, False, "")


# --------------------------------------------------------------------------- #
#  Saving the graph: no condition on an annotation
# --------------------------------------------------------------------------- #
def test_the_condition_of_a_note_link_is_dropped():
    graph = _graph([*nodes(plan="agent"), note()],
                   [{"from": "note1", "to": "plan", "condition": "on_failure"},
                    {"from": "plan", "to": "note1", "condition": "nodes.x.output.ok"}],
                   [])
    assert [e["condition"] for e in graph["edges"]] == ["always", "always"]


def test_a_condition_between_two_real_nodes_is_kept():
    graph = _graph(nodes(plan="agent", code="agent"),
                   [{"from": "plan", "to": "code", "condition": "on_failure"}], [])
    assert graph["edges"][0]["condition"] == "on_failure"


# --------------------------------------------------------------------------- #
#  Validation: you cannot loop through a note
# --------------------------------------------------------------------------- #
async def _db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'notes.db'}")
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

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    monkeypatch.setattr("app.api.routes.flows.session_scope", scope)
    return engine, factory


def _validate(tmp_path, monkeypatch, edges: list[dict], kinds: dict[str, str]):
    async def scenario():
        engine, factory = await _db(tmp_path, monkeypatch)
        try:
            async with factory() as db:
                flow = Flow(name="f", graph={"nodes": nodes(**kinds), "edges": edges})
                db.add(flow)
                await db.commit()
                return await validate_flow(flow.id)
        finally:
            await engine.dispose()

    return asyncio.run(scenario())


def test_a_loop_through_a_note_is_not_a_cycle(tmp_path, monkeypatch):
    result = _validate(tmp_path, monkeypatch,
                       [{"from": "plan", "to": "note1"}, {"from": "note1", "to": "plan"}],
                       {"plan": "agent", "note1": "note"})
    # the cycle report is the only problem that prints a whole path
    assert not [p for p in result["problems"] if " -> " in p], result["problems"]


def test_a_loop_between_two_agents_is_still_a_cycle(tmp_path, monkeypatch):
    result = _validate(tmp_path, monkeypatch,
                       [{"from": "plan", "to": "code"}, {"from": "code", "to": "plan"}],
                       {"plan": "agent", "code": "agent"})
    assert [p for p in result["problems"] if " -> " in p]


# --------------------------------------------------------------------------- #
#  The engine: a note in front of an agent must not skip it
# --------------------------------------------------------------------------- #
def test_the_engine_starts_an_agent_behind_a_note(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'run.db'}")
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
    started: list[str] = []

    async def fake_run_node(node: dict) -> None:      # no engine, no agent, no turn
        started.append(node["key"])

    monkeypatch.setattr(engine_mod.supervisor, "_run_node", fake_run_node)

    graph = {"nodes": [note(), {"key": "code", "kind": "agent", "label": "CODE"}],
             "edges": [{"from": "note1", "to": "code", "condition": "always"}]}

    async def scenario():
        async with factory() as db:
            flow = Flow(name="f", graph=graph)
            db.add(flow)
            await db.flush()
            run = FlowRun(flow_id=flow.id, status="pending", inputs={}, context={"isolate": False})
            db.add(run)
            await db.flush()
            run_id = run.id
            await db.commit()
        await engine_mod.supervisor._prepare(run_id)
        async with factory() as db:
            states = {r.node_key: engine_mod._state(r) for r in (await db.execute(
                sa.select(NodeRun).where(NodeRun.flow_run_id == run_id))).scalars().all()}
        assert set(states) == {"code"}                 # the note gets no node run
        node_map = {n["key"]: n for n in graph["nodes"]}
        await engine_mod.supervisor._start_ready(run_id, node_map, graph["edges"], states)
        await asyncio.sleep(0)                         # let the (faked) node task run
        async with factory() as db:
            row = (await db.execute(sa.select(NodeRun).where(
                NodeRun.flow_run_id == run_id))).scalars().first()
            return row.status, row.outputs

    status, outputs = asyncio.run(scenario())
    try:
        assert status == "running", (status, outputs)  # not "skipped: no edge was selected"
        assert started == ["code"]
    finally:
        asyncio.run(engine.dispose())
