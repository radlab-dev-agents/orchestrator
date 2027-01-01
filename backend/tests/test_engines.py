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
from app.engines.opencode import OpenCodeEngine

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


def test_claude_text_not_doubled_by_deltas():
    # Deltas stream the same text the assistant block then delivers whole;
    # state.text (stored as turns.result_text) must hold it exactly once.
    events, state = parse_all(ClaudeEngine(), CLAUDE_LINES)
    assert state.text == "Checking files."
    assert [e.payload["text"] for e in events if e.type == "message.delta"] == ["Checking", " files."]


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
    assert state.text == "The repo is clean."
    types = [e.type for e in events]
    assert "reasoning" in types
    assert types.count("tool.call") == 1
    assert types.count("tool.result") == 1
    assert types.count("message") == 1


def test_codex_multiple_agent_messages_join_with_separator():
    lines = [
        {"type": "item.completed", "item": {"id": "i1", "type": "agent_message",
                                             "text": "First part."}},
        {"type": "item.completed", "item": {"id": "i2", "type": "agent_message",
                                             "text": "Second part."}},
    ]
    _, state = parse_all(CodexEngine(), lines)
    assert state.text == "First part.\n\nSecond part."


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


def test_engines_with_fork_cap_build_a_fork_command():
    # Claude: --resume <id> --fork-session
    claude = ClaudeEngine().build_command(
        _req(session_ref="sess-1", engine_opts={"fork": True}))
    assert "--resume" in claude and "sess-1" in claude and "--fork-session" in claude
    assert "--fork-session" not in ClaudeEngine().build_command(_req(session_ref="sess-1"))
    # Codex: `codex exec fork <thread> "prompt"` (config flags still come first)
    codex = CodexEngine().build_command(
        _req(session_ref="thr-9", engine_opts={"fork": True}))
    assert "fork" in codex and codex[codex.index("fork") + 1] == "thr-9"
    assert codex[-1] == "task" and "resume" not in codex
    assert codex.index("fork") > codex.index("-C")
    # OpenCode: -s <session> --fork
    opencode = OpenCodeEngine().build_command(
        _req(session_ref="ses-1", engine_opts={"fork": True}))
    assert "-s" in opencode and "ses-1" in opencode and "--fork" in opencode
    assert "--fork" not in OpenCodeEngine().build_command(_req(session_ref="ses-1"))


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


def _treq(**kw):
    """TurnRequest with the two required fields defaulted (argv tests)."""
    kw.setdefault("user_prompt", kw.get("prompt", "go"))
    kw.setdefault("cwd", "/tmp")
    return TurnRequest(**kw)


# --- Gemini CLI: a realistic stream-json fragment ---------------------------
GEMINI_LINES = [
    {"type": "init", "session_id": "gem-1", "model": "gemini-x"},
    {"type": "message", "role": "assistant", "content": "Checking", "delta": True},
    {"type": "message", "role": "assistant", "content": " files.", "delta": True},
    {"type": "tool_use", "tool_name": "run_shell_command", "tool_id": "t1",
     "parameters": {"command": "ls"}},
    {"type": "tool_result", "tool_id": "t1", "status": "success", "output": "app.py"},
    {"type": "result", "status": "success",
     "stats": {"input_tokens": 30, "output_tokens": 11}},
]


def test_gemini_session_tokens_and_result():
    from app.engines.gemini import GeminiEngine
    events, state = parse_all(GeminiEngine(), GEMINI_LINES)
    types = [e.type for e in events]
    assert state.session_id == "gem-1"
    assert state.tokens_in == 30 and state.tokens_out == 11
    assert state.saw_result is True and state.error == ""
    assert types.count("message.delta") == 2
    assert "tool.call" in types and "tool.result" in types
    assert "turn.completed" in types


