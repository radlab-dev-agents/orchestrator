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
    re-emits reasoning events for the UI. `RolloutTail.forward()` is also called in
    front of every stdout event, so reasoning stays above the answer it led to.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections import Counter
from pathlib import Path
from typing import ClassVar

from .base import (
    EFFORT_CODEX_KEY,
    NormalizedEvent,
    ParserState,
    TurnRequest,
    as_obj,
    compose_env,
    is_reconnect_notice,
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


def find_rollout(thread_id: str, home: str | None = None) -> Path | None:
    """Locate the rollout file for a thread id under $CODEX_HOME/sessions (YYYY/MM/DD).

    `home` is the CODEX_HOME of the CLI process when it differs from ours.
    """
    if not thread_id:
        return None
    root = Path(home or os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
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


class RolloutTail:
    """What one turn appends to its thread's rollout file: the reasoning.

    `codex exec --json` leaves raw reasoning out of stdout, while the rollout records
    it *before* the answer it led to. So the caller drains the rollout in front of
    every stdout event (`forward`): reasoning can no longer land below the answer
    only because the background poll had not come round yet.

    Build it before the process starts. A resumed thread already has a file and only
    what gets appended from now on belongs to this turn; the file of a new thread
    (`new_thread=True`) is this turn's from the first byte.
    """

    def __init__(self, thread_id: str | None = None, *, new_thread: bool = False,
                 home: str | None = None) -> None:
        self.thread_id = thread_id
        self.new_thread = new_thread
        self.home = home
        self.path: Path | None = None
        self.offset = 0
        self._partial = b""
        self._ids: set[str] = set()
        self._shown: Counter[str] = Counter()          # reasoning texts already emitted
        self._seen: dict[str, Counter[str]] = {"stdout": Counter(), "rollout": Counter()}
        self._lock = asyncio.Lock()
        self.locate()

    def attach(self, thread_id: str | None) -> None:
        """The thread id, once stdout has announced it."""
        if thread_id and not self.thread_id:
            self.thread_id = thread_id

    def locate(self) -> bool:
        if self.path is None and self.thread_id:
            self.path = find_rollout(self.thread_id, self.home)
            if self.path is not None and not self.new_thread:
                with contextlib.suppress(OSError):
                    self.offset = self.path.stat().st_size      # skip the history
        return self.path is not None

    def _read(self) -> list[NormalizedEvent]:
        if not self.locate():
            return []
        try:
            with self.path.open("rb") as fh:
                fh.seek(self.offset)
                chunk = fh.read()
                self.offset = fh.tell()
        except OSError:
            return []
        *lines, self._partial = (self._partial + chunk).split(b"\n")
        events = (_rollout_reasoning_event(line.decode("utf-8", "replace"), self._ids)
                  for line in lines)
        return [event for event in events if event is not None]

    def _first_time(self, source: str, event: NormalizedEvent) -> bool:
        """A text that both streams carry is shown once, by whichever is first."""
        text = str(event.payload.get("text") or "").strip()
        self._seen[source][text] += 1
        if self._seen[source][text] <= self._shown[text]:
            return False
        self._shown[text] += 1
        return True

    async def forward(self, events, emit) -> None:
        """Emit what the rollout has by now, then the stdout `events`."""
        async with self._lock:
            for event in self._read():
                if self._first_time("rollout", event):
                    await emit(event)
            for event in events:
                if event.type != "reasoning" or self._first_time("stdout", event):
                    await emit(event)


async def tail_rollout_reasoning(thread_id: str, emit, stop: asyncio.Event,
                                 warnings: list[str],
                                 tail: RolloutTail | None = None) -> None:
    """Emit `reasoning` events for a Codex thread by tailing its rollout JSONL.

    Polls until `stop` is set, then drains one last time. Without a `tail` it starts
    at the end of the file (a thread's history is not re-sent). Never raises:
    problems land in `warnings`.
    """
    try:
        tail = tail or RolloutTail(thread_id)
        tail.attach(thread_id)
        deadline = time.monotonic() + ROLLOUT_DISCOVERY_S
        while not stop.is_set():
            if tail.locate():
                await tail.forward((), emit)
            elif time.monotonic() >= deadline:
                warnings.append(f"codex rollout tailer: no rollout file for {thread_id} "
                                f"after {int(ROLLOUT_DISCOVERY_S)} s")
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), ROLLOUT_POLL_S)
        await tail.forward((), emit)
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

        # --- mode: fork, resume or a new session ---
        if req.session_ref and opts.get("fork"):
            argv += ["fork", req.session_ref, req.prompt]
        elif req.session_ref:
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
            return self._item_event(kind, item, state)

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
            message = str(obj.get("message") or "error")
            if is_reconnect_notice(message):
                # Transient: the CLI reconnects and resumes the same turn.
                # Shown live as a reconnecting notice, cleared on the next
                # event (see the chat renderer); never the turn error.
                state.warnings.append(message)
                return [NormalizedEvent("info", {"level": "reconnecting",
                                                 "message": message},
                                        raw_type="error/reconnecting")]
            state.error = message
            return [NormalizedEvent("error", {"message": state.error}, raw_type=kind)]

        return []

    # ------------------------------------------------------------------ items
    def _item_event(self, outer: str, item: dict, state: ParserState) -> list[NormalizedEvent]:
        itype = item.get("type", "")
        done = outer == "item.completed"
        ident = item.get("id")

        if itype == "agent_message":
            text = item.get("text") or item.get("message") or ""
            if not done:
                return []
            if text:
                state.text_parts.append(text + "\n\n")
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
