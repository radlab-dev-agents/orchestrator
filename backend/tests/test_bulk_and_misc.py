"""Reconnect notices, the global workdir default and bulk-move endpoints.

* A CLI's transient "Reconnecting... (stream disconnected...)" notice is
  progress, not the turn error: adapters emit it as an info/reconnecting
  event and the turn can still succeed (the chat drops the notice when the
  next real event arrives).
* `SYQENZA_GLOBAL_WORKDIR` is the working directory of Global things: chat
  turns without a project resolve to it, and project-less flow runs get it
  as their base root instead of a scratch dir.
* Flows and flow runs can be re-homed to a project (or back to Global) —
  the endpoints behind the lists' bulk "Move to project" action.
"""
from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import runner as runner_mod
from app.api.routes import agents as agents_routes
from app.api.routes import flows as flows_routes
from app.api.routes.schemas import FlowRunPatchIn, ProjectMoveIn
from app.config import settings
from app.db import Base
from app.engines.base import ParserState, is_reconnect_notice
from app.engines.claude import ClaudeEngine
from app.engines.codex import CodexEngine
from app.flows import engine as engine_mod
from app.models import Agent, Flow, FlowRun, Project, Turn
from app.runner import Runner

RECONNECTING = "Reconnecting... 1/5 (stream disconnected before response.completed)"


# --------------------------------------------------------------------------- #
#  Transient reconnect notices
# --------------------------------------------------------------------------- #
def test_codex_reconnect_is_transient_not_the_turn_error():
    engine, state = CodexEngine(), ParserState()
    events = engine.parse_line(json.dumps({"type": "error", "message": RECONNECTING}), state)
    assert [(e.type, e.payload.get("level")) for e in events] == [("info", "reconnecting")]
    assert state.error == ""
    assert state.warnings == [RECONNECTING]
    engine.parse_line(json.dumps({"type": "turn.completed", "usage": {}}), state)
    assert Runner._classify(state, 0, False, False, []) == ("succeeded", "")


def test_codex_real_error_stays_fatal():
    engine, state = CodexEngine(), ParserState()
    events = engine.parse_line(json.dumps({"type": "error", "message": "boom real"}), state)
    assert events[0].type == "error"
    assert state.error == "boom real"
    assert Runner._classify(state, 0, False, False, [])[0] == "failed"


def test_claude_reconnect_is_transient_too():
    engine, state = ClaudeEngine(), ParserState()
    events = engine.parse_line(
        json.dumps({"type": "error", "message": RECONNECTING}), state)
    assert [(e.type, e.payload.get("level")) for e in events] == [("info", "reconnecting")]
    assert state.error == ""


def test_reconnect_classification():
    assert is_reconnect_notice(RECONNECTING)
    assert is_reconnect_notice("stream disconnected before completion")
    assert not is_reconnect_notice("401 Unauthorized")


