"""Adapter OpenCode (`opencode run --format json`, JSONL events).

Flag/event state: opencode CLI reference and captured runs. The facts this
code relies on:
  * `opencode run [--format json] [-m provider/model] [-s <session>] [--fork]
    [--auto | --dangerously-skip-permissions] "<prompt>"`. The prompt is
    POSITIONAL and last. The session id (ses_...) rides on every event's
    `sessionID` field (part of the envelope, present in v1).
  * Events: {type, timestamp, sessionID, part} with part types step-start /
    text / tool / step-finish / error(reason "stop"|"tool-calls"). A
    `tool_use` event is emitted only when the tool FINISHES (part.state has
    status/input/output) — there is no call-start event, so the adapter
    synthesizes a call event from the finished payload for the UI.
  * Permissions: `--auto` approves everything the config doesn't deny (the
    designed CI mode); `--dangerously-skip-permissions` skips even the
    deny rules. There is no headless-safe read-only mode, so `readonly`
    maps to `--auto` plus an appended instruction not to edit files — a
    prompt-level guard, weaker than a hard deny but the honest limit of
    the CLI. autonomous => --auto; allow_dangerous => skip-permissions.
  * Some builds omit the final step_finish after the last text part, so
    cost/tokens are accumulated across ALL steps and a clean exit plus
    non-empty text is treated as success. stdin is DEVNULL in the runner
    (a session attached to a live terminal can block waiting for input).
  * `--variant <name>` is OpenCode's provider-specific reasoning-strength
    knob; the orchestrator's generic effort levels don't map onto vendor
    variants, so `effort` is passed through verbatim when set (percived as
    "low"/"medium"/"high" on many providers).
"""
from __future__ import annotations

from typing import Any, ClassVar

from .base import (
    NormalizedEvent,
    ParserState,
    TurnRequest,
    as_obj,
    compose_env,
    truncate,
)

_READONLY_NOTE = ("\n\n[Orchestrator permission preset: readonly — do not modify "
                  "or create any files, and do not run commands that change "
                  "state; answer with your findings instead.]")


class OpenCodeEngine:
    name = "opencode"
    label = "OpenCode"
    caps: ClassVar[dict[str, bool]] = {
        "resume": True, "fork": True, "approvals": False,
        "partial_stream": True, "cost": True, "structured_output": False,
    }

    # ------------------------------------------------------------------ argv
    def build_command(self, req: TurnRequest) -> list[str]:
        opts = req.engine_opts or {}
        prompt = req.prompt
        if req.permission_preset == "readonly":
            prompt += _READONLY_NOTE
        argv: list[str] = [opts.get("binary", "opencode"), "run",
                           "--format", "json"]
        if req.model:
            argv += ["-m", req.model]
        if req.effort:
            argv += ["--variant", req.effort]
        if req.session_ref:
            argv += ["-s", req.session_ref]
            if opts.get("fork"):
                argv.append("--fork")
        if req.allow_dangerous or req.permission_preset == "autonomous":
            argv += ["--dangerously-skip-permissions"]
        elif req.permission_preset in ("safe-edit", "network"):
            argv += ["--auto"]
        else:
            # readonly: --auto (no headless-safe deny mode; see docstring)
            argv += ["--auto"]
        for extra in opts.get("extra_args") or []:
            argv.append(str(extra))
        argv.append(prompt)            # positional LAST
        return argv

    def build_env(self, req: TurnRequest) -> dict[str, str]:
        return compose_env(req, {"NO_COLOR": "1"})

    # ---------------------------------------------------------------- parser
    def parse_line(self, line: str, state: ParserState) -> list[NormalizedEvent]:
        obj = as_obj(line)
        if obj is None:
            return []
        if obj.get("sessionID") and not state.session_id:
            state.session_id = obj["sessionID"]
        part = obj.get("part") or {}
        if not isinstance(part, dict):
            return []
        ptype = part.get("type", "")
        etype = obj.get("type", "")

        if etype == "error":
            state.error = _error_text(obj.get("error") or part.get("error")
                                      or obj.get("message") or "opencode error")
            state.saw_result = True
            return [NormalizedEvent("turn.completed", {
                "status": "error", "usage": None, "cost_usd": None,
                "session_id": state.session_id}, raw_type="error")]

        if ptype == "step-start":
            if getattr(state, "_oc_init_seen", False):
                return []
            state._oc_init_seen = True          # dynamic attr (no __slots__)
            return [NormalizedEvent("session.init", {
                "session_id": state.session_id},
                raw_type="step_start")]

        if ptype == "text":
            text = part.get("text") or ""
            if not text:
                return []
            state.text_parts.append(text)
            return [NormalizedEvent("message", {"role": "assistant",
                                                "text": text},
                                    raw_type="text")]

        if ptype == "reasoning":
            text = part.get("text") or ""
            if not text:
                return []
            return [NormalizedEvent("reasoning",
                                    {"text": truncate(text),
                                     "source": "opencode-reasoning"},
                                    raw_type="reasoning")]

        if ptype == "tool":
            tool_state = part.get("state") or {}
            status = tool_state.get("status", "")
            is_error = status == "error"
            events: list[NormalizedEvent] = []
            call_id = part.get("callID") or part.get("id")
            # tool_use fires at completion only: synthesize the call event
            # (with the finished input) so the UI timeline reads normally.
            events.append(NormalizedEvent("tool.call", {
                "call_id": call_id,
                "tool": part.get("tool") or "tool",
                "input": truncate(tool_state.get("input")),
                "status": status or "completed",
            }, raw_type="tool_use/synthetic-call"))
            events.append(NormalizedEvent("tool.result", {
                "call_id": call_id,
                "is_error": is_error,
                "text": truncate(tool_state.get("output") or "")
                + _error_suffix(tool_state),
            }, raw_type="tool_use"))
            return events

        if ptype == "step-finish":
            _accumulate(state, part)
            if part.get("reason") == "stop":
                state.saw_result = True
                return [NormalizedEvent("turn.completed", {
                    "status": "success",
                    "usage": {
                        "input_tokens": state.tokens_in,
                        "output_tokens": state.tokens_out,
                    },
                    "cost_usd": state.cost_usd,
                    "session_id": state.session_id,
                }, raw_type="step_finish/stop")]
            return []

        return []


def _error_text(err: Any) -> str:
    if isinstance(err, dict):
        data = err.get("data") or {}
        message = data.get("message") or err.get("message")
        name = err.get("name")
        if message:
            return f"{name}: {message}" if name and name != "UnknownError" else str(message)
        return str(err)[:500]
    return str(err or "opencode error")[:500]


def _error_suffix(tool_state: dict[str, Any]) -> str:
    err = tool_state.get("error")
    if isinstance(err, dict):
        message = err.get("data", {}).get("message") or err.get("message") or ""
        return f"\n{message}" if message else ""
    return f"\n{err}" if err else ""


def _accumulate(state: ParserState, part: dict[str, Any]) -> None:
    cost = part.get("cost")
    if isinstance(cost, (int, float)) and cost > 0:
        state.cost_usd = (state.cost_usd or 0.0) + float(cost)
    tokens = part.get("tokens") or {}
    if isinstance(tokens, dict):
        cache = tokens.get("cache")
        cache_read = int(cache.get("read") or 0) if isinstance(cache, dict) else 0
        state.tokens_in += int(tokens.get("input") or 0) + cache_read
        state.tokens_out += int(tokens.get("output") or 0)
