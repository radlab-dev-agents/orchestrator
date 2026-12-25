"""Adapter Muse CLI (`copilot -p`, JSONL output).

Flag/event state: captured from real copilot 1.0.129 runs and cross-checked
against an independent adapter's findings (vincent issue #857, CLI 1.0.61/
1.0.105). The facts this code relies on:
  * `copilot -p "<prompt>" --output-format json [--model M] [--continue |
    --resume[=ID]] [-s/--silent]`; npm package is `@github/copilot`.
    (Older documentation described a flatter event schema —
    agent_message_chunk & friends — which the shipping CLI does not emit;
    the parser below also accepts those names for older builds.)
  * Real format: one JSON envelope per line, {type, data, id, timestamp,
    parentId, ephemeral?}. The answer streams as
    assistant.message_start / assistant.message_delta{deltaContent} /
    assistant.message{content, outputTokens?, model}; tools as
    tool.execution_start{toolCallId, toolName, arguments} and
    tool.execution_complete{toolCallId, success, result|error}. The session
    id arrives on session.start{sessionId, selectedModel} and again on the
    terminal {"type":"result", "sessionId", "exitCode", "usage"} line,
    which has NO data field. Exit codes 0 / 1 / 2 (permission denied) /
    124 (timeout).
  * Reasoning streams as assistant.reasoning_delta{deltaContent} — one
    event per TOKEN. The session view renders one block per `reasoning`
    event (like Claude Code's whole thinking blocks), so the adapter
    coalesces consecutive deltas and emits a single `reasoning` event when
    the reasoning phase ends (just before the next message/tool/result).
    The full assistant.reasoning recap is used only when no deltas came.
  * Headless runs are DENIED by default: without allow flags, any tool call
    needing approval is refused. `--allow-all-tools` (+ `--allow-all-urls`
    for network, + `--allow-all-paths` for out-of-workspace paths) is the
    unattended mode — and COPILOT_ALLOW_ALL exists as the env equivalent.
    `--allow-tool='shell(git:*)'`/--deny-tool give fine-grained rules.
    (Do NOT set COPILOT_ALLOW_ALL=true: on 1.0.105 exactly "true" also
    trusts the working directory, loading its skills/plugins/MCP/hooks.)
  * `--assisted-approval` adds a model-based safety review BEFORE tool
    execution in non-interactive mode and overrides --allow-all-tools: it
    is the closest thing to a supervised preset, so safe-edit/network map
    to allow-all + assisted-approval. autonomous/allow_dangerous =>
    allow-all without the review. readonly => deny edits/shell via
    --deny-tool (the CLI denies the call, the turn still completes).
  * `--trust-folder` only matters outside a trusted workspace; the
    orchestrator spawns inside the user's own dirs. It conflicts with
    --resume, so it is kept out entirely: an untrusted-folder Copilot run
    fails loudly, which beats a silent flag fight. Users can add it via
    engine_opts.extra_args.
"""
from __future__ import annotations

from typing import ClassVar

from .base import (
    NormalizedEvent,
    ParserState,
    TurnRequest,
    as_obj,
    compose_env,
    truncate,
)

# Fine-grained deny rules for the readonly preset. Patterns follow the
# CLI's tool grammar: shell(<cmd-prefix>) and the write/edit tools.
_READONLY_DENY: list[str] = [
    "shell", "edit", "create", "write", "apply_patch",
]


