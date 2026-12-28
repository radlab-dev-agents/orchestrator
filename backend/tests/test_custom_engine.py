"""The `custom` engine — a shell command defined per agent (D4)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.engines import registry
from app.engines.base import ParserState, TurnRequest
from app.engines.custom import CustomEngine


def make_request(**kwargs) -> TurnRequest:
    base = {"turn_id": "t1", "prompt": "say hello", "user_prompt": "say hello",
            "cwd": "/tmp", "permission_preset": "safe-edit", "max_turns": 5}
    base.update(kwargs)
    return TurnRequest(**base)


def test_command_is_built_with_placeholders():
    engine = CustomEngine()
    argv = engine.build_command(make_request(
        engine_opts={"command": "mycli --prompt {prompt} --model {model}"}))
    assert argv[:2] == ["sh", "-c"]
    # the prompt arrives shell-quoted, never re-split
    assert "'say hello'" in argv[2]
    assert "--model" in argv[2]


def test_missing_command_fails_with_a_clear_message():
    engine = CustomEngine()
    try:
        engine.build_command(make_request(engine_opts={}))
    except ValueError as exc:
        assert "command" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_env_carries_prompt_and_session_ref():
    engine = CustomEngine()
    env = engine.build_env(make_request(
        engine_opts={"command": "x"}, session_ref="sess-9",
        output_schema={"type": "object"}))
    assert env["SYQENZA_PROMPT"] == "say hello"
    assert env["SYQENZA_SESSION_REF"] == "sess-9"
    assert json.loads(env["SYQENZA_OUTPUT_SCHEMA"]) == {"type": "object"}


def test_jsonl_lines_follow_the_demo_convention():
    engine = CustomEngine()
    state = ParserState()
    events = engine.parse_line(
        json.dumps({"type": "turn.completed", "structured_output": {"answer": 42}}),
        state)
    assert events and events[0].type == "turn.completed"
    assert state.saw_result is True
    assert state.structured_output == {"answer": 42}


def test_plain_text_streams_as_text():
    engine = CustomEngine()
    state = ParserState()
    events = engine.parse_line("just some output", state)
    assert [e.type for e in events] == ["message.delta"]
    assert "just some output" in state.text_parts[0]


def test_the_registry_lists_custom_always():
    import asyncio
    assert "custom" in registry.engine_names()
    statuses = {s.name: s for s in asyncio.run(registry.discover())}
    assert "custom" in statuses
    assert statuses["custom"].installed is True
    assert asyncio.run(registry.engine_version("custom")) == "per-agent"
