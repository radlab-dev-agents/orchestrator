"""The 'demo' engine — pretends to be a CLI so the whole app can be clicked without tokens.

It is not decoration: it is an installation smoke test. If chatting with the demo agent
works, the queue, streaming, database and UI are healthy — only the real CLI hookup
is left to do. It emits exactly the same event format as the adapters.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import ClassVar

from .base import NormalizedEvent, ParserState, TurnRequest, as_obj, compose_env


class DemoEngine:
    name = "demo"
    label = "Demo (no model)"
    caps: ClassVar[dict[str, bool]] = {
        "resume": True, "fork": False, "approvals": True,
        "partial_stream": True, "cost": False, "structured_output": True,
    }

    def build_command(self, req: TurnRequest) -> list[str]:
        """We run this very file as a subprocess — the same code path as with a real CLI."""
        script = Path(__file__).resolve().parent.parent.parent / "tools" / "demo_engine.py"
        argv = [sys.executable, str(script), "--prompt", req.prompt,
                "--cwd", req.cwd, "--turn", req.turn_id]
        if req.output_schema:
            argv += ["--schema", json.dumps(req.output_schema)]
        if req.session_ref:
            argv += ["--session", req.session_ref]
        return argv

    def build_env(self, req: TurnRequest) -> dict[str, str]:
        return compose_env(req, {"PYTHONUNBUFFERED": "1"})

    def parse_line(self, line: str, state: ParserState) -> list[NormalizedEvent]:
        obj = as_obj(line)
        if obj is None:
            return []
        kind = obj.get("type")
        if kind == "session.init":
            state.session_id = obj.get("session_id")
            return [NormalizedEvent("session.init", obj, raw_type=kind)]
        if kind == "delta":
            state.text_parts.append(obj.get("text", ""))
            return [NormalizedEvent("message.delta", {"text": obj.get("text", "")}, raw_type=kind)]
        if kind == "message":
            if not state.text_parts:      # deltas already built the text — do not duplicate
                state.text_parts.append(obj.get("text", ""))
            return [NormalizedEvent("message", obj, raw_type=kind)]
        if kind in ("tool.call", "tool.result", "file.change", "reasoning", "plan.update"):
            return [NormalizedEvent(kind, obj.get("payload") or {}, raw_type=kind)]
        if kind == "approval.request":
            return [NormalizedEvent("approval.request", obj.get("payload") or {}, raw_type=kind)]
        if kind == "turn.completed":
            state.saw_result = True
            state.cost_usd = float(obj.get("cost_usd") or 0.0)
            state.tokens_in = int(obj.get("tokens_in") or 0)
            state.tokens_out = int(obj.get("tokens_out") or 0)
            if obj.get("structured_output") is not None:
                state.structured_output = obj["structured_output"]
            return [NormalizedEvent("turn.completed", obj, raw_type=kind)]
        if kind == "error":
            state.error = obj.get("message", "error")
            return [NormalizedEvent("error", obj, raw_type=kind)]
        return []


_TASK_RE = re.compile(r"#\s*Task\s*\n(.+)", re.S)


def _extract_task(prompt: str) -> str:
    m = _TASK_RE.search(prompt)
    return (m.group(1) if m else prompt).strip()[:400]
