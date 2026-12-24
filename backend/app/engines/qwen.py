"""Adapter Qwen Code CLI (`qwen`, stream-json headless mode).

Flag/event state: qwen-code headless docs. The facts this code relies on:
  * `-p/--prompt` (or a piped stdin) = headless with `--output-format
    stream-json`. Frames are shaped like Claude Code's stream-json:
    system{session_start}/assistant/user(tool_result)/result.
  * Sessions live under ~/.qwen/projects/<cwd>/chats, and `--continue` /
    `--resume <uuid>` are project-scoped: they only work from the same
    working directory. The runner always spawns with the session's cwd,
    so resume lines up.
  * Headless `default`/`auto` approval modes silently DROP the edit/write/
    shell tools — the run "succeeds" while the answer is code in prose and
    the repo is untouched. The only honest headless mapping is therefore
    `plan` (readonly) or `yolo` (everything else). `yolo` with no sandbox
    prints a warning; QWEN_CODE_SUPPRESS_YOLO_WARNING=1 keeps the log clean.
  * Not every failure emits a result frame — the contract is exit-code-
    first (53 = --max-session-turns, 55 = --max-wall-time). parser-side,
    a permission denial counts as an error and the terminal frame's
    structured_result is preferred over its result text.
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


def _flatten_text(content: Any) -> str:
    """message.content / result content as plain text (str | blocks | JSON)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text" and block.get("text"):
                    parts.append(str(block["text"]))
                elif block.get("type") == "tool_result":
                    parts.append(_flatten_text(block.get("content")))
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    return ""


def _content_blocks(content: Any) -> list[dict[str, Any]]:
    """content as a list of block dicts, when it is one."""
    return [b for b in content if isinstance(b, dict)] \
        if isinstance(content, list) else []


class QwenEngine:
    name = "qwen"
    label = "Qwen Code"
    caps: ClassVar[dict[str, bool]] = {
        "resume": True, "fork": False, "approvals": False,
        "partial_stream": True, "cost": False, "structured_output": True,
    }

    # ------------------------------------------------------------------ argv
    def build_command(self, req: TurnRequest) -> list[str]:
        opts = req.engine_opts or {}
        argv: list[str] = [opts.get("binary", "qwen"), "-p", req.prompt,
                           "--output-format", "stream-json"]
        if req.model:
            argv += ["-m", req.model]
        if req.permission_preset == "readonly":
            argv += ["--approval-mode", "plan"]
        else:
            # default/auto would silently drop the write tools (see the
            # module docstring); yolo is the only honest headless default.
            argv += ["--approval-mode", "yolo"]
        if req.session_ref:
            argv += ["--resume", req.session_ref]
        # Partial messages give the live typewriter effect; harmless on
        # builds that don't support the flag? It exists since the
        # stream-json work, and older builds accept unknown flags noisily —
        # keep it opt-in via extra_args instead.
        for extra in opts.get("extra_args") or []:
            argv.append(str(extra))
        return argv

    def build_env(self, req: TurnRequest) -> dict[str, str]:
        env = compose_env(req, {"NO_COLOR": "1",
                                "QWEN_CODE_SUPPRESS_YOLO_WARNING": "1"})
        return env

    # ---------------------------------------------------------------- parser
    def parse_line(self, line: str, state: ParserState) -> list[NormalizedEvent]:
        obj = as_obj(line)
        if obj is None:
            return []
        kind = obj.get("type", "")

        if kind == "system" and obj.get("subtype") == "session_start":
            state.session_id = obj.get("session_id") or state.session_id
            return [NormalizedEvent("session.init", {
                "session_id": state.session_id,
                "model": obj.get("model"),
            }, raw_type="system/session_start")]

        if kind == "assistant":
            message = obj.get("message") or {}
            events: list[NormalizedEvent] = []
            # Claude-shaped usage lives on the message in some builds.
            usage = message.get("usage") or obj.get("usage") or {}
            if usage:
                state.tokens_in = int(usage.get("input_tokens") or state.tokens_in or 0)
                tokens_out = usage.get("output_tokens")
                if tokens_out is not None:
                    state.tokens_out = int(tokens_out)
            for block in _content_blocks(message.get("content")):
                btype = block.get("type")
                if btype == "text":
                    text = block.get("text") or ""
                    if text:
                        state.text_parts.append(text)
                        events.append(NormalizedEvent("message", {
                            "role": "assistant", "text": text}, raw_type="assistant"))
                elif btype == "thinking":
                    text = block.get("thinking") or block.get("text") or ""
                    if text:
                        events.append(NormalizedEvent(
                            "thinking.delta",
                            {"text": truncate(text), "source": "qwen-thinking"},
                            raw_type="assistant/thinking"))
                elif btype == "tool_use":
                    events.append(NormalizedEvent("tool.call", {
                        "call_id": block.get("id"),
                        "tool": block.get("name") or "tool",
                        "input": truncate(block.get("input")),
                    }, raw_type="assistant/tool_use"))
            if not _content_blocks(message.get("content")) \
                    and isinstance(message.get("content"), str) \
                    and message.get("content"):
                text = message["content"]
                state.text_parts.append(text)
                events.append(NormalizedEvent("message", {
                    "role": "assistant", "text": text}, raw_type="assistant"))
            return events

        if kind == "user":
            events = []
            message = obj.get("message") or {}
            for block in _content_blocks(message.get("content")):
                if block.get("type") == "tool_result":
                    events.append(NormalizedEvent("tool.result", {
                        "call_id": block.get("tool_use_id") or block.get("id"),
                        "is_error": bool(block.get("is_error")),
                        "text": truncate(block.get("content")),
                    }, raw_type="user/tool_result"))
            return events

        if kind == "result":
            state.saw_result = True
            if obj.get("session_id"):
                state.session_id = obj["session_id"]
            structured = obj.get("structured_result")
            if structured is not None:
                state.structured_output = structured
            elif isinstance(obj.get("result"), str) and obj["result"]:
                # The result text usually repeats the final assistant message;
                # only adopt it when no assistant frames carried the answer.
                joined = "".join(state.text_parts)
                if not joined.strip():
                    state.text_parts = [obj["result"]]
                elif obj["result"] not in joined:
                    state.text_parts.append(obj["result"])
            usage = obj.get("usage") or {}
            if usage:
                state.tokens_in = int(usage.get("input_tokens")
                                      or state.tokens_in or 0)
                state.tokens_out = int(usage.get("output_tokens")
                                       or state.tokens_out or 0)
            denials = obj.get("permission_denials") or []
            if isinstance(obj.get("is_error"), bool) and obj["is_error"]:
                detail = (structured if isinstance(structured, str) else "") \
                    or obj.get("result") or "qwen run failed"
                state.error = str(detail)[:500]
            elif denials:
                state.error = f"{len(denials)} tool call(s) denied by permission policy"
            return [NormalizedEvent("turn.completed", {
                "status": "error" if obj.get("is_error") else "success",
                "usage": usage or None,
                "cost_usd": None,
                "session_id": state.session_id,
            }, raw_type="result")]

        return []