def test_gemini_flags_and_presets():
    from app.engines.gemini import GeminiEngine
    eng = GeminiEngine()
    base = _treq(turn_id="t", prompt="go", permission_preset="safe-edit")
    argv = eng.build_command(base)
    assert argv[0] == "gemini" and "--skip-trust" in argv
    assert "--approval-mode" in argv and "yolo" in argv
    argv = eng.build_command(_treq(
        turn_id="t", prompt="go", permission_preset="readonly",
        session_ref="gem-1", model="gemini-x"))
    assert "plan" in argv and argv[argv.index("--resume") + 1] == "gem-1"


# --- Qwen Code: Claude-shaped stream-json fragment --------------------------
QWEN_LINES = [
    {"type": "system", "subtype": "session_start", "session_id": "qw-1",
     "model": "qwen-x"},
    {"type": "assistant", "session_id": "qw-1", "message": {
        "role": "assistant", "content": [
            {"type": "text", "text": "Working on it."},
            {"type": "tool_use", "id": "tu1", "name": "shell",
             "input": {"command": "ls"}},
        ]}},
    {"type": "user", "session_id": "qw-1", "message": {
        "role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "tu1",
             "content": "app.py", "is_error": False}]}},
    {"type": "result", "subtype": "success", "session_id": "qw-1",
     "is_error": False, "result": "Done.",
     "usage": {"input_tokens": 80, "output_tokens": 21}},
]


def test_qwen_session_usage_and_denials():
    from app.engines.qwen import QwenEngine
    events, state = parse_all(QwenEngine(), QWEN_LINES)
    types = [e.type for e in events]
    assert state.session_id == "qw-1"
    assert state.tokens_in == 80 and state.tokens_out == 21
    assert "tool.call" in types and "tool.result" in types
    assert "Working on it." in state.text     # assistant text, not clobbered

    denied = [QWEN_LINES[0],
              {"type": "result", "subtype": "success", "is_error": False,
               "result": "ok", "permission_denials": [{"tool": "shell"}]}]
    _, state2 = parse_all(QwenEngine(), denied)
    assert "denied" in state2.error


def test_qwen_flags_yolo_unless_readonly():
    from app.engines.qwen import QwenEngine
    eng = QwenEngine()
    argv = eng.build_command(_treq(
        turn_id="t", prompt="go", permission_preset="safe-edit"))
    assert argv[0] == "qwen" and "yolo" in argv
    env = eng.build_env(_treq(turn_id="t", prompt="go"))
    assert env.get("QWEN_CODE_SUPPRESS_YOLO_WARNING") == "1"
    argv = eng.build_command(_treq(
        turn_id="t", prompt="go", permission_preset="readonly",
        session_ref="qw-1"))
    assert "plan" in argv and argv[argv.index("--resume") + 1] == "qw-1"


# --- OpenCode: a realistic `opencode run --format json` fragment ------------
OPENCODE_LINES = [
    {"type": "step_start", "timestamp": 1, "sessionID": "ses_1",
     "part": {"type": "step-start", "sessionID": "ses_1", "snapshot": "s"}},
    {"type": "tool_use", "timestamp": 2, "sessionID": "ses_1",
     "part": {"type": "tool", "callID": "c1", "tool": "bash",
              "state": {"status": "completed", "input": {"command": "ls"},
                        "output": "app.py"}}},
    {"type": "text", "timestamp": 3, "sessionID": "ses_1",
     "part": {"type": "text", "text": "Done."}},
    {"type": "step_finish", "timestamp": 4, "sessionID": "ses_1",
     "part": {"type": "step-finish", "reason": "stop",
              "tokens": {"input": 40, "output": 9, "reasoning": 0,
                         "cache": {"read": 5, "write": 0}},
              "cost": 0.004}},
]


def test_opencode_session_cost_and_synthetic_call():
    from app.engines.opencode import OpenCodeEngine
    events, state = parse_all(OpenCodeEngine(), OPENCODE_LINES)
    types = [e.type for e in events]
    assert state.session_id == "ses_1"
    assert state.tokens_in == 45 and state.tokens_out == 9   # input + cache read
    assert state.cost_usd == pytest.approx(0.004)
    assert state.saw_result is True and state.error == ""
    # tool_use arrives finished: the parser synthesizes the call event too.
    assert types.count("session.init") == 1
    assert "tool.call" in types and "tool.result" in types


