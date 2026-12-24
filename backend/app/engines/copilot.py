"""Adapter Copilot CLI (`copilot -p`, JSONL output).

Flag/event state: GitHub's programmatic reference for the Copilot CLI. The
facts this code relies on:
  * `copilot -p "<prompt>" --output-format json [--model M] [--continue |
    --resume[=ID]] [-s/--silent]`; npm package is `@github/copilot`.
    Events: session_start{sessionId} / agent_message_chunk{text} /
    tool_call{tool,args} / tool_result{tool,exitCode,output} /
    session_complete{stopReason,tokensConsumed}. Exit codes 0 / 1 / 2
    (permission denied) / 124 (timeout).
  * Headless runs are DENIED by default: without allow flags, any tool call
    needing approval is refused. `--allow-all-tools` (+ `--allow-all-urls`
    for network, + `--allow-all-paths` for out-of-workspace paths) is the
    unattended mode — and COPILOT_ALLOW_ALL exists as the env equivalent.
    `--allow-tool='shell(git:*)'`/--deny-tool give fine-grained rules.
  * `--assisted-approval` adds a model-based safety review BEFORE tool
    execution in non-interactive mode and overrides --allow-all-tools: it
    is the closest thing to a supervised preset, so safe-edit/network map
    to allow-all + assisted-approval. autonomous/allow_dangerous =>
    allow-all without the review. readonly => deny edits/shell via
    --deny-tool (the CLI denies the call, the turn still completes).
  * `--trust-folder` only matters outside a trusted workspace; the
    orchestrator spawns inside the user's own dirs. It conflicts with
    --resume, so it is emitted only for a fresh session — and kept out
    entirely: an untrusted-folder Copilot run fails loudly, which beats a
    silent flag fight. Users can add it via engine_opts.extra_args.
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
                           "--output-format", "json", "-s"]
        if req.model:
            argv += ["-m", req.model]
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
    def parse_line(self, line: str, state: ParserState) -> list[NormalizedEvent]:
        obj = as_obj(line)
        if obj is None:
            return []
        kind = obj.get("type", "")

        if kind == "session_start":
            state.session_id = obj.get("sessionId") or state.session_id
            return [NormalizedEvent("session.init", {
                "session_id": state.session_id,
                "model": obj.get("model"),
            }, raw_type="session_start")]

        if kind == "user_message":
            return []                     # the prompt echo

        if kind == "agent_message_chunk":
            text = obj.get("text") or ""
            if not text:
                return []
            state.text_parts.append(text)
            return [NormalizedEvent("message.delta", {"text": text},
                                    raw_type="agent_message_chunk")]

        if kind == "tool_call":
            return [NormalizedEvent("tool.call", {
                "call_id": obj.get("toolCallId") or obj.get("id"),
                "tool": obj.get("tool") or "tool",
                "input": truncate(obj.get("args") or obj.get("input")),
            }, raw_type="tool_call")]

        if kind == "tool_result":
            exit_code = obj.get("exitCode")
            return [NormalizedEvent("tool.result", {
                "call_id": obj.get("toolCallId") or obj.get("id"),
                "tool": obj.get("tool"),
                "is_error": exit_code not in (0, None),
                "exit_code": exit_code,
                "text": truncate(obj.get("output") or ""),
            }, raw_type="tool_result")]

        if kind == "session_complete":
            state.saw_result = True
            consumed = obj.get("tokensConsumed")
            if isinstance(consumed, (int, float)) and consumed > 0:
                state.tokens_out += int(consumed)
            reason = str(obj.get("stopReason") or "")
            failed = reason.strip().lower() not in ("", "stop", "completed",
                                                     "success", "end_turn")
            if failed:
                state.error = f"copilot stopped: {reason}"
            return [NormalizedEvent("turn.completed", {
                "status": "error" if failed else "success",
                "usage": {"tokens_consumed": consumed},
                "cost_usd": None,
                "session_id": state.session_id,
            }, raw_type="session_complete")]

        return []
