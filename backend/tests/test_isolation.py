"""Which switch decides about the worktree — the chat, the agent, or the UI default?

The reported behaviour: an agent with isolation switched off still created a git
worktree for every turn. The cause was not the runner (it read the session flag
correctly) but the way a chat was created and edited:

* the **New chat** dialog had the checkbox hard-coded to `checked` and sent it, so
  the session always stored `isolate_worktree=True` — the agent's `False` never
  had a chance;
* there was **no endpoint** to change it afterwards (`PATCH /api/sessions/{id}`
  answered 405), although the UI displayed the setting;
* `PATCH /api/agents/{id}` dumped the whole model, so any client that omitted
  `isolate_worktree` silently reset it to the schema default `True`.

These tests pin down the resolution rules and the two routes.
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

from app.api.routes import sessions as sessions_mod
from app.api.routes.schemas import SessionIn, SessionPatchIn
from app.db import Base
from app.models import Agent, ChatSession, Turn
from app.runner import _wants_isolation


# --------------------------------------------------------------------------- #
#  The rule: session first, agent as the fallback, None is not "yes"
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("session_value", "agent_value", "expected"), [
    (True, True, True),
    (True, False, True),        # an explicit chat setting wins over the agent
    (False, True, False),       # ... in both directions
    (False, False, False),
    (None, False, False),       # a chat that never chose follows its agent
    (None, True, True),
    (None, None, True),         # nothing stored anywhere: the historical default
])
def test_who_decides_about_the_worktree(session_value, agent_value, expected):
    assert _wants_isolation({"isolate_worktree": session_value},
                            {"isolate_worktree": agent_value}) is expected


# --------------------------------------------------------------------------- #
#  The routes, against a real (temporary) database
# --------------------------------------------------------------------------- #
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


def _agent(factory, isolate: bool) -> str:
    async def make() -> str:
        async with factory() as db:
            agent = Agent(name=f"A{isolate}", slug=f"a{int(isolate)}", engine="demo",
                          isolate_worktree=isolate)
            db.add(agent)
            await db.commit()
            return agent.id

    return asyncio.run(make())


def test_a_chat_inherits_the_agent_setting_when_it_is_not_sent(temp_db):
    agent_id = _agent(temp_db, isolate=False)
    session = asyncio.run(sessions_mod.create_session(
        SessionIn(agent_id=agent_id, title="inherit")))
    assert session["isolate_worktree"] is False


def test_an_explicit_value_from_the_client_still_wins(temp_db):
    agent_id = _agent(temp_db, isolate=False)
    session = asyncio.run(sessions_mod.create_session(
        SessionIn(agent_id=agent_id, title="explicit", isolate_worktree=True)))
    assert session["isolate_worktree"] is True


def test_the_chat_can_be_switched_afterwards(temp_db):
    agent_id = _agent(temp_db, isolate=True)
    session = asyncio.run(sessions_mod.create_session(
        SessionIn(agent_id=agent_id, title="later")))
    assert session["isolate_worktree"] is True

    updated = asyncio.run(sessions_mod.update_session(
        session["id"], SessionPatchIn(isolate_worktree=False)))
    assert updated["isolate_worktree"] is False

    # and it is stored, not just returned
    async def read() -> bool:
        async with temp_db() as db:
            row = await db.get(ChatSession, session["id"])
            return row.isolate_worktree

    assert asyncio.run(read()) is False


def test_a_partial_patch_does_not_reset_the_isolation(temp_db):
    agent_id = _agent(temp_db, isolate=False)
    session = asyncio.run(sessions_mod.create_session(
        SessionIn(agent_id=agent_id, title="title only")))
    updated = asyncio.run(sessions_mod.update_session(
        session["id"], SessionPatchIn(title="renamed")))
    assert updated["title"] == "renamed"
    assert updated["isolate_worktree"] is False      # untouched

def test_session_list_flags_the_chat_still_generating(temp_db):
    async def scenario():
        async with temp_db() as db:
            agent = Agent(name="G", slug="g1", engine="demo")
            db.add(agent)
            await db.flush()
            busy = ChatSession(agent_id=agent.id, title="Busy")
            idle = ChatSession(agent_id=agent.id, title="Idle")
            db.add_all([busy, idle])
            await db.flush()
            db.add(Turn(session_id=busy.id, seq=1, prompt="hi", status="running"))
            await db.commit()
            busy_id, idle_id = busy.id, idle.id

        rows = {r["id"]: r for r in await sessions_mod.list_sessions()}
        assert rows[busy_id]["generating"] is True
        assert rows[idle_id]["generating"] is False

        async with temp_db() as db:
            turn = (await db.execute(
                sa.select(Turn).where(Turn.session_id == busy_id))).scalar_one()
            turn.status = "succeeded"
            await db.commit()

        rows = {r["id"]: r for r in await sessions_mod.list_sessions()}
        assert rows[busy_id]["generating"] is False

    asyncio.run(scenario())