def test_opencode_flags_prompt_last_and_readonly_note():
    from app.engines.opencode import OpenCodeEngine
    eng = OpenCodeEngine()
    argv = eng.build_command(_treq(
        turn_id="t", prompt="go: fix it", permission_preset="safe-edit",
        session_ref="ses_1", model="anthropic/claude-x", effort="high"))
    assert argv[:2] == ["opencode", "run"]
    assert argv[-1] == "go: fix it"                    # prompt is positional, last
    assert argv[argv.index("-s") + 1] == "ses_1"
    assert argv[argv.index("--variant") + 1] == "high"
    assert "--auto" in argv
    argv = eng.build_command(_treq(
        turn_id="t", prompt="look", permission_preset="readonly"))
    assert "readonly" in argv[-1]                      # prompt-level guard appended


# --- Copilot CLI: the real 1.0.129 envelope format (captured stream) --------
COPILOT_LINES = [
    {"type": "session.start", "id": "e1", "timestamp": "2026-12-24T07:01:10.947Z",
     "data": {"sessionId": "f1d81688-e01d", "selectedModel": "meta-models/x",
              "copilotVersion": "1.0.129"}},
    {"type": "user.message", "id": "e2",
     "data": {"content": "# Task\nAnswer in one sentence.", "messageId": "m0"}},
    {"type": "assistant.turn_start", "id": "e3", "data": {"turnId": "0"}},
    {"type": "assistant.reasoning_delta", "id": "e4", "ephemeral": True,
     "data": {"deltaContent": "Answer"}},
    {"type": "assistant.reasoning_delta", "id": "e5", "ephemeral": True,
     "data": {"deltaContent": " it."}},
    {"type": "assistant.message_start", "id": "e6", "ephemeral": True,
     "data": {"messageId": "m1"}},
    {"type": "assistant.message_delta", "id": "e7", "ephemeral": True,
     "data": {"messageId": "m1", "deltaContent": "I'm"}},
    {"type": "assistant.message_delta", "id": "e8", "ephemeral": True,
     "data": {"messageId": "m1", "deltaContent": " Cop"}},
    {"type": "assistant.message_delta", "id": "e9", "ephemeral": True,
     "data": {"messageId": "m1", "deltaContent": "ilot CLI 1.0.129."}},
    {"type": "tool.execution_start", "id": "e10",
     "data": {"toolCallId": "tc1", "toolName": "bash",
              "arguments": {"command": "ls"}}},
    {"type": "tool.execution_complete", "id": "e11",
     "data": {"toolCallId": "tc1", "success": True, "result": "app.py\n"}},
    {"type": "assistant.message", "id": "e12",
     "data": {"messageId": "m1", "model": "meta-models/x",
              "content": "I'm Copilot CLI 1.0.129.", "outputTokens": 131}},
    {"type": "assistant.turn_end", "id": "e13", "data": {"turnId": "0"}},
    {"type": "result", "id": "e14", "sessionId": "f1d81688-e01d", "exitCode": 0,
     "usage": {"premiumRequests": 0}},
]


def test_copilot_session_text_and_tokens():
    from app.engines.copilot import CopilotEngine
    events, state = parse_all(CopilotEngine(), COPILOT_LINES)
    types = [e.type for e in events]
    assert state.session_id == "f1d81688-e01d"
    assert types.count("message.delta") == 3
    # Token-wise reasoning deltas coalesce into ONE block event.
    assert types.count("reasoning") == 1
    think = next(e for e in events if e.type == "reasoning")
    assert think.payload["text"] == "Answer it."
    assert "tool.call" in types and "tool.result" in types
    assert state.text == "I'm Copilot CLI 1.0.129."   # deltas, not the recap
    assert state.tokens_out == 131
    assert state.saw_result is True and state.error == ""
    call = next(e for e in events if e.type == "tool.call")
    assert call.payload["tool"] == "bash" and call.payload["call_id"] == "tc1"
    result = next(e for e in events if e.type == "tool.result")
    assert result.payload["is_error"] is False
    assert "app.py" in result.payload["text"]


