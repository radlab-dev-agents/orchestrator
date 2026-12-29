"""Full-text search over transcripts (D5).

The service takes the session as an argument, so the tests only need a
throwaway database with the FTS5 companion table that `init_db` creates.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import Base
from app.models import Agent, ChatSession, Turn
from app.services import search as search_svc


@pytest.fixture()
def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'search.db'}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            # what init_db adds for search (db.py)
            await conn.exec_driver_sql(
                "CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5("
                "text, turn_id UNINDEXED, tokenize='unicode61')")

    asyncio.run(prepare())
    yield session_factory
    asyncio.run(engine.dispose())


def _seed(factory, prompt: str, result_text: str = "", title: str = "s") -> str:
    async def scenario():
        async with factory() as s:
            agent = Agent(name="A", slug="a-search", engine="demo")
            s.add(agent)
            await s.flush()
            session = ChatSession(agent_id=agent.id, title=title)
            s.add(session)
            await s.flush()
            turn = Turn(session_id=session.id, seq=1, prompt=prompt,
                        status="succeeded", result_text=result_text)
            s.add(turn)
            await s.flush()
            await s.commit()
            return turn.id
    return asyncio.run(scenario())


def test_indexed_turn_is_found_by_a_word(factory):
    turn_id = _seed(factory, "please rename the orchestrator module",
                    "renamed to appcore")

    async def scenario():
        async with factory() as s:
            await search_svc.index_turn(s, await s.get(Turn, turn_id))
            return await search_svc.search_turns(s, "orchestrator")
    results = asyncio.run(scenario())
    assert len(results) == 1
    assert results[0]["turn_id"] == turn_id
    assert "orchestrator" in results[0]["snippet"].lower()


def test_search_matches_the_answer_too(factory):
    turn_id = _seed(factory, "what is the capital", "The capital is Warsaw")

    async def scenario():
        async with factory() as s:
            await search_svc.index_turn(s, await s.get(Turn, turn_id))
            return await search_svc.search_turns(s, "Warsaw")
    results = asyncio.run(scenario())
    assert len(results) == 1


def test_reindex_replaces_the_old_text(factory):
    turn_id = _seed(factory, "alpha beta")

    async def scenario():
        async with factory() as s:
            turn = await s.get(Turn, turn_id)
            await search_svc.index_turn(s, turn)
            turn.prompt = "gamma delta"
            await search_svc.index_turn(s, turn)
            gone = await search_svc.search_turns(s, "alpha")
            found = await search_svc.search_turns(s, "gamma")
            return gone, found
    gone, found = asyncio.run(scenario())
    assert gone == []
    assert len(found) == 1


def test_unindexed_turn_does_not_appear(factory):
    _seed(factory, "not indexed at all")
    async def scenario():
        async with factory() as s:
            return await search_svc.search_turns(s, "indexed")
    assert asyncio.run(scenario()) == []


def test_empty_query_does_not_hit_the_index(factory):
    """An empty box means "not searching" — the UI shows the session list."""
    turn_id = _seed(factory, "some prompt")

    async def scenario():
        async with factory() as s:
            await search_svc.index_turn(s, await s.get(Turn, turn_id))
            return await search_svc.search_turns(s, "")
    assert asyncio.run(scenario()) == []


def test_phrase_search_needs_every_word(factory):
    turn_id = _seed(factory, "the quick brown fox")

    async def scenario():
        async with factory() as s:
            await search_svc.index_turn(s, await s.get(Turn, turn_id))
            both = await search_svc.search_turns(s, "quick fox")
            missing = await search_svc.search_turns(s, "quick elephant")
            return both, missing
    both, missing = asyncio.run(scenario())
    assert len(both) == 1
    assert missing == []


def test_project_filter_follows_the_project_of_the_chat(factory):
    turn_id = _seed(factory, "tune the scheduler")

    async def scenario():
        async with factory() as s:
            turn = await s.get(Turn, turn_id)
            (await s.get(ChatSession, turn.session_id)).project_id = "p1"
            await search_svc.index_turn(s, turn)
            await s.commit()
            mine = await search_svc.search_turns(s, "scheduler", project_id="p1")
            other = await search_svc.search_turns(s, "scheduler", project_id="p2")
            return mine, other
    mine, other = asyncio.run(scenario())
    assert [row["turn_id"] for row in mine] == [turn_id]
    assert other == []
