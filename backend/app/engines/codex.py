"""Adapter OpenAI Codex CLI (tryb `codex exec`).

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
            text = item.get("text") or ""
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