def test_copilot_legacy_flat_schema_still_parses():
    """Older documentation described flat event names; keep accepting them."""
    from app.engines.copilot import CopilotEngine
    lines = [
        {"type": "session_start", "sessionId": "old-1"},
        {"type": "agent_message_chunk", "text": "Hello "},
        {"type": "agent_message_chunk", "text": "world."},
        {"type": "session_complete", "stopReason": "stop",
         "tokensConsumed": 123},
    ]
    _events, state = parse_all(CopilotEngine(), lines)
    assert state.session_id == "old-1"
    assert state.text == "Hello world."
    assert state.tokens_out == 123 and state.saw_result is True


def test_copilot_flags_by_preset():
    from app.engines.copilot import CopilotEngine
    eng = CopilotEngine()
    argv = eng.build_command(_treq(
        turn_id="t", prompt="go", permission_preset="safe-edit"))
    assert argv[0] == "copilot" and "--allow-all-tools" in argv
    assert "--assisted-approval" in argv                # supervised preset
    argv = eng.build_command(_treq(
        turn_id="t", prompt="go", permission_preset="safe-edit",
        model="gpt-5"))
    assert argv[argv.index("--model") + 1] == "gpt-5"
    assert "-m" not in argv
    assert "--model" not in eng.build_command(_treq(
        turn_id="t", prompt="go", permission_preset="safe-edit"))
    argv = eng.build_command(_treq(
        turn_id="t", prompt="go", permission_preset="autonomous",
        session_ref="cop-1"))
    assert "--assisted-approval" not in argv
    assert argv[argv.index("--resume") + 1] == "cop-1"
    argv = eng.build_command(_treq(
        turn_id="t", prompt="go", permission_preset="readonly"))
    assert "--deny-tool" in argv and "--allow-all-tools" not in argv


# --- End-to-end: a real subprocess through the runner (fake `opencode`) -----
FAKE_OPENCODE = '''#!/usr/bin/env python3
import json, sys
if "--version" in sys.argv:
    print("opencode 1.0.0-fake"); sys.exit(0)
lines = [
    {"type": "step_start", "timestamp": 1, "sessionID": "ses_e2e",
     "part": {"type": "step-start", "sessionID": "ses_e2e"}},
    {"type": "text", "timestamp": 2, "sessionID": "ses_e2e",
     "part": {"type": "text", "text": "Hello from fake OpenCode."}},
    {"type": "step_finish", "timestamp": 3, "sessionID": "ses_e2e",
     "part": {"type": "step-finish", "reason": "stop",
              "tokens": {"input": 40, "output": 9,
                         "cache": {"read": 5, "write": 0}},
              "cost": 0.004}},
]
for line in lines:
    print(json.dumps(line), flush=True)
'''


from app_harness import app_env_fixture  # noqa: F401


def test_opencode_turn_end_to_end(app_env, monkeypatch, tmp_path):
    """A one-node flow on the opencode engine: spawn → parse → persisted turn."""
    import os as _os
    import stat as _stat

    import sqlalchemy as sa
    from app import db as db_mod
    from app.models import Agent, Flow, FlowRun, Turn
    from app_harness import make_agent, make_flow, run_app, wait_for_runs

    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    fake = fakebin / "opencode"
    fake.write_text(FAKE_OPENCODE)
    fake.chmod(fake.stat().st_mode | _stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{fakebin}{_os.pathsep}{_os.environ['PATH']}")

    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "OcE2e")
        async with db_mod.session_scope() as s:
            agent_row = await s.get(Agent, agent_id)
            agent_row.engine = "opencode"       # make_agent defaults to demo
        flow_id = await make_flow("oc-flow", {"nodes": [
            {"key": "a1", "kind": "agent", "agent_id": agent_id,
             "prompt": "say hello"}], "edges": []})
        async with db_mod.session_scope() as s:
            flow = await s.get(Flow, flow_id)
            run = FlowRun(flow_id=flow_id, project_id=flow.project_id,
                          status="pending", inputs={}, context={})
            s.add(run)
            await s.flush()
            run_id = run.id
        supervisor.launch(run_id)
        seen = await wait_for_runs([run_id])
        async with db_mod.session_scope() as s:
            turn = (await s.execute(sa.select(Turn))).scalars().first()
            return seen, turn.status, turn.result_text, \
                turn.engine_session_id, turn.tokens_out, turn.cost_usd

    seen, status, text, sess, tokens_out, cost = run_app(monkeypatch, scenario)
    assert seen["final"] == ["succeeded"]
    assert status == "succeeded"
    assert "Hello from fake OpenCode." in (text or "")
    assert sess == "ses_e2e"
    assert tokens_out == 9
    assert cost == pytest.approx(0.004)


