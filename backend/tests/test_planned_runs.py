"""Planned runs — the scheduling network as one endpoint.

`GET /api/planned-runs` answers both halves of the Planned view: the *items* (one
per trigger, with the next firing times, the flow it follows and its latest run)
and the *graph* (the flows that participate in the scheduling, with an edge per
enabled `flow_run` trigger). The route lives in `api/routes/chains.py` (it is drawn
together with the chains) and opens its own `session_scope`, so the fixture
monkeypatches that one name and the tests call the coroutine directly.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import chains as chains_mod
from app.db import Base
from app.models import Flow, FlowChain, FlowRun, Trigger, utcnow


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'planned.db'}")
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
    monkeypatch.setattr(chains_mod, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


def _call() -> dict:
    return asyncio.run(chains_mod.list_planned_runs())


def _item(data: dict, flow_name: str) -> dict:
    return next(item for item in data["items"] if item["flow_name"] == flow_name)


# --------------------------------------------------------------------------- #
#  Items
# --------------------------------------------------------------------------- #
def test_cron_trigger_lists_the_next_firing_times(db):
    factory = db

    async def scenario():
        async with factory() as session:
            flow = Flow(name="Nightly", graph={"nodes": [], "edges": []})
            session.add(flow)
            await session.flush()
            session.add(Trigger(flow_id=flow.id, kind="cron", name="every quarter",
                                schedule="*/15 * * * *", enabled=True))
            await session.commit()
    asyncio.run(scenario())

    data = _call()
    assert len(data["items"]) == 1
    item = data["items"][0]
    assert item["kind"] == "cron"
    assert item["flow_name"] == "Nightly"
    times = item["next_times"]
    assert 0 < len(times) <= 5
    assert times == sorted(set(times))          # strictly increasing ISO times


def test_webhook_trigger_is_on_demand(db):
    factory = db

    async def scenario():
        async with factory() as session:
            flow = Flow(name="Alerts", graph={"nodes": [], "edges": []})
            session.add(flow)
            await session.flush()
            session.add(Trigger(flow_id=flow.id, kind="webhook", name="ping",
                                enabled=True, secret_hash="x" * 64, secret_hint="orchwh_"))
            await session.commit()
    asyncio.run(scenario())

    item = _item(_call(), "Alerts")
    assert item["next_times"] == []             # only crons get computed times
    assert item["has_secret"] is True
    assert "secret_hash" not in item


def test_bad_cron_stored_on_a_trigger_does_not_break_the_endpoint(db):
    factory = db

    async def scenario():
        async with factory() as session:
            flow = Flow(name="Broken", graph={"nodes": [], "edges": []})
            session.add(flow)
            await session.flush()
            session.add(Trigger(flow_id=flow.id, kind="cron", name="edited by hand",
                                schedule="not a cron", enabled=True))
            await session.commit()
    asyncio.run(scenario())

    item = _item(_call(), "Broken")
    assert item["next_times"] == []
    assert item["schedule"] == "not a cron"     # the view falls back to the expression


# --------------------------------------------------------------------------- #
#  The graph — dependencies between flows
# --------------------------------------------------------------------------- #
def test_flow_run_trigger_draws_the_dependency_chain(db):
    factory = db

    async def scenario():
        async with factory() as session:
            first = Flow(name="Plan", graph={"nodes": [], "edges": []})
            second = Flow(name="Ship", graph={"nodes": [], "edges": []})
            session.add_all([first, second])
            await session.flush()
            session.add(Trigger(flow_id=second.id, kind="flow_run", name="after Plan",
                                source_flow_id=first.id, source_outcome="succeeded",
                                enabled=True, inputs={"task": "carried over"}))
            await session.commit()
            return first.id, second.id
    first, second = asyncio.run(scenario())

    data = _call()
    item = _item(data, "Ship")
    assert item["source_flow_name"] == "Plan"
    assert item["source_outcome"] == "succeeded"
    assert item["inputs"] == {"task": "carried over"}

    assert data["chains"] == []                  # nothing drawn yet
    nodes = {node["key"]: node for node in data["graph"]["nodes"]}
    assert set(nodes) == {first, second}
    assert nodes[first]["label"] == "Plan"
    assert nodes[first]["summary"] == "on demand"          # watched source only
    assert nodes[second]["summary"] == "after Plan succeeded"

    assert data["graph"]["edges"] == [
        {"from": first, "to": second, "chain": None, "trigger_id": item["id"],
         "kind": "flow_run", "condition": "succeeded"}]


# --------------------------------------------------------------------------- #
#  Disabled triggers and run colouring
# --------------------------------------------------------------------------- #
def test_disabled_trigger_waits_in_the_list_and_runs_colour_the_nodes(db):
    factory = db

    async def scenario():
        async with factory() as session:
            alpha = Flow(name="Alpha", graph={"nodes": [], "edges": []})
            beta = Flow(name="Beta", graph={"nodes": [], "edges": []})
            gamma = Flow(name="Gamma", graph={"nodes": [], "edges": []})
            session.add_all([alpha, beta, gamma])
            await session.flush()
            session.add(Trigger(flow_id=beta.id, kind="flow_run", name="after Alpha",
                                source_flow_id=alpha.id, source_outcome="any",
                                enabled=True))
            session.add(Trigger(flow_id=alpha.id, kind="cron", name="off",
                                schedule="*/30 * * * *", enabled=False))
            session.add(Trigger(flow_id=gamma.id, kind="cron", name="off too",
                                schedule="0 6 * * *", enabled=False))
            run = FlowRun(flow_id=alpha.id, status="succeeded",
                          started_at=utcnow() - timedelta(minutes=10),
                          finished_at=utcnow() - timedelta(minutes=2))
            session.add(run)
            await session.commit()
            return alpha.id, beta.id, gamma.id, run.id
    alpha, beta, _gamma, alpha_run = asyncio.run(scenario())

    data = _call()
    disabled = [item for item in data["items"] if not item["enabled"]]
    assert {item["flow_name"] for item in disabled} == {"Alpha", "Gamma"}
    # enabled items sort first
    assert data["items"][0]["flow_name"] == "Beta"

    # Beta's enabled trigger pulls Alpha into the graph; Gamma — only a disabled
    # trigger — stays out of it.
    assert {node["key"] for node in data["graph"]["nodes"]} == {alpha, beta}

    alpha_item = _item(data, "Alpha")
    assert alpha_item["last_run"] and alpha_item["last_run"]["status"] == "succeeded"
    beta_item = _item(data, "Beta")
    assert beta_item["source_last_run"]["status"] == "succeeded"

    node_run = next(r for r in data["node_runs"] if r["node_key"] == alpha)
    assert node_run["status"] == "succeeded"
    assert node_run["finished_at"] is not None
    # The run id rides with the colouring, so a double-click on the node can
    # open that run; Beta has no run, so it gets no node_runs entry at all.
    assert node_run["run_id"] == alpha_run
    assert not [r for r in data["node_runs"] if r["node_key"] == beta]


def test_chain_edge_carries_the_chain_id(db):
    """A chain's arrow says which line it belongs to — the diagram draws the frame
    around the steps, and the list opens the line on the canvas by its id."""
    factory = db

    async def scenario():
        async with factory() as session:
            alpha = Flow(id="f-a", name="Alpha", graph={"nodes": [], "edges": []})
            beta = Flow(id="f-b", name="Beta", graph={"nodes": [], "edges": []})
            session.add_all([alpha, beta])
            await session.flush()
            head = Trigger(id="t-head", flow_id=alpha.id, kind="cron", name="nightly",
                           schedule="0 3 * * *")
            arrow = Trigger(id="t-arrow", flow_id=beta.id, kind="flow_run",
                            name="after Alpha", source_flow_id=alpha.id,
                            source_outcome="succeeded")
            session.add_all([head, arrow])
            await session.flush()
            chain = FlowChain(id="k-1", name="The line",
                              steps=[{"flow_id": alpha.id, "trigger_id": head.id},
                                     {"flow_id": beta.id, "trigger_id": arrow.id}])
            session.add(chain)
            await session.commit()
            return alpha.id, beta.id, chain.id

    alpha, beta, chain_id = asyncio.run(scenario())

    data = _call()
    assert [item["id"] for item in data["chains"]] == [chain_id]
    chained = [edge for edge in data["graph"]["edges"] if edge["chain"]]
    assert len(chained) == 1
    assert chained[0]["from"] == alpha and chained[0]["to"] == beta
    assert chained[0]["chain"] == chain_id
    assert chained[0]["kind"] == "flow_run" and chained[0]["condition"] == "succeeded"
