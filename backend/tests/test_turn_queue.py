"""The turn queue and queued-prompt editing (D6).

`POST …/turns` no longer refuses while a turn is running — a second prompt is
queued (the dispatcher defers it) — and `PATCH /api/turns/{id}` edits a prompt
that has not started yet. Both are route-level tests against a throwaway
database; the runner is a stub that only records what it was asked to enqueue.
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

from app.api.routes import sessions as sessions_mod
from app.api.routes.schemas import SessionIn, TurnIn, TurnPatchIn
from app.db import Base
from app.models import Agent


class FakeRunner:
    def __init__(self):
        self.enqueued: list[str] = []

    async def enqueue_turn(self, turn_id: str, priority: int = 100) -> str:
        self.enqueued.append(turn_id)
        return turn_id


class FakeBus:
    def __init__(self):
        self.published: list[tuple] = []

    async def publish(self, topic: str, payload: dict) -> None:
        self.published.append((topic, payload))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'queue.db'}")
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

    monkeypatch.setattr(sessions_mod, "session_scope", scope)
    fake_runner = FakeRunner()
    fake_bus = FakeBus()
    monkeypatch.setattr(sessions_mod, "runner", fake_runner)
    monkeypatch.setattr(sessions_mod, "bus", fake_bus)
    yield factory, fake_runner
    asyncio.run(engine.dispose())


def _session_id(factory) -> str:
    async def scenario():
        async with factory() as s:
            agent = Agent(name="Q", slug="q-agent", engine="demo")
            s.add(agent)
            await s.flush()
            await s.commit()
            agent_id = agent.id
        row = await sessions_mod.create_session(
            SessionIn(agent_id=agent_id, title="q"))
        return row["id"]
    return asyncio.run(scenario())


def test_a_second_turn_is_queued_instead_of_409(env):
    factory, runner = env
    session_id = _session_id(factory)

    async def scenario():
        first = await sessions_mod.create_turn(session_id, TurnIn(prompt="one"))
        second = await sessions_mod.create_turn(session_id, TurnIn(prompt="two"))
        return first, second
    first, second = asyncio.run(scenario())
    assert first["seq"] == 1 and second["seq"] == 2
    assert [t["status"] for t in (first, second)] == ["queued", "queued"]
    assert len(runner.enqueued) == 2


def test_editing_a_queued_prompt(env):
    factory, _ = env
    session_id = _session_id(factory)

    async def scenario():
        turn = await sessions_mod.create_turn(session_id, TurnIn(prompt="old"))
        patched = await sessions_mod.patch_turn(
            turn["id"], TurnPatchIn(prompt="new wording"))
        return patched
    patched = asyncio.run(scenario())
    assert patched["prompt"] == "new wording"


def test_editing_a_running_turn_is_refused(env):
    factory, _ = env
    session_id = _session_id(factory)

    async def scenario():
        turn = await sessions_mod.create_turn(session_id, TurnIn(prompt="busy"))
        async with sessions_mod.session_scope() as s:
            row = await s.get(sessions_mod.Turn, turn["id"])
            row.status = "running"
        with pytest.raises(HTTPException) as exc:
            await sessions_mod.patch_turn(turn["id"],
                                          TurnPatchIn(prompt="nope"))
        return exc.value.status_code
    assert asyncio.run(scenario()) == 409


def test_patch_of_a_missing_turn_is_404(env):
    async def scenario():
        with pytest.raises(HTTPException) as exc:
            await sessions_mod.patch_turn("nope", TurnPatchIn(prompt="x"))
        return exc.value.status_code
    assert asyncio.run(scenario()) == 404


def test_create_turn_for_missing_session_is_404(env):
    async def scenario():
        with pytest.raises(HTTPException) as exc:
            await sessions_mod.create_turn("nope", TurnIn(prompt="x"))
        return exc.value.status_code
    assert asyncio.run(scenario()) == 404
