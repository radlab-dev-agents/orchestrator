"""Managing the "remember for this session" approval rules (D7).

The list endpoint joins the session title so the UI can show where a rule
lives; the delete endpoint forgets one rule without touching the session.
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

from app.api.routes import approvals as approvals_mod
from app.db import Base
from app.models import Agent, ApprovalRule, ChatSession


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'rules.db'}")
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
    monkeypatch.setattr(approvals_mod, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


def _seed(factory, tool: str = "Bash") -> str:
    async def scenario():
        async with factory() as s:
            agent = Agent(name="A", slug="a-rules", engine="demo")
            s.add(agent)
            await s.flush()
            session = ChatSession(agent_id=agent.id, title="Review chat")
            s.add(session)
            await s.flush()
            rule = ApprovalRule(session_id=session.id, tool_name=tool,
                                decision="allow")
            s.add(rule)
            await s.flush()
            await s.commit()
            return rule.id, session.id
    rule_id, session_id = asyncio.run(scenario())
    _seed.session_id = session_id
    return rule_id


def test_rules_are_listed_with_their_session(env):
    factory = env
    rule_id = _seed(factory)

    async def scenario():
        return await approvals_mod.list_approval_rules()
    rows = asyncio.run(scenario())
    assert len(rows) == 1
    assert rows[0]["id"] == rule_id
    assert rows[0]["tool_name"] == "Bash"
    assert rows[0]["decision"] == "allow"
    assert rows[0]["session_title"] == "Review chat"


def test_rules_can_be_filtered_by_session(env):
    factory = env
    _seed(factory)
    session_id = _seed.session_id

    async def scenario():
        hit = await approvals_mod.list_approval_rules(session_id=session_id)
        miss = await approvals_mod.list_approval_rules(session_id="other")
        return hit, miss
    hit, miss = asyncio.run(scenario())
    assert len(hit) == 1 and miss == []


def test_delete_forgets_exactly_one_rule(env):
    factory = env
    rule_id = _seed(factory)

    async def scenario():
        result = await approvals_mod.delete_approval_rule(rule_id)
        remaining = await approvals_mod.list_approval_rules()
        with pytest.raises(HTTPException) as exc:
            await approvals_mod.delete_approval_rule(rule_id)
        return result, remaining, exc.value.status_code
    result, remaining, status = asyncio.run(scenario())
    assert result == {"ok": True}
    assert remaining == []
    assert status == 404
