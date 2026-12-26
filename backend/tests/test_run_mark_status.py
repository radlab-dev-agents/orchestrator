"""Run marks — the hand-set `mark_status` on a flow run.

Separate from the execution `status` (pending|running|succeeded|..., owned by
the engine): one canonical mark per run, persisted with the row, defaulting to
`not-run`, rejecting unknown values, and filterable/countable through the
runs list endpoints. Route coroutines are called directly, with the same
`session_scope` fixture shape as test_bulk_and_misc.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import flows as flows_routes
from app.api.routes.schemas import RunMarkStatusIn
from app.db import Base
from app.models import Flow, FlowRun


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'marks.db'}")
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
    monkeypatch.setattr(flows_routes, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


async def _seed(factory, flow_name="Demo", marks=()):
    """One flow plus one run per entry of `marks` (None = stored without a
    mark, as rows written before the column existed). Returns (flow_id, ids)."""
    async with factory() as session:
        flow = Flow(name=flow_name, graph={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()
        ids = []
        for mark in marks:
            run = FlowRun(flow_id=flow.id, status="succeeded")
            if mark is not None:
                run.mark_status = mark
            session.add(run)
            await session.flush()
            ids.append(run.id)
        await session.commit()
        return flow.id, ids


def test_new_run_defaults_to_not_run(db):
    async def scenario():
        async with db() as session:
            flow = Flow(name="Fresh", graph={"nodes": [], "edges": []})
            session.add(flow)
            await session.flush()
            run = FlowRun(flow_id=flow.id, status="pending")   # no mark given
            session.add(run)
            await session.flush()
            run_id = run.id
            await session.commit()
            return run_id
    run_id = asyncio.run(scenario())

    rows = asyncio.run(flows_routes.list_flow_runs(flow_id=None, limit=10))
    assert [r["id"] for r in rows] == [run_id]
    assert rows[0]["mark_status"] == "not-run"
    assert rows[0]["status"] == "pending"     # the execution status is untouched


def test_mark_status_is_persisted_and_read_back(db):
    _, (run_id,) = asyncio.run(_seed(db, marks=["not-run"]))

    row = asyncio.run(flows_routes.set_run_mark_status(
        run_id, RunMarkStatusIn(mark_status="done")))
    assert row["mark_status"] == "done"

    # A fresh read (and a fresh session) sees it — it is stored, not view state.
    rows = asyncio.run(flows_routes.list_flow_runs(flow_id=None, limit=10))
    assert rows[0]["mark_status"] == "done"
    async def stored():
        async with db() as session:
            return (await session.get(FlowRun, run_id)).mark_status
    assert asyncio.run(stored()) == "done"


def test_unknown_mark_status_is_rejected(db):
    _, (run_id,) = asyncio.run(_seed(db, marks=["in-progress"]))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_routes.set_run_mark_status(
            run_id, RunMarkStatusIn(mark_status="bogus")))
    assert exc.value.status_code == 400

    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_routes.list_flow_runs(flow_id=None, mark_status="bogus"))
    assert exc.value.status_code == 400

    # The rejected writes changed nothing.
    rows = asyncio.run(flows_routes.list_flow_runs(flow_id=None, limit=10))
    assert rows[0]["mark_status"] == "in-progress"


def test_filter_and_counts_by_mark(db):
    flow_id, ids = asyncio.run(_seed(
        db, marks=["not-run", "in-progress", "running", "done", "failed",
                   None, "weird"]))     # legacy: no mark, and an unknown one
    default, in_progress, running, done, failed, legacy, unknown = ids

    counts = asyncio.run(flows_routes.mark_status_counts(flow_id=None))
    assert counts["all"] == 7
    assert counts["not-run"] == 3       # default + legacy + unknown value
    assert counts["in-progress"] == 1
    assert counts["running"] == 1
    assert counts["done"] == 1
    assert counts["failed"] == 1
    assert sum(v for k, v in counts.items() if k != "all") == counts["all"]

    done_rows = asyncio.run(flows_routes.list_flow_runs(flow_id=None, mark_status="done"))
    assert [r["id"] for r in done_rows] == [done]

    not_run_rows = asyncio.run(flows_routes.list_flow_runs(flow_id=None, mark_status="not-run"))
    assert {r["id"] for r in not_run_rows} == {default, legacy, unknown}
    # Legacy rows read as not-run, not as None / their unknown value.
    assert all(r["mark_status"] == "not-run" for r in not_run_rows)

    # The scope of the counts follows the flow filter, like the list.
    other_flow, _ = asyncio.run(_seed(db, flow_name="Other", marks=["done"]))
    assert asyncio.run(flows_routes.mark_status_counts(flow_id=[flow_id]))["all"] == 7
    assert asyncio.run(flows_routes.mark_status_counts(flow_id=[other_flow])) == {
        "all": 1, "not-run": 0, "in-progress": 0, "running": 0, "done": 1, "failed": 0}
    assert in_progress and running and failed  # seeded ids all exist
