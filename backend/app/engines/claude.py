"""Adapter Claude Code (headless mode, `claude -p`).

Flag state: December 2026. The key facts this code relies on:
  * `-p/--print` = non-interactive mode; `--output-format stream-json --verbose`
    gives JSONL (one object per line), `--include-partial-messages` adds token deltas.
  * `--session-id <uuid>` lets *us* assign the session id; `--resume <id>` resumes the chat,
    `--fork-session` forks it into a new one.
  * Since v2.1.302 `claude -p` starts in Manual mode: a call that needs approval is
    REJECTED when nobody answers. That is why we always set the policy explicitly:
    either `--permission-prompt-tool` (our UI approves), or `--permission-prompts none`.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

from .base import (
    EFFORT_ENV,
    THINKING_TICK,
    NormalizedEvent,
    ParserState,
    TurnRequest,
    as_obj,
    compose_env,
    is_reconnect_notice,
    truncate,
)

# Default allowlist of bash commands for the safe-edit preset. Without it the agent
# cannot run even `pytest` in non-interactive mode.
DEFAULT_ALLOWED_TOOLS = [
    "Read", "Glob", "Grep", "Edit", "Write", "MultiEdit", "TodoWrite", "WebFetch",
    "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git add:*)",
    "Bash(git commit:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(rg:*)", "Bash(find:*)",
    "Bash(pytest:*)", "Bash(python -m pytest:*)", "Bash(npm test:*)", "Bash(npm run:*)",
    "Bash(pnpm test:*)", "Bash(pnpm run:*)", "Bash(make:*)",
]


def _keep_out(folder: str, cwd: str) -> list[str]:
    """Rules against editing files in `folder` (`//` begins an absolute path).

    None when the copy lies inside the folder, as a rule would block the work itself, or
    when the path has characters with a meaning in the rules; the check after the step
    (`services/handover.py`) still catches what lands there.
    """
    if not folder:
        return []
    roots = dict.fromkeys((folder.rstrip("/"), str(Path(folder).resolve())))
    here = Path(cwd).resolve()
    if any(Path(root) == here or Path(root) in here.parents for root in roots) \
            or any(set(root) & set("()[]{}*?!,\\") or not root.startswith("/") or root == "/"
                   for root in roots):
        return []
    return [f"Edit(/{root}/**)" for root in roots]


class ClaudeEngine:
    name = "claude"
    label = "Claude Code"
    caps: ClassVar[dict[str, bool]] = {
        "resume": True, "fork": True, "approvals": True,
        "partial_stream": True, "cost": True, "structured_output": True,
    }

    # ------------------------------------------------------------------ argv
    def build_command(self, req: TurnRequest) -> list[str]:
        opts = req.engine_opts or {}
        argv: list[str] = [opts.get("binary", "claude"), "-p", req.prompt]
        argv += ["--output-format", "stream-json", "--verbose"]
        if opts.get("partial_messages", True):
            argv.append("--include-partial-messages")

        if req.model:
            argv += ["--model", req.model]

        if req.effort:
            argv += ["--effort", req.effort]

        # session: resuming takes priority over assigning an id
        if req.session_ref:
            argv += ["--resume", req.session_ref]
            if opts.get("fork"):
                argv.append("--fork-session")
        elif req.new_session_id:
            argv += ["--session-id", req.new_session_id]

        if req.max_turns:
            argv += ["--max-turns", str(req.max_turns)]
        if req.max_budget_usd:
            argv += ["--max-budget-usd", str(req.max_budget_usd)]

        # --- permissions ---
        preset = req.permission_preset
        autonomous = preset == "autonomous" and req.allow_dangerous
        if autonomous:
            argv.append("--permission-mode")
            argv.append("bypassPermissions")
            argv += ["--dangerously-skip-permissions"]
        elif preset == "readonly":
            argv += ["--permission-mode", "default"]
            argv += ["--disallowedTools", "Bash,Write,Edit,MultiEdit,NotebookEdit"]
        else:  # safe-edit / network
            argv += ["--permission-mode", "acceptEdits"]
            allowed = opts.get("allowed_tools") or DEFAULT_ALLOWED_TOOLS
            argv += ["--allowedTools", ",".join(allowed)]

        # A flow step works in its own copy; its edits must not land in the main checkout.
        # Deny rules hold in every mode, bypassPermissions included.
        if rules := _keep_out(opts.get("keep_out_of") or "", req.cwd):
            argv += ["--disallowedTools", ",".join(rules)]

        # Who answers approval questions?
        approval_tool = opts.get("approval_tool")  # e.g. mcp__orchestrator__request_approval
        if approval_tool and not autonomous:
            argv += ["--permission-prompt-tool", approval_tool]
            if opts.get("mcp_config"):
                argv += ["--mcp-config", opts["mcp_config"]]
        elif not autonomous:
            # nobody answers -> do not let the process hang while waiting
            argv += ["--permission-prompts", "none"]

        if req.output_schema:
            argv += ["--json-schema", json.dumps(req.output_schema)]

        for extra in opts.get("extra_args") or []:
            argv.append(str(extra))
        return argv

    def build_env(self, req: TurnRequest) -> dict[str, str]:
        # A stable, non-interactive mode: no animations, no background updates.
        env = {
            "CI": "1",
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "FORCE_COLOR": "0",
        }
        env = compose_env(req, env)
        if req.effort:
            # Belt and suspenders: `--effort` is the primary path, the env variable
            # keeps the level on a build that does not know the flag yet. Set last:
            # Claude Code lets this variable override `--effort`, so a value coming
            # from the host or an env set would silently beat the level picked here.
            env[EFFORT_ENV] = req.effort
        return env

    # ---------------------------------------------------------------- parser
    def parse_line(self, line: str, state: ParserState) -> list[NormalizedEvent]:
        obj = as_obj(line)
        if obj is None:
            return []

        kind = obj.get("type", "")
        sub = obj.get("subtype", "")

        if (sid := obj.get("session_id")) and not state.session_id:
            state.session_id = sid
        # Not necessarily the first line that names the session (hooks may run first).
        if kind == "system" and sub == "init" and state.session_id:
            return [NormalizedEvent("session.init", {
                "session_id": state.session_id,
                "model": obj.get("model"),
                "tools": obj.get("tools", [])[:40],
                "cwd": obj.get("cwd"),
                "mcp_servers": obj.get("mcp_servers", []),
                "permissionMode": obj.get("permissionMode"),
            }, raw_type="system/init")]

        # --- text deltas (partial) ---
        if kind == "stream_event":
            event = obj.get("event") or {}
            if event.get("type") == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    # Deltas are for the live message.delta stream only; the
                    # complete assistant block below builds state.text.
                    # Appending here too would double the stored result.
                    return [NormalizedEvent("message.delta",
                                            {"text": delta["text"]}, raw_type="stream/delta")]
            return []

        # --- assistant messages ---
        if kind == "assistant":
            message = obj.get("message") or {}
            events: list[NormalizedEvent] = []
            for block in message.get("content") or []:
                btype = block.get("type")
                if btype == "text" and block.get("text"):
                    if not (obj.get("_partial_stream")):
                        state.text_parts.append(block["text"])
                    events.append(NormalizedEvent("message",
                                                  {"role": "assistant", "text": block["text"]},
                                                  raw_type="assistant/text"))
                elif btype == "tool_use":
                    events.append(NormalizedEvent("tool.call", {
                        "call_id": block.get("id"),
                        "tool": block.get("name"),
                        "input": truncate(block.get("input")),
                    }, raw_type="assistant/tool_use"))
                elif btype == "thinking" and block.get("thinking"):
                    events.append(NormalizedEvent("reasoning",
                                                  {"text": truncate(block["thinking"], 1500)},
                                                  raw_type="assistant/thinking"))
            usage = message.get("usage") or {}
            if usage.get("output_tokens"):
                state.tokens_out += int(usage.get("output_tokens") or 0)
            if usage.get("input_tokens"):
                state.tokens_in += int(usage.get("input_tokens") or 0)
            return events

        # --- tool results ---
        if kind == "user":
            message = obj.get("message") or {}
            events = []
            for block in message.get("content") or []:
                if block.get("type") == "tool_result":
                    content = block.get("content")
                    if isinstance(content, list):
                        content = "\n".join(
                            c.get("text", "") for c in content if isinstance(c, dict))
                    events.append(NormalizedEvent("tool.result", {
                        "call_id": block.get("tool_use_id"),
                        "is_error": bool(block.get("is_error")),
                        "text": truncate(content),
                    }, raw_type="user/tool_result"))
            return events

        # --- final turn result ---
        if kind == "result":
            state.saw_result = True
            for key in ("total_cost_usd", "cost_usd"):
                if obj.get(key) is not None:
                    state.cost_usd = float(obj[key])
            usage = obj.get("usage") or {}
            if usage.get("input_tokens"):
                state.tokens_in = max(state.tokens_in, int(usage["input_tokens"]))
            if usage.get("output_tokens"):
                state.tokens_out = max(state.tokens_out, int(usage["output_tokens"]))
            if obj.get("is_error") or sub not in ("success", ""):
                state.error = str(obj.get("result") or obj.get("error")
                                  or "; ".join(map(str, obj.get("errors") or []))
                                  or f"result/{sub}")
            if obj.get("structured_output") is not None:
                state.structured_output = obj["structured_output"]
            if (result_text := obj.get("result")) and not state.text_parts:
                state.text_parts.append(str(result_text))
            return [NormalizedEvent("turn.completed", {
                "subtype": sub,
                "is_error": bool(obj.get("is_error")),
                "num_turns": obj.get("num_turns"),
                "duration_ms": obj.get("duration_ms"),
                "cost_usd": state.cost_usd,
                "session_id": obj.get("session_id"),
                "result": truncate(obj.get("result"), 2000),
            }, raw_type="result")]

        # --- everything else ---
        if f"{kind}/{sub}" == THINKING_TICK:
            return []
        if kind in ("system", "error"):
            payload: dict[str, Any] = {"subtype": sub, "message": truncate(obj.get("message"))}
            if is_reconnect_notice(str(obj.get("message") or "")):
                state.warnings.append(str(obj.get("message")))
                return [NormalizedEvent("info", {"level": "reconnecting",
                                                 "message": payload["message"]},
                                        raw_type=f"{kind}/reconnecting")]
            if sub in ("error", "warning"):
                state.warnings.append(str(obj.get("message") or sub))
            return [NormalizedEvent("error" if kind == "error" else "info", payload,
                                   raw_type=f"{kind}/{sub}")]

        return []
