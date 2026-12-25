"""Adapter Google Gemini CLI (`gemini -p`, stream-json headless mode).

Flag/event state: gemini-cli headless docs and the CLI reference. The facts
this code relies on:
  * `-p/--prompt` (or a non-TTY stdin) = headless; `--output-format stream-json`
    emits one JSON object per line: init / message / tool_use / tool_result /
    error / result. Exit codes: 0 ok, 1 general error, 42 input error,
    53 turn limit exceeded.
  * `--resume <session-id>` continues a session; the id comes from the `init`
    event's `session_id`.
  * There is no mid-turn approval channel: `--approval-mode` bakes the policy
    into the spawn (plan = read-only, auto_edit, yolo). In headless mode
    `default`/`auto_edit` stop on shell approvals nobody can answer, so every
    write-capable preset maps to `yolo` and `readonly` to `plan` — permissions
    are settled by the preset, not by the UI (the same stance as Codex).
  * Headless runs refuse untrusted folders (exit 55). The orchestrator only
    ever runs the CLI in the user's own project/worktree directories, so
    `--skip-trust` is unconditional — the analogue of codex's
    --skip-git-repo-check.
"""
from __future__ import annotations

from typing import Any, ClassVar

from .base import (
    NormalizedEvent,
    ParserState,
    TurnRequest,
    as_obj,
    compose_env,
    is_reconnect_notice,
    truncate,
)


def _tool_ok(status: Any) -> bool:
    """tool_result status across CLI versions: "success" or {"isSuccess": true}."""
    if status is True:
        return True
    if isinstance(status, str):
        return status.strip().lower() in ("success", "ok", "completed")
    if isinstance(status, dict):
        return bool(status.get("isSuccess") or status.get("success"))
    return False


class GeminiEngine:
    name = "gemini"
    label = "Gemini CLI"
    caps: ClassVar[dict[str, bool]] = {
        "resume": True, "fork": False, "approvals": False,
        "partial_stream": True, "cost": False, "structured_output": False,
    }

    # ------------------------------------------------------------------ argv
    def build_command(self, req: TurnRequest) -> list[str]:
        opts = req.engine_opts or {}
        argv: list[str] = [opts.get("binary", "gemini"), "--skip-trust",
                           "-p", req.prompt,
                           "--output-format", "stream-json"]
        if req.model:
            argv += ["-m", req.model]
        if req.session_ref:
            argv += ["--resume", req.session_ref]
        # Permissions are baked in (see the module docstring): plan is
        # read-only; everything else runs yolo because a headless
        # auto_edit/default run would stall on the first shell approval.
        argv += ["--approval-mode",
                 "plan" if req.permission_preset == "readonly" else "yolo"]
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

        if kind == "init":
            state.session_id = obj.get("session_id") or state.session_id
            return [NormalizedEvent("session.init", {
                "session_id": state.session_id,
                "model": obj.get("model"),
            }, raw_type="init")]

        if kind == "message":
            if obj.get("role") != "assistant":
                return []                     # the user-prompt echo
            content = obj.get("content") or ""
            if not content:
                return []
            if obj.get("delta"):
                state.text_parts.append(content)
                return [NormalizedEvent("message.delta", {"text": content},
                                        raw_type="message/delta")]
            # A whole-message frame: skip it when the deltas already carried
            # the same text (some builds send both).
            if content.strip() and content in "".join(state.text_parts):
                return []
            state.text_parts.append(content)
            return [NormalizedEvent("message", {"role": "assistant",
                                                "text": content},
                                    raw_type="message")]

        if kind == "tool_use":
            return [NormalizedEvent("tool.call", {
                "call_id": obj.get("tool_id") or obj.get("id"),
                "tool": obj.get("tool_name") or obj.get("tool") or "tool",
                "input": truncate(obj.get("parameters") or obj.get("input")),
            }, raw_type="tool_use")]

        if kind == "tool_result":
            return [NormalizedEvent("tool.result", {
                "call_id": obj.get("tool_id") or obj.get("id"),
                "is_error": not _tool_ok(obj.get("status")),
                "text": truncate(obj.get("output") or obj.get("content") or ""),
            }, raw_type="tool_result")]

        if kind == "result":
            state.saw_result = True
            stats = obj.get("stats") or {}
            tokens_in = stats.get("input_tokens")
            tokens_out = stats.get("output_tokens")
            if tokens_in is None or tokens_out is None:
                # Per-model breakdowns instead of top-level totals.
                models = stats.get("models") or []
                if isinstance(models, list):
                    tokens_in = sum(int(m.get("input_tokens") or 0)
                                    for m in models if isinstance(m, dict))
                    tokens_out = sum(int(m.get("output_tokens") or 0)
                                     for m in models if isinstance(m, dict))
            if tokens_in is not None:
                state.tokens_in = int(tokens_in or 0)
            if tokens_out is not None:
                state.tokens_out = int(tokens_out or 0)
            err = obj.get("error") or {}
            status = obj.get("status")
            if err or (isinstance(status, str)
                       and status.strip().lower() not in ("", "success", "ok", "completed")):
                detail = (err.get("message") if isinstance(err, dict) else str(err)) \
                    or f"result/{status}"
                state.error = str(detail)
            return [NormalizedEvent("turn.completed", {
                "status": status,
                "usage": stats,
                "cost_usd": None,
                "session_id": state.session_id,
            }, raw_type="result")]

        if kind == "error":
            message = str(obj.get("message") or "gemini error")
            if is_reconnect_notice(message):
                state.warnings.append(message)
                return [NormalizedEvent("info", {"level": "reconnecting",
                                                 "message": message},
                                        raw_type="error/reconnecting")]
            # Documented as non-fatal warnings/system notices; the terminal
            # `result` (or the exit code) decides whether the turn failed.
            state.warnings.append(message)
            return [NormalizedEvent("info", {"level": "warning",
                                             "message": truncate(message)},
                                    raw_type="error")]

        return []