# --- End-to-end: a real subprocess through the runner (fake `copilot`) ------
FAKE_COPILOT = '''#!/usr/bin/env python3
import json, sys
if "--version" in sys.argv:
    print("1.0.129"); sys.exit(0)
lines = [
    {"type": "session.start", "id": "e1",
     "data": {"sessionId": "f1d81688-e01d", "selectedModel": "meta-models/x"}},
    {"type": "user.message", "id": "e2", "data": {"content": "hi"}},
    {"type": "assistant.message_delta", "id": "e3", "ephemeral": True,
     "data": {"messageId": "m1", "deltaContent": "I'm"}},
    {"type": "assistant.message_delta", "id": "e4", "ephemeral": True,
     "data": {"messageId": "m1", "deltaContent": " Copilot CLI 1.0.129."}},
    {"type": "assistant.message", "id": "e5",
     "data": {"messageId": "m1", "content": "I'm Copilot CLI 1.0.129.",
              "outputTokens": 131}},
    {"type": "assistant.turn_end", "id": "e6", "data": {"turnId": "0"}},
    {"type": "result", "id": "e7", "sessionId": "f1d81688-e01d", "exitCode": 0},
]
for line in lines:
    print(json.dumps(line), flush=True)
'''


def test_copilot_turn_end_to_end(app_env, monkeypatch, tmp_path):
    """Regression: a real copilot stream must land as visible session text.

    The first adapter was written against the documented flat schema; the
    shipping CLI emits the {type, data} envelope, so turns persisted empty.
    """
    import os as _os
    import stat as _stat

    import sqlalchemy as sa
    from app import db as db_mod
    from app.models import Agent, Flow, FlowRun, Turn
    from app_harness import make_agent, make_flow, run_app, wait_for_runs

    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    fake = fakebin / "copilot"
    fake.write_text(FAKE_COPILOT)
    fake.chmod(fake.stat().st_mode | _stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{fakebin}{_os.pathsep}{_os.environ['PATH']}")

    async def scenario(queue, supervisor):
        agent_id = await make_agent(app_env, "CopE2e")
        async with db_mod.session_scope() as s:
            agent_row = await s.get(Agent, agent_id)
            agent_row.engine = "copilot"       # make_agent defaults to demo
        flow_id = await make_flow("cop-flow", {"nodes": [
            {"key": "a1", "kind": "agent", "agent_id": agent_id,
             "prompt": "say hello"}], "edges": []})
        async with db_mod.session_scope() as s:
            flow = await s.get(Flow, flow_id)
            run = FlowRun(flow_id=flow_id, project_id=flow.project_id,
                          status="pending", inputs={}, context={})
            s.add(run)
            await s.flush()
            run_id = run.id
        supervisor.launch(run_id)
        seen = await wait_for_runs([run_id])
        async with db_mod.session_scope() as s:
            turn = (await s.execute(sa.select(Turn))).scalars().first()
            return seen, turn.status, turn.result_text, \
                turn.engine_session_id, turn.tokens_out

    seen, status, text, sess, tokens_out = run_app(monkeypatch, scenario)
    assert seen["final"] == ["succeeded"]
    assert status == "succeeded"
    assert text == "I'm Copilot CLI 1.0.129."
    assert sess == "f1d81688-e01d"
    assert tokens_out == 131
