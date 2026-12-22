"""Parser tests on JSONL fixtures — no real CLI is started.

This is the most important test suite in the project: the stream format changes
between CLI versions, and the parser is the only place that can notice it.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from app.engines import codex as codex_mod
from app.engines.base import NormalizedEvent, ParserState, TurnRequest, compose_prompt
from app.engines.claude import ClaudeEngine
from app.engines.codex import (
    CodexEngine,
    RolloutTail,
    reasoning_text,
    tail_rollout_reasoning,
)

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


def test_compose_prompt_skips_a_role_the_task_already_carries():
    # the flow canvas copies the agent's prompt into the node's own text
    task = "You are a reviewer.\n\nReview the changes."
    text = compose_prompt("You are a reviewer.", "Standards: PEP8.", task)
    assert text.count("You are a reviewer") == 1
    assert "# Role and rules" not in text
    assert "# Additional context" in text


# --- Codex reasoning text + rollout tailer ----------------------------------
def test_reasoning_text_shapes():
    assert reasoning_text({"text": "plain"}) == "plain"
    assert reasoning_text({"summary": [{"type": "summary_text", "text": "one"},
                                       {"type": "summary_text", "text": "two"}]}) \
        == "one\n\ntwo"
    assert reasoning_text({"summary_text": ["a", "b"]}) == "a\n\nb"
    # the shape a router actually sends: empty summary_text + populated raw_content
    assert reasoning_text({"summary_text": [], "raw_content": ["raw thought"]}) \
        == "raw thought"
    assert reasoning_text({"content": [{"type": "reasoning_text", "text": "ct"}]}) == "ct"
    assert reasoning_text({}) == ""
    assert reasoning_text({"text": "  ", "summary_text": []}) == ""


def test_codex_reasoning_raw_content():
    lines = [{"type": "thread.started", "thread_id": "thr-10"},
             {"type": "item.completed", "item": {"id": "r1", "type": "reasoning",
                                                 "summary_text": [],
                                                 "raw_content": ["deep thought"]}}]
    events, _ = parse_all(CodexEngine(), lines)
    reasoning = next(e for e in events if e.type == "reasoning")
    assert reasoning.payload["text"] == "deep thought"


def _rollout_line(item_id: str, raw_content: list[str]) -> str:
    return json.dumps({"type": "event_msg", "payload": {
        "type": "item_completed",
        "item": {"type": "Reasoning", "id": item_id,
                 "summary_text": [], "raw_content": raw_content}}})


def _make_session(tmp_path, thread_id: str):
    session_dir = tmp_path / "sessions" / "2026" / "12" / "18"
    session_dir.mkdir(parents=True, exist_ok=True)
    rollout = session_dir / f"rollout-2026-12-18T00-00-00-{thread_id}.jsonl"
    return rollout


def test_tailer_skips_history_and_dedupes(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(codex_mod, "ROLLOUT_POLL_S", 0.05)
    monkeypatch.setattr(codex_mod, "ROLLOUT_DISCOVERY_S", 2.0)
    rollout = _make_session(tmp_path, "thr-42")
    rollout.write_text(_rollout_line("old", ["history thought"]) + "\n", encoding="utf-8")

    collected = []
    warnings = []

    async def collect(event):
        collected.append(event)

    async def drive():
        stop = asyncio.Event()
        task = asyncio.create_task(tail_rollout_reasoning("thr-42", collect, stop, warnings))
        await asyncio.sleep(0.3)
        with rollout.open("a", encoding="utf-8") as fh:
            fh.write(_rollout_line("r1", ["live thought"]) + "\n")
            fh.write(_rollout_line("r1", ["live thought"]) + "\n")
        await asyncio.sleep(0.3)
        stop.set()
        await task

    asyncio.run(drive())
    assert [e.payload["text"] for e in collected] == ["live thought"]
    assert warnings == []


def test_tailer_warns_when_no_rollout(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(codex_mod, "ROLLOUT_POLL_S", 0.05)
    monkeypatch.setattr(codex_mod, "ROLLOUT_DISCOVERY_S", 0.2)
    warnings = []

    async def collect(event):
        pass

    async def drive():
        await tail_rollout_reasoning("thr-42", collect, asyncio.Event(), warnings)

    asyncio.run(drive())
    assert any("no rollout file" in warning for warning in warnings)


# --- reasoning stays above the answer it led to --------------------------------
def _ordering(tail, events):
    seen = []

    async def emit(event):
        seen.append((event.type, event.payload.get("text")))

    asyncio.run(tail.forward(events, emit))
    return seen


def test_rollout_reasoning_is_drained_before_the_stdout_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    rollout = _make_session(tmp_path, "thr-new")
    tail = RolloutTail(new_thread=True)
    tail.attach("thr-new")
    rollout.write_text(_rollout_line("r1", ["why"]) + "\n", encoding="utf-8")
    answer = NormalizedEvent("message", {"text": "answer"})
    # the background poll has not run: the answer still comes second
    assert _ordering(tail, [answer]) == [("reasoning", "why"), ("message", "answer")]


def test_a_resumed_thread_skips_what_was_there_before_the_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    rollout = _make_session(tmp_path, "thr-old")
    rollout.write_text(_rollout_line("r0", ["history"]) + "\n", encoding="utf-8")
    tail = RolloutTail("thr-old")                  # built before the CLI starts
    with rollout.open("a", encoding="utf-8") as fh:
        fh.write(_rollout_line("r1", ["fresh"]) + "\n")
        fh.write(_rollout_line("r2", ["half"])[:20])          # still being written
    assert _ordering(tail, []) == [("reasoning", "fresh")]
    with rollout.open("a", encoding="utf-8") as fh:
        fh.write(_rollout_line("r2", ["half"])[20:] + "\n")
    assert _ordering(tail, []) == [("reasoning", "half")]


def test_reasoning_both_streams_carry_is_shown_once(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    rollout = _make_session(tmp_path, "thr-dup")
    tail = RolloutTail("thr-dup", new_thread=True)
    rollout.write_text(_rollout_line("r1", ["same"]) + "\n", encoding="utf-8")
    stdout = NormalizedEvent("reasoning", {"text": "same"})
    assert _ordering(tail, [stdout]) == [("reasoning", "same")]
    # a second, identical thought is a new one — stdout first this time
    assert _ordering(tail, [stdout]) == [("reasoning", "same")]
    with rollout.open("a", encoding="utf-8") as fh:
        fh.write(_rollout_line("r2", ["same"]) + "\n")
    assert _ordering(tail, []) == []


def test_claude_init_after_a_hook_line_and_error_list():
    events, state = parse_all(ClaudeEngine(), [
        {"type": "system", "subtype": "hook_started", "session_id": "s1"},
        {"type": "system", "subtype": "init", "session_id": "s1", "model": "m"},
        {"type": "result", "subtype": "error_during_execution", "is_error": True,
         "errors": ["No conversation found with session ID: s1"]},
    ])
    assert [e.payload["session_id"] for e in events if e.type == "session.init"] == ["s1"]
    assert state.error == "No conversation found with session ID: s1"
