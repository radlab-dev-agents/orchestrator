"""Approving a node that is not waiting must be rejected (409), not re-stamp it."""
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
from app.api.routes.schemas import DecisionIn
from app.db import Base
from app.models import Flow, FlowRun, NodeRun


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'approve.db'}")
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
    monkeypatch.setattr(flows_routes, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


async def _seed(env, status, run_status="running"):
    async with env() as db:
        flow = Flow(name="f", graph={"nodes": [], "edges": []})
        db.add(flow)
        await db.flush()
        run = FlowRun(flow_id=flow.id, status=run_status, inputs={}, context={})
        db.add(run)
        await db.flush()
        row = NodeRun(flow_run_id=run.id, node_key="approve", kind="approval",
                      status=status, attempt=1)
        db.add(row)
        await db.commit()
        return row.id


def test_approve_of_settled_node_is_rejected(env):
    node_run_id = asyncio.run(_seed(env, "succeeded"))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_routes.approve_node(node_run_id, DecisionIn(decision="approved")))
    assert exc.value.status_code == 409


def test_approve_of_waiting_node_on_finished_run_is_rejected(env):
    node_run_id = asyncio.run(_seed(env, "waiting", run_status="succeeded"))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_routes.approve_node(node_run_id, DecisionIn(decision="approved")))
    assert exc.value.status_code == 409


def test_approve_of_waiting_node_succeeds(env):
    node_run_id = asyncio.run(_seed(env, "waiting"))
    row = asyncio.run(flows_routes.approve_node(node_run_id, DecisionIn(decision="approved")))
    assert row["status"] == "succeeded"
    assert row["outputs"]["structured"]["decision"] == "approved"