def _tool_text(value) -> str:
    """Tool result/error payload as text (string, or structured blob)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("content", "output", "text", "message"):
            if isinstance(value.get(key), str):
                return value[key]
    return str(value)


class CopilotEngine:
    name = "copilot"
    label = "Copilot CLI"
    caps: ClassVar[dict[str, bool]] = {
        "resume": True, "fork": False, "approvals": False,
        "partial_stream": True, "cost": False, "structured_output": False,
    }

    # ------------------------------------------------------------------ argv
    def build_command(self, req: TurnRequest) -> list[str]:
        opts = req.engine_opts or {}
        argv: list[str] = [opts.get("binary", "copilot"), "-p", req.prompt,
                           "--output-format", "json", "-s", "--no-auto-update"]
        if req.model:
            argv += ["--model", req.model]
        if req.session_ref:
            argv += ["--resume", req.session_ref]
        # Permission preset -> allow/deny flags (see the module docstring).
        preset = req.permission_preset
        if preset == "readonly":
            for tool in _READONLY_DENY:
                argv += ["--deny-tool", tool]
        else:
            argv.append("--allow-all-tools")
            if preset == "network" or req.allow_dangerous:
                argv.append("--allow-all-urls")
            if req.allow_dangerous:
                argv.append("--allow-all-paths")
            if preset in ("safe-edit", "network") and not req.allow_dangerous:
                argv.append("--assisted-approval")
        for extra in opts.get("extra_args") or []:
            argv.append(str(extra))
        return argv

    def build_env(self, req: TurnRequest) -> dict[str, str]:
        return compose_env(req, {"NO_COLOR": "1"})

    # ---------------------------------------------------------------- parser
    def _flush_reasoning(self, state: ParserState) -> list[NormalizedEvent]:
        """Emit the buffered reasoning deltas as one block (see docstring)."""
        parts = getattr(state, "_cop_reasoning_parts", None)
        if not parts:
            return []
        state._cop_reasoning_parts = []              # dynamic attr (no __slots__)
        text = "".join(parts)
        if not text.strip():
            return []
        return [NormalizedEvent("reasoning", {
            "text": truncate(text, 1500), "source": "copilot-reasoning",
        }, raw_type="assistant.reasoning")]

    def parse_line(self, line: str, state: ParserState) -> list[NormalizedEvent]:
        obj = as_obj(line)
        if obj is None:
            return []
        kind = obj.get("type", "")
        data = obj.get("data") if isinstance(obj.get("data"), dict) else {}

        # The terminal result line (and some builds' other lines) carry the
        # session id at the top level, outside `data`.
        if obj.get("sessionId") and not state.session_id:
            state.session_id = obj["sessionId"]

        if kind in ("session.start", "session_start"):
            state.session_id = data.get("sessionId") or obj.get("sessionId") \
                or state.session_id
            events = self._flush_reasoning(state)
            events.append(NormalizedEvent("session.init", {
                "session_id": state.session_id,
                "model": data.get("selectedModel") or obj.get("model"),
            }, raw_type=kind))
            return events

        if kind == "assistant.reasoning_delta":
            text = data.get("deltaContent") or ""
            if text:
                parts = getattr(state, "_cop_reasoning_parts", None)
                if parts is None:
                    parts = state._cop_reasoning_parts = []
                parts.append(text)
            return []                     # flushed when the phase ends

        if kind == "assistant.reasoning":
            # Full recap after the deltas: the coalesced block replaces it.
            # Only when no deltas arrived does the recap carry the text.
            text = data.get("content") or ""
            if getattr(state, "_cop_reasoning_parts", None):
                return self._flush_reasoning(state)
            if not text:
                return []
            return [NormalizedEvent("reasoning", {
                "text": truncate(text, 1500), "source": "copilot-reasoning",
            }, raw_type=kind)]

        if kind == "assistant.message_delta":
            events = self._flush_reasoning(state)
            text = data.get("deltaContent") or ""
            if text:
                state.text_parts.append(text)
                events.append(NormalizedEvent("message.delta", {"text": text},
                                              raw_type=kind))
            return events

        if kind == "assistant.message":
            events = self._flush_reasoning(state)
            tokens = data.get("outputTokens")
            if isinstance(tokens, (int, float)) and tokens > 0:
                state.tokens_out += int(tokens)
            content = data.get("content") or ""
            # Deltas normally already streamed this exact text; adopt the
            # full message only when it adds something new (no deltas, or a
            # later message in the same turn).
            if content and content not in "".join(state.text_parts):
                state.text_parts.append(content)
                events.append(NormalizedEvent("message", {
                    "role": "assistant", "text": content}, raw_type=kind))
            return events

        if kind == "agent_message_chunk":            # older documented schema
            events = self._flush_reasoning(state)
            text = obj.get("text") or data.get("text") or ""
            if text:
                state.text_parts.append(text)
                events.append(NormalizedEvent("message.delta", {"text": text},
                                              raw_type=kind))
            return events

        if kind in ("tool.execution_start", "tool_call"):
            events = self._flush_reasoning(state)
            events.append(NormalizedEvent("tool.call", {
                "call_id": data.get("toolCallId") or obj.get("toolCallId")
                           or obj.get("id"),
                "tool": data.get("toolName") or obj.get("tool") or "tool",
                "input": truncate(data.get("arguments")
                                  or obj.get("args") or obj.get("input")),
            }, raw_type=kind))
            return events

        if kind in ("tool.execution_complete", "tool_result"):
            exit_code = data.get("exitCode", obj.get("exitCode"))
            success = data.get("success", obj.get("success"))
            is_error = (success is False) or exit_code not in (0, None)
            payload = data.get("result")
            if payload is None:
                payload = data.get("error", obj.get("output"))
            events = self._flush_reasoning(state)
            events.append(NormalizedEvent("tool.result", {
                "call_id": data.get("toolCallId") or obj.get("toolCallId")
                           or obj.get("id"),
                "tool": data.get("toolName") or obj.get("tool"),
                "is_error": bool(is_error),
                "exit_code": exit_code,
                "text": truncate(_tool_text(payload)),
            }, raw_type=kind))
            return events

        if kind in ("result", "session_complete"):
            events = self._flush_reasoning(state)
            state.saw_result = True
            if obj.get("sessionId"):
                state.session_id = obj["sessionId"]
            # Legacy schema: session_complete reported a token total.
            consumed = obj.get("tokensConsumed") or data.get("tokensConsumed")
            if isinstance(consumed, (int, float)) and consumed > 0 \
                    and not state.tokens_out:
                state.tokens_out = int(consumed)
            exit_code = obj.get("exitCode", data.get("exitCode"))
            reason = str(obj.get("stopReason") or data.get("stopReason") or "")
            failed = (isinstance(exit_code, int) and exit_code != 0) or (
                exit_code is None and reason.strip().lower() not in (
                    "", "stop", "completed", "success", "end_turn"))
            if failed:
                detail = reason or f"copilot exited with code {exit_code}"
                state.error = detail if exit_code is None \
                    else f"copilot stopped: {detail}"
            usage = obj.get("usage") or data.get("usage")
            events.append(NormalizedEvent("turn.completed", {
                "status": "error" if failed else "success",
                "usage": usage,
                "cost_usd": None,
                "session_id": state.session_id,
            }, raw_type=kind))
            return events

        # user.message (the prompt echo), session.*, model.*, instruction.*,
        # assistant.turn_start/end, assistant.idle, usage checkpoints: the
        # timeline does not need them (and must not flush reasoning early —
        # model.call boundaries sit inside one reasoning phase).
        return []
