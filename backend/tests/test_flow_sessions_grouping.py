"""Flow-tab session grouping: order by run, sessions by updated_at, no-run last.

`list_sessions(origin="flow")` enriches each session from
NodeRun.session_id -> NodeRun.flow_run_id -> FlowRun -> Flow and returns the
flat list already ordered the way the chat list groups it: runs newest first
(`started_at`, falling back to the run's `created_at`), sessions inside a run
newest first, sessions with no matching NodeRun last. Child (subflow) runs
are keyed by their own flow_run_id — `parent_run_id` never merges groups.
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

from app.api.routes import sessions as sessions_mod
from app.db import Base
from app.models import Agent, ChatSession, Flow, FlowRun, NodeRun


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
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
    monkeypatch.setattr(sessions_mod, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


def _at(days_ago):
    return datetime.now(UTC) - timedelta(days=days_ago)


async def _seed(factory):
    async with factory() as db:
        agent = Agent(name="A", slug="a")
        db.add(agent)
        await db.flush()
        flow = Flow(name="Main flow", graph={})
        child_flow = Flow(name="Child flow", graph={})
        db.add_all([flow, child_flow])
        await db.flush()
        # Older run, newer run, and a subflow run spawned by the older one.
        older = FlowRun(flow_id=flow.id, status="succeeded", started_at=_at(3),
                        created_at=_at(3))
        newer = FlowRun(flow_id=flow.id, status="running", started_at=_at(1),
                        created_at=_at(1))
        db.add_all([older, newer])
        await db.flush()  # ids exist before the child points at its parent
        child = FlowRun(flow_id=child_flow.id, status="failed",
                        parent_run_id=older.id, started_at=_at(2), created_at=_at(2))
        no_start = FlowRun(flow_id=flow.id, status="succeeded", started_at=None,
                           created_at=_at(4))
        db.add_all([child, no_start])
        await db.flush()

        async def session(title, run, days_ago):
            s = ChatSession(agent_id=agent.id, title=title, origin="flow",
                            updated_at=_at(days_ago), created_at=_at(days_ago))
            db.add(s)
            await db.flush()
            if run is not None:
                db.add(NodeRun(flow_run_id=run.id, node_key="n", session_id=s.id))
            return s.id

        ids = {
            "newer_old_session": await session("newer-1", newer, 5),
            "newer_new_session": await session("newer-2", newer, 0),
            "older_session": await session("older", older, 1),
            "child_session": await session("child", child, 1),
            "no_start_session": await session("no-start", no_start, 0),
            "orphan": await session("orphan", None, 0),
            "chat_session": None,
        }
        chat = ChatSession(agent_id=agent.id, title="plain", origin="chat",
                           updated_at=_at(0))
        db.add(chat)
        await db.flush()
        ids["chat_session"] = chat.id
        await db.commit()
        return ids


def test_flow_sessions_grouped_by_run(temp_db):
    ids = asyncio.run(_seed(temp_db))
    rows = asyncio.run(sessions_mod.list_sessions(origin="flow"))
    order = [r["id"] for r in rows]
    # Newest run first (its sessions newest first), then the subflow run,
    # then the older run, then the run without started_at (created_at
    # fallback), and the session with no NodeRun last.
    assert order == [
        ids["newer_new_session"], ids["newer_old_session"],
        ids["child_session"], ids["older_session"],
        ids["no_start_session"], ids["orphan"],
    ]
    by_id = {r["id"]: r for r in rows}
    assert by_id[ids["newer_new_session"]]["flow_name"] == "Main flow"
    assert by_id[ids["newer_new_session"]]["run_status"] == "running"
    assert by_id[ids["child_session"]]["flow_name"] == "Child flow"
    assert by_id[ids["child_session"]]["parent_run_id"] == by_id[ids["older_session"]]["flow_run_id"]
    assert by_id[ids["child_session"]]["flow_run_id"] != by_id[ids["older_session"]]["flow_run_id"]
    assert by_id[ids["orphan"]]["flow_run_id"] is None
    assert by_id[ids["orphan"]]["flow_name"] is None
    assert by_id[ids["orphan"]]["run_started_at"] is None
    assert by_id[ids["no_start_session"]]["run_started_at"] is not None


def test_chat_sessions_are_not_enriched_or_reordered(temp_db):
    asyncio.run(_seed(temp_db))
    rows = asyncio.run(sessions_mod.list_sessions(origin="chat"))
    assert [r["title"] for r in rows] == ["plain"]
    assert "flow_run_id" not in rows[0]
