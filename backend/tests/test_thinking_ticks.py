"""Claude Code's empty `thinking_tokens` events: not stored any more, not sent from older chats."""
from __future__ import annotations

import json

import pytest
from app import db as db_mod
from app.config import settings
from app.engines.base import THINKING_TICK, ParserState
from app.engines.claude import ClaudeEngine
from app.models import ChatSession, RunEvent, Turn
from app_harness import app_env_fixture, make_agent, run_app  # noqa: F401
from test_decide_links import client


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "auth_token", "")


def parse(obj):
    return ClaudeEngine().parse_line(json.dumps(obj), ParserState())


def test_ticks_are_dropped_and_the_thinking_itself_stays():
    assert parse({"type": "system", "subtype": "thinking_tokens"}) == []
    thought = parse({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "hm"}]}})
    assert [(e.type, e.payload["text"]) for e in thought] == [("reasoning", "hm")]
    assert [e.type for e in parse({"type": "system", "subtype": "status"})] == ["info"]
    assert THINKING_TICK == "system/thinking_tokens"


def test_an_older_chat_is_sent_without_them(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        agent = await make_agent(app_env, "A")
        async with db_mod.session_scope() as s:
            chat = ChatSession(agent_id=agent, title="Old")
            s.add(chat)
            await s.flush()
            turn = Turn(session_id=chat.id, prompt="hi", status="succeeded")
            s.add(turn)
            await s.flush()
            for seq, (kind, raw) in enumerate([("info", THINKING_TICK), ("reasoning", "assistant/thinking"),
                                               ("info", THINKING_TICK), ("info", ""), ("message", "x")], 1):
                s.add(RunEvent(turn_id=turn.id, seq=seq, type=kind, raw_type=raw, payload={}))
            turn_id = turn.id
        async with client() as http:
            events = (await http.get(f"/api/turns/{turn_id}/events")).json()
        assert [e["seq"] for e in events] == [2, 4, 5]
    run_app(monkeypatch, scenario)