# --------------------------------------------------------------------------- #
#  Database fixture (same shape as test_flow_conditional's)
# --------------------------------------------------------------------------- #
@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'misc.db'}")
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
    monkeypatch.setattr(runner_mod, "session_scope", scope)
    monkeypatch.setattr(flows_routes, "session_scope", scope)
    monkeypatch.setattr(agents_routes, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


# --------------------------------------------------------------------------- #
#  The global workdir
# --------------------------------------------------------------------------- #
def test_turn_without_a_project_uses_the_global_workdir(temp_db, tmp_path, monkeypatch):
    work = tmp_path / "global-work"
    work.mkdir()
    object.__setattr__(settings, "global_workdir", str(work))

    async def seed():
        async with temp_db() as db:
            turn = Turn(session_id="s1", prompt="hi")
            db.add(turn)
            await db.flush()
            turn_id = turn.id
            await db.commit()
            return turn_id

    turn_id = asyncio.run(seed())
    cwd, wt, error = asyncio.run(runner_mod.runner._resolve_cwd({}, {}, turn_id))
    assert (cwd, wt, error) == (str(work), None, "")


def test_turn_without_a_project_and_without_the_setting_still_fails(
        temp_db, monkeypatch):
    object.__setattr__(settings, "global_workdir", "")

    async def seed():
        async with temp_db() as db:
            turn = Turn(session_id="s1", prompt="hi")
            db.add(turn)
            await db.flush()
            turn_id = turn.id
            await db.commit()
            return turn_id

    turn_id = asyncio.run(seed())
    cwd, _wt, error = asyncio.run(runner_mod.runner._resolve_cwd({}, {}, turn_id))
    assert cwd is None and "neither a working directory nor a project" in error


def test_a_projectless_flow_run_gets_the_global_workdir_as_base_root(
        temp_db, tmp_path, monkeypatch):
    work = tmp_path / "global-work"
    work.mkdir()
    object.__setattr__(settings, "global_workdir", str(work))
    graph = {"nodes": [{"key": "s", "kind": "script", "command": "true"}], "edges": []}

    async def seed():
        async with temp_db() as db:
            flow = Flow(name="g", graph=graph)
            db.add(flow)
            await db.flush()
            run = FlowRun(flow_id=flow.id, status="pending", inputs={}, context={})
            db.add(run)
            await db.flush()
            run_id = run.id
            await db.commit()
            return run_id

    run_id = asyncio.run(seed())
    asyncio.run(engine_mod.supervisor._prepare(run_id))

    async def read():
        async with temp_db() as db:
            return (await db.get(FlowRun, run_id)).context

    assert asyncio.run(read())["base_root"] == str(work)


# --------------------------------------------------------------------------- #
#  Move endpoints (bulk "Move to project")
# --------------------------------------------------------------------------- #
async def _seed_flow_and_run(factory):
    async with factory() as db:
        project = Project(name="P1", root_path="/tmp/p1")
        db.add(project)
        await db.flush()
        flow = Flow(name="f", graph={"nodes": [], "edges": []})
        db.add(flow)
        await db.flush()
        run = FlowRun(flow_id=flow.id, status="succeeded", inputs={}, context={})
        db.add(run)
        await db.flush()
        ids = (project.id, flow.id, run.id)
        await db.commit()
        return ids


def test_move_flow_between_project_and_global(temp_db):
    project_id, flow_id, _run_id = asyncio.run(_seed_flow_and_run(temp_db))

    async def verify():
        async with temp_db() as db:
            return (await db.get(Flow, flow_id)).project_id

    asyncio.run(flows_routes.move_flow(flow_id, ProjectMoveIn(project_id=project_id)))
    assert asyncio.run(verify()) == project_id
    asyncio.run(flows_routes.move_flow(flow_id, ProjectMoveIn(project_id=None)))
    assert asyncio.run(verify()) is None
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(flows_routes.move_flow(flow_id, ProjectMoveIn(project_id="nope")))
    assert excinfo.value.status_code == 422


def test_move_flow_run_between_project_and_global(temp_db):
    project_id, _flow_id, run_id = asyncio.run(_seed_flow_and_run(temp_db))
    asyncio.run(flows_routes.move_flow_run(run_id, FlowRunPatchIn(project_id=project_id)))

    async def verify():
        async with temp_db() as db:
            return (await db.get(FlowRun, run_id)).project_id

    assert asyncio.run(verify()) == project_id
    with pytest.raises(HTTPException):
        asyncio.run(flows_routes.move_flow_run(run_id, FlowRunPatchIn(project_id="nope")))


def test_move_agent_between_project_and_global(temp_db):
    async def seed():
        async with temp_db() as db:
            project = Project(name="P1", root_path="/tmp/p1")
            agent = Agent(name="A", engine="demo", slug="a")
            db.add(project)
            db.add(agent)
            await db.flush()
            ids = (project.id, agent.id)
            await db.commit()
            return ids

    project_id, agent_id = asyncio.run(seed())
    row = asyncio.run(agents_routes.move_agent(
        agent_id, ProjectMoveIn(project_id=project_id)))
    assert row["project_id"] == project_id
    row = asyncio.run(agents_routes.move_agent(
        agent_id, ProjectMoveIn(project_id=None)))
    assert row["project_id"] is None
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(agents_routes.move_agent(
            agent_id, ProjectMoveIn(project_id="nope")))
    assert excinfo.value.status_code == 422
