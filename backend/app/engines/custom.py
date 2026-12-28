"""The `custom` engine — bring your own CLI, defined per agent (no Python).

The agent's `engine_opts.command` is a shell command; it receives the prompt both
as `{prompt}` (shell-quoted where it appears) and as the `SYQENZA_PROMPT` environment
variable, plus `SYQENZA_SESSION_REF` / `SYQENZA_CWD` / `SYQENZA_TURN_ID` for anything that
needs more. Two output styles work, without a mode switch:

  * **JSONL** — lines that parse as objects follow the demo-engine convention
    (`delta`, `message`, `reasoning`, `tool.call`, `turn.completed`, `error`, …);
  * **plain text** — every line that is not JSON streams to the chat as text.

So a ten-line Python shim around any CLI is enough to get streaming, thinking
blocks, tool cards and structured output into the whole app.
"""
from __future__ import annotations

import json
import shlex
from typing import ClassVar

from .base import NormalizedEvent, ParserState, TurnRequest, compose_env
from .demo import DemoEngine


class CustomEngine:
    name = "custom"
    label = "Custom CLI (bring your own)"
    caps: ClassVar[dict[str, bool]] = {
        "resume": True, "fork": False, "approvals": True,
        "partial_stream": True, "cost": False, "structured_output": True,
    }

    def __init__(self) -> None:
        self._jsonl = DemoEngine()      # the JSONL half is the demo's parser

    def build_command(self, req: TurnRequest) -> list[str]:
        command = str((req.engine_opts or {}).get("command") or "").strip()
        if not command:
            raise ValueError(
                "the custom engine needs a command — set it in the agent form "
                "(engine_opts.command)")
        command = (command
                   .replace("{prompt}", shlex.quote(req.prompt))
                   .replace("{model}", shlex.quote(req.model or ""))
                   .replace("{session_ref}", shlex.quote(req.session_ref or ""))
                   .replace("{cwd}", shlex.quote(req.cwd)))
        return ["sh", "-c", command]

    def build_env(self, req: TurnRequest) -> dict[str, str]:
        env = {
            "PYTHONUNBUFFERED": "1",
            "SYQENZA_PROMPT": req.prompt,
            "SYQENZA_CWD": req.cwd,
            "SYQENZA_TURN_ID": req.turn_id,
        }
        if req.model:
            env["SYQENZA_MODEL"] = req.model
        if req.session_ref:
            env["SYQENZA_SESSION_REF"] = req.session_ref
        if req.output_schema:
            env["SYQENZA_OUTPUT_SCHEMA"] = json.dumps(req.output_schema)
        return compose_env(req, env)

    def parse_line(self, line: str, state: ParserState) -> list[NormalizedEvent]:
        stripped = line.strip()
        if stripped.startswith("{"):
            events = self._jsonl.parse_line(line, state)
            if events:
                return events
        # plain text (or a JSON-looking line the demo parser does not know) —
        # stream it as text; the chat shows exactly what the process printed
        text = line.rstrip("\n")
        if not text:
            return []
        state.text_parts.append(text + "\n")
        return [NormalizedEvent("message.delta", {"text": text + "\n"},
                                raw_type="text")]
