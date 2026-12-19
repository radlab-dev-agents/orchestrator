"""Adapter OpenAI Codex CLI (`codex exec` mode).

Flag state: December 2026. The facts this code relies on:
  * `codex exec "prompt"` = a one-shot run; `--json` gives JSONL on stdout
    (progress goes to stderr by default), `-o/--output-last-message` saves the final
    message, `--output-schema` enforces the response structure.
  * `codex exec resume <THREAD_ID> "prompt"` resumes a session; the thread id comes
    from the `thread.started` event (field `thread_id`). `codex exec fork` copies a session.
  * `--full-auto` is DEPRECATED — we pass `-s <sandbox>` and the approval policy explicitly.
  * `codex exec` CANNOT show an approval prompt — the request is immediately
    rejected (or the run hangs). So either `approval_policy="never"` or
    `--approve-for-me` (a reviewer model decides). There is no other way.
  * The sandbox has no network by default — `npm install` fails on DNS until we enable
    `sandbox_workspace_write.network_access=true`.
  * Override flags (-C, -s, -c) must come BEFORE the word `resume`.
  * The Reasoning item carries its text only in `raw_content` (routers emit empty
    `summary_text`), and the core only sends raw reasoning with
    `show_raw_agent_reasoning=true` — which `codex exec --json` drops from stdout
    anyway. The rollout JSONL under `~/.codex/sessions/` always records it, so
    `tail_rollout_reasoning()` watches the rollout file while the turn runs and
    re-emits reasoning events for the UI.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import ClassVar

from .base import (
    EFFORT_CODEX_KEY,
    NormalizedEvent,
    ParserState,
    TurnRequest,
    as_obj,
    compose_env,
    truncate,
)

ROLLOUT_POLL_S = 0.4
ROLLOUT_DISCOVERY_S = 20.0


def reasoning_text(item: dict) -> str:
    """Extract reasoning text from a Reasoning item in any shape the CLI/router uses."""
    for key in ("text", "summary", "summary_text", "raw_content", "content"):
        value = item.get(key)
        if isinstance(value, str):
            if value.strip():
                return value
            continue
        if isinstance(value, list):
            parts: list[str] = []
            for entry in value:
                if isinstance(entry, str):
                    if entry.strip():
                        parts.append(entry)
                elif isinstance(entry, dict):
                    entry_text = entry.get("text")
                    if isinstance(entry_text, str) and entry_text.strip():
                        parts.append(entry_text)
            if parts:
                return "\n\n".join(parts)
    return ""


def find_rollout(thread_id: str) -> Path | None:
    """Locate the rollout file for a thread id under $CODEX_HOME/sessions (YYYY/MM/DD)."""
    if not thread_id:
        return None
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    pattern = f"rollout-*{thread_id}*.jsonl"
    for glob in (f"*/*/*/{pattern}", f"*/*/{pattern}", f"*/{pattern}", pattern):
        try:
            candidates = sorted(root.glob(glob), key=lambda p: p.stat().st_mtime,
                                reverse=True)
        except OSError:
            continue
        if candidates:
            return candidates[0]
    return None


def _rollout_reasoning_event(line: str, seen: set[str]) -> NormalizedEvent | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    payload = obj.get("payload")
    if obj.get("type") != "event_msg" or not isinstance(payload, dict):
        return None
    if payload.get("type") != "item_completed":
        return None
    item = payload.get("item")
    if not isinstance(item, dict) or item.get("type") != "Reasoning":
        return None
    ident = str(item.get("id") or "")
    if ident and ident in seen:
        return None
    text = reasoning_text(item)
    if not text:
        return None
    seen.add(ident)
    return NormalizedEvent("reasoning", {"text": truncate(text, 1500)},
                           raw_type="item_completed")


async def tail_rollout_reasoning(thread_id: str, emit, stop: asyncio.Event,
                                 warnings: list[str]) -> None:
    """Emit `reasoning` events for a Codex thread by tailing its rollout JSONL.

    Starts at the end of the file (a resumed thread's history is not re-sent) and
    polls until `stop` is set. Never raises: problems land in `warnings`.
    """
    try:
        deadline = time.monotonic() + ROLLOUT_DISCOVERY_S
        rollout: Path | None = None
        while not stop.is_set():
            rollout = find_rollout(thread_id)
            if rollout is not None:
                break
            if time.monotonic() >= deadline:
                warnings.append(f"codex rollout tailer: no rollout file for {thread_id} "
                                f"after {int(ROLLOUT_DISCOVERY_S)} s")
                return
            await asyncio.sleep(ROLLOUT_POLL_S)
        if rollout is None:
            return
        try:
            offset = rollout.stat().st_size
        except OSError:
            offset = 0
        seen: set[str] = set()
        remainder = ""
        while not stop.is_set():
            try:
                with rollout.open("r", encoding="utf-8", errors="replace") as fh:
                    fh.seek(offset)
                    chunk = fh.read()
                    offset = fh.tell()
            except OSError:
                await asyncio.sleep(ROLLOUT_POLL_S)
                continue
            lines = (remainder + chunk).split("\n")
            remainder = lines.pop()
            for line in lines:
                event = _rollout_reasoning_event(line, seen)
                if event is not None:
                    await emit(event)
            await asyncio.sleep(ROLLOUT_POLL_S)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"codex rollout tailer: {type(exc).__name__}: {exc}")


class CodexEngine:
    name = "codex"
    label = "Codex"
    caps: ClassVar[dict[str, bool]] = {
        "resume": True, "fork": True, "approvals": True,
        "partial_stream": False, "cost": False, "structured_output": True,
    }

    def build_command(self, req: TurnRequest) -> list[str]:
        opts = req.engine_opts or {}
        argv: list[str] = [opts.get("binary", "codex"), "exec"]

        # --- global flags (must precede `resume`) ---
        argv += ["-C", req.cwd, "--json"]
        if opts.get("skip_git_check", True):
            argv.append("--skip-git-repo-check")
        if req.model:
            argv += ["-m", req.model]
        # reasoning effort: a global `-c` override — it must stay before `resume`
        if req.effort:
            argv += ["-c", f"{EFFORT_CODEX_KEY}={req.effort}"]

        preset = req.permission_preset
        autonomous = preset == "autonomous" and req.allow_dangerous
        network = preset == "network" or bool(opts.get("network_access"))

        if autonomous:
            argv.append("--yolo")                     # = --dangerously-bypass-approvals-and-sandbox
        else:
            argv += ["-s", "read-only" if preset == "readonly" else "workspace-write"]
            if network:
                argv += ["-c", "sandbox_workspace_write.network_access=true"]
            if opts.get("auto_review"):
                argv.append("--approve-for-me")       # a reviewer model settles permissions
            else:
                # unattended: Codex cannot wait for a human
                argv += ["-c", 'approval_policy="never"']

        for extra_dir in opts.get("add_dirs") or []:
            argv += ["--add-dir", str(extra_dir)]

        if req.output_schema:
            schema_path = opts.get("schema_path")
            if schema_path:
                argv += ["--output-schema", schema_path]
        if last_path := opts.get("last_message_path"):
            argv += ["-o", last_path]
        if opts.get("ephemeral"):
            argv.append("--ephemeral")

        for extra in opts.get("extra_args") or []:
            argv.append(str(extra))

        # --- mode: resume or a new session ---
        if req.session_ref:
            argv += ["resume", req.session_ref, req.prompt]
        else:
            argv.append(req.prompt)
        return argv

    def build_env(self, req: TurnRequest) -> dict[str, str]:
        return compose_env(req, {"NO_COLOR": "1", "RUST_LOG": "error"})

    def parse_line(self, line: str, state: ParserState) -> list[NormalizedEvent]:
        obj = as_obj(line)
        if obj is None:
            return []
        kind = obj.get("type", "")

        if kind == "thread.started":
            state.session_id = obj.get("thread_id") or state.session_id
            return [NormalizedEvent("session.init", {
                "session_id": state.session_id}, raw_type="thread.started")]

        if kind == "turn.started":
            return [NormalizedEvent("turn.started", {}, raw_type=kind)]

        if kind in ("item.started", "item.updated", "item.completed"):
            item = obj.get("item") or {}
            return self._item_event(kind, item)

        if kind == "turn.completed":
            usage = obj.get("usage") or {}
            state.tokens_in = int(usage.get("input_tokens") or 0)
            state.tokens_out = int(usage.get("output_tokens") or 0)
            state.saw_result = True
            return [NormalizedEvent("turn.completed", {
                "usage": usage, "cost_usd": None}, raw_type=kind)]

        if kind == "turn.failed":
            err = obj.get("error") or {}
            state.error = str(err.get("message") or err or "turn.failed")
            return [NormalizedEvent("turn.failed", {"message": state.error}, raw_type=kind)]

        if kind == "error":
            state.error = str(obj.get("message") or "error")
            return [NormalizedEvent("error", {"message": state.error}, raw_type=kind)]

        return []

    # ------------------------------------------------------------------ items
    def _item_event(self, outer: str, item: dict) -> list[NormalizedEvent]:
        itype = item.get("type", "")
        done = outer == "item.completed"
        ident = item.get("id")

        if itype == "agent_message":
            text = item.get("text") or item.get("message") or ""
            if not done:
                return []
            if text:
                return [NormalizedEvent("message", {"role": "assistant", "text": text},
                                        raw_type=outer)]
            return []

        if itype == "reasoning":
            text = reasoning_text(item)
            if text and done:
                return [NormalizedEvent("reasoning", {"text": truncate(text, 1500)},
                                        raw_type=outer)]
            return []

        if itype == "command_execution":
            cmd = item.get("command") or item.get("cmd") or ""
            if not done:
                return [NormalizedEvent("tool.call", {
                    "call_id": ident, "tool": "shell", "input": {"command": cmd}},
                    raw_type=outer)]
            return [NormalizedEvent("tool.result", {
                "call_id": ident, "is_error": (item.get("exit_code") or 0) != 0,
                "text": truncate(item.get("aggregated_output") or item.get("output") or ""),
                "exit_code": item.get("exit_code")}, raw_type=outer)]

        if itype == "file_change":
            changes = item.get("changes") or []
            return [NormalizedEvent("file.change", {"call_id": ident, "changes": truncate(changes)},
                                    raw_type=outer)] if done else []

        if itype in ("mcp_tool_call", "web_search", "plan_update", "patch_apply"):
            if not done:
                return [NormalizedEvent("tool.call", {
                    "call_id": ident, "tool": itype, "input": truncate(item)}, raw_type=outer)]
            norm = {"plan.update": "plan.update",
                    "web_search": "tool.result",
                    "mcp_tool_call": "tool.result",
                    "patch_apply": "file.change"}.get(itype, "tool.result")
            return [NormalizedEvent(norm, {"call_id": ident, "text": truncate(item)},
                                    raw_type=outer)]

        return []
