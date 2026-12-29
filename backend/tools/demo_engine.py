#!/usr/bin/env python3
"""A subprocess that mimics the CLI of an agent — it emits JSONL just like claude/codex.

Launched by DemoEngine. Requires neither network nor a model.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--cwd", default=".")
    ap.add_argument("--turn", default="")
    ap.add_argument("--session", default="")
    ap.add_argument("--schema", default="")
    ap.add_argument("--delay", type=float, default=0.035)
    args = ap.parse_args()

    session_id = args.session or str(uuid.uuid4())
    delay = float(os.environ.get("DEMO_DELAY", args.delay))
    prompt = args.prompt.strip()
    task_line = prompt.splitlines()[-1][:200] if prompt else "(no content)"

    emit({"type": "session.init", "session_id": session_id, "model": "demo-1",
          "cwd": args.cwd, "tools": ["Read", "Edit", "Bash"]})
    time.sleep(delay)

    # 1) reasoning (the "thinking" block) — exactly like claude/codex in the stream
    emit({"type": "reasoning", "payload": {
        "text": f"Task: {task_line}. First I will check what the working directory contains, "
                f"then I will prepare the answer."}})
    time.sleep(delay * 2)

    # 2) a short "thinking out loud" run (answer text deltas)
    for chunk in ["Analyzing", " the task", " and", " looking through", " the working", " directory:", " "]:
        emit({"type": "delta", "text": chunk})
        time.sleep(delay)

    emit({"type": "tool.call", "payload": {"call_id": "c1", "tool": "shell",
                                          "input": {"command": "ls -la"}}})
    time.sleep(delay * 4)
    try:
        entries = sorted(os.listdir(args.cwd or "."))[:12]
    except OSError:
        entries = []
    extra_keys = sorted(k for k in os.environ
                        if k.startswith(("DEMO_", "APP_", "MY_", "NODE_", "OPENAI_", "ANTHROPIC_")))
    echo = os.environ.get("DEMO_ECHO_ENV", "")
    emit({"type": "tool.result", "payload": {
        "call_id": "c1", "is_error": False,
        "text": "\n".join(entries) or "(empty directory)"}})
    emit({"type": "plan.update", "payload": {
        "env_keys": extra_keys,
        "DEMO_ECHO_ENV": echo}})
    time.sleep(delay)

    # 2) the actual answer
    answer = (
        f"This is the answer of the **demo engine**. I received the task: \"{task_line}\".\n\n"
        f"Working directory: `{args.cwd}`\n\n"
        "The job queue, event streaming, transcript and cost tracking all work — "
        "now point the agent definition at a real CLI (`claude` or `codex`) "
        "and the rest of the app stays exactly the same."
    )
    if echo:
        answer += f"\n\nVariable DEMO_ECHO_ENV = `{echo}`."
    for token in answer.replace("\n", " \n ").split(" "):
        emit({"type": "delta", "text": token + " "})
        time.sleep(delay / 2)

    # Write a file in the working directory — that is what produces a real diff in the UI
    # (with worktree isolation nothing lands in the actual repo).
    report = os.path.join(args.cwd or ".", "orch-demo-report.md")
    try:
        with open(report, "w", encoding="utf-8") as handle:
            handle.write(f"# Demo agent report\n\n{time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                         f"Task: {task_line}\n\n{answer}\n")
        emit({"type": "file.change", "payload": {"changes": [{"path": "orch-demo-report.md",
                                                             "action": "created"}]}})
    except OSError:
        pass

    emit({"type": "message", "text": answer, "role": "assistant"})
    time.sleep(delay)

    structured = None
    if args.schema:
        try:
            schema = json.loads(args.schema)
            structured = _sample_from_schema(schema)
        except json.JSONDecodeError:
            structured = None

    emit({
        "type": "turn.completed",
        "cost_usd": float(os.environ.get("DEMO_COST") or 0),
        "tokens_in": len(prompt) // 4,
        "tokens_out": len(answer) // 4,
        "structured_output": structured,
        "session_id": session_id,
    })
    return 0


def _sample_from_schema(schema: dict, depth: int = 0):
    """Builds a sample object that satisfies the schema (to test data passing inside a flow)."""
    if depth > 4:
        return None
    stype = schema.get("type")
    if stype == "object" or "properties" in schema:
        return {k: _sample_from_schema(v, depth + 1)
                for k, v in (schema.get("properties") or {}).items()}
    if stype == "array":
        return [_sample_from_schema(schema.get("items") or {}, depth + 1)]
    if stype == "number" or stype == "integer":
        return 1
    if stype == "boolean":
        return True
    if stype == "string":
        return "sample value"
    return "sample value"


if __name__ == "__main__":
    sys.exit(main())
