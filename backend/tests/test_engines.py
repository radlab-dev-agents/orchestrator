"""Parser tests on JSONL fixtures — no real CLI is started.

This is the most important test suite in the project: the stream format changes
between CLI versions, and the parser is the only place that can notice it.
"""
from __future__ import annotations

import json

import pytest
from app.engines.base import ParserState, TurnRequest, compose_prompt
from app.engines.claude import ClaudeEngine
from app.engines.codex import CodexEngine

# --- Claude: a realistic stream-json fragment --------------------------------
CLAUDE_LINES = [
    {"type": "system", "subtype": "init", "session_id": "sess-1", "model": "claude-x",
     "tools": ["Read", "Bash"], "cwd": "/tmp/proj"},
    {"type": "stream_event", "event": {"type": "content_block_delta",
                                       "delta": {"type": "text_delta", "text": "Checking"}}},
    {"type": "stream_event", "event": {"type": "content_block_delta",
                                       "delta": {"type": "text_delta", "text": " files."}}},
    {"type": "assistant", "session_id": "sess-1", "message": {
        "role": "assistant", "content": [
            {"type": "text", "text": "Checking files."},
            {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": "ls"}},
        ], "usage": {"input_tokens": 12, "output_tokens": 5}}},
    {"type": "user", "session_id": "sess-1", "message": {
        "role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "tu1",
             "content": [{"type": "text", "text": "app.py\nREADME.md"}]}]}},
    {"type": "result", "subtype": "success", "session_id": "sess-1",
     "result": "Done.", "total_cost_usd": 0.0123, "num_turns": 2,
     "usage": {"input_tokens": 100, "output_tokens": 42}},
]

# --- Codex: a realistic `codex exec --json` fragment ------------------------
CODEX_LINES = [
    {"type": "thread.started", "thread_id": "thr-9"},
    {"type": "turn.started"},
    {"type": "item.completed", "item": {"id": "i1", "type": "reasoning",
                                        "text": "First I will check the repo."}},
    {"type": "item.started", "item": {"id": "i2", "type": "command_execution",
                                      "command": "git status"}},
    {"type": "item.completed", "item": {"id": "i2", "type": "command_execution",
                                        "command": "git status", "exit_code": 0,
                                        "aggregated_output": "clean"}},
    {"type": "item.completed", "item": {"id": "i3", "type": "agent_message",
                                        "text": "The repo is clean."}},
    {"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 9}},
]


def parse_all(engine, lines, state=None):
    state = state or ParserState()
    events = []
    for line in lines:
        events.extend(engine.parse_line(json.dumps(line), state))
    return events, state


def test_claude_session_id_and_cost():
    _events, state = parse_all(ClaudeEngine(), CLAUDE_LINES)
    assert state.session_id == "sess-1"
    assert state.cost_usd == pytest.approx(0.0123)
    assert state.tokens_out == 42
    assert state.saw_result is True
    assert state.error == ""
    assert "Checking files." in state.text


def test_claude_event_types():
    events, _ = parse_all(ClaudeEngine(), CLAUDE_LINES)
    types = [e.type for e in events]
    assert "session.init" in types
    assert types.count("message.delta") == 2
    assert "tool.call" in types
    assert "tool.result" in types
    assert "turn.completed" in types
    tool_call = next(e for e in events if e.type == "tool.call")
    assert tool_call.payload["tool"] == "Bash"
    tool_result = next(e for e in events if e.type == "tool.result")
    assert "app.py" in tool_result.payload["text"]


def test_claude_error_result():
    lines = [{"type": "result", "subtype": "error_max_turns", "session_id": "s",
              "is_error": True, "result": "limit tur"}]
    _, state = parse_all(ClaudeEngine(), lines)
    assert "limit" in state.error


def test_codex_thread_id_and_usage():
    events, state = parse_all(CodexEngine(), CODEX_LINES)
    assert state.session_id == "thr-9"
    assert state.tokens_in == 50
    assert state.tokens_out == 9
    types = [e.type for e in events]
    assert "reasoning" in types
    assert types.count("tool.call") == 1
    assert types.count("tool.result") == 1
    assert types.count("message") == 1


def test_codex_turn_failed():
    lines = [{"type": "turn.failed", "error": {"message": "sandbox refused"}}]
    _, state = parse_all(CodexEngine(), lines)
    assert "sandbox" in state.error


def test_unknown_and_garbage_lines_are_ignored():
    for engine in (ClaudeEngine(), CodexEngine()):
        state = ParserState()
        assert engine.parse_line("this is not json", state) == []
        assert engine.parse_line('{"type":"nonsense"}', state) == []


# --- command construction ---------------------------------------------------
def _req(**kwargs):
    base = {"turn_id": "t1", "prompt": "task", "user_prompt": "task", "cwd": "/tmp"}
    base.update(kwargs)
    return TurnRequest(**base)


def test_claude_command_flags():
    argv = ClaudeEngine().build_command(_req(model="claude-x", new_session_id="uuid-1"))
    assert argv[0] == "claude"
    assert "-p" in argv
    assert "--output-format" in argv and "stream-json" in argv
    assert "--session-id" in argv and "uuid-1" in argv
    # Without a permission host the process must never hang:
    assert "--permission-prompts" in argv and "none" in argv


def test_claude_resume_overrides_new_session():
    argv = ClaudeEngine().build_command(_req(session_ref="sess-1", new_session_id="uuid-2"))
    assert "--resume" in argv and "sess-1" in argv
    assert "--session-id" not in argv


def test_claude_readonly_blocks_writes():
    argv = ClaudeEngine().build_command(_req(permission_preset="readonly"))
    joined = " ".join(argv)
    assert "--disallowedTools" in joined
    assert "Write" in joined


def test_codex_flags_before_resume():
    argv = CodexEngine().build_command(
        _req(session_ref="thr-9", permission_preset="network"))
    assert argv[:2] == ["codex", "exec"]
    assert "--json" in argv
    assert "workspace-write" in argv
    assert any("network_access=true" in a for a in argv)
    # crucial: `resume` must come AFTER the configuration flags
    assert argv.index("resume") > argv.index("-C")


def test_codex_autonomous_requires_permission():
    blocked = CodexEngine().build_command(_req(permission_preset="autonomous",
                                               allow_dangerous=False))
    assert "--yolo" not in blocked
    allowed = CodexEngine().build_command(_req(permission_preset="autonomous",
                                               allow_dangerous=True))
    assert "--yolo" in allowed


def test_compose_prompt_order():
    text = compose_prompt("You are a reviewer.", "Standards: PEP8.", "Review the changes.")
    assert text.index("You are a reviewer") < text.index("Standards") < text.index("Review the changes")
