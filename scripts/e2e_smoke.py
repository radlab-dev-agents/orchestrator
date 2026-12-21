#!/usr/bin/env python3
"""End-to-end smoke test against a running application.

It uses the `demo` engine, so it needs neither API keys nor a CLI. It checks:
project -> agents -> chat (turn + events) -> flow with an approval gate
-> worktree and diff. Usage:

    python scripts/e2e_smoke.py [http://127.0.0.1:8080]
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080"


def _token_from_env() -> str:
    """Reads APP_TOKEN from the repo .env (the app may enforce it)."""
    import os
    if os.environ.get("APP_TOKEN"):
        return os.environ["APP_TOKEN"]
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("APP_TOKEN="):
                return line.partition("=")[2].strip().strip('"').strip("'")
    return ""


TOKEN = _token_from_env()


def call(method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if TOKEN:
        req.add_header("X-App-Token", TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            payload = res.read().decode()
            return json.loads(payload) if payload else None
    except urllib.error.HTTPError as exc:
        raise SystemExit(
            f"HTTP {exc.code} {method} {path}: {exc.read().decode()[:500]}") from None


def wait_for(fn, timeout=90, interval=0.5, label=""):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    raise SystemExit(f"timeout: {label}")


def main() -> int:
    print(f"-> {BASE}")
    system = call("GET", "/api/system")
    print(f"  database: {system['database']} · engines: {', '.join(system['engines'])}")

    # the directory has to exist before the first turn: sessions created inside
    # the project start in its root_path
    Path("/tmp/projtest").mkdir(parents=True, exist_ok=True)
    project = call("POST", "/api/projects", {
        "name": "Smoke Test", "root_path": "/tmp/projtest",
        "description": "test repo"})
    print(f"  project: {project['name']} git={project.get('is_git')}")

    planner = call("POST", "/api/agents", {
        "name": f"Planner {int(time.time())}", "engine": "demo", "emoji": "🧠",
        "description": "Plans the work", "project_id": project["id"],
        "system_prompt": "You are an architect. You plan briefly.",
        "permission_preset": "readonly", "isolate_worktree": True})
    coder = call("POST", "/api/agents", {
        "name": f"Coder {int(time.time())}", "engine": "demo", "emoji": "🛠️",
        "description": "Implements the change", "project_id": project["id"],
        "permission_preset": "safe-edit", "isolate_worktree": True})
    print(f"  agents: {planner['name']}, {coder['name']}")

    # --- chat ---------------------------------------------------------------
    session = call("POST", "/api/sessions", {
        "agent_id": coder["id"], "title": "smoke", "isolate_worktree": False})
    turn = call("POST", f"/api/sessions/{session['id']}/turns",
                {"prompt": "Describe in one paragraph what you see in the directory."})
    final = wait_for(
        lambda: (t := call("GET", f"/api/turns/{turn['id']}")) and
        (t if t["status"] in ("succeeded", "failed", "cancelled", "timeout") else None),
        label="turn")
    events = call("GET", f"/api/turns/{turn['id']}/events")
    types = {}
    for event in events:
        types[event["type"]] = types.get(event["type"], 0) + 1
    print(f"  turn: {final['status']} · events {len(events)} · {types}")
    print(f"  worktree: {final.get('worktree_path')}")
    print(f"  diff: {final.get('diff_stat') or 'no changes'}")
    assert final["status"] == "succeeded", final
    assert len(events) > 3, "expected an event stream"

    # --- flow --------------------------------------------------------------
    flow = call("POST", "/api/flows", {
        "name": f"Plan → gate → implementation {int(time.time())}",
        "description": "smoke", "project_id": project["id"],
        "nodes": [
            {"key": "plan", "kind": "agent", "label": "Plan", "agent_id": planner["id"],
             "prompt": "Plan this: {{ inputs.task }}",
             "output_schema": {"type": "object", "properties": {"plan": {"type": "string"}}}},
            {"key": "gate", "kind": "approval", "label": "Approval", "message": "Approve the plan"},
            {"key": "code", "kind": "agent", "label": "Implementation", "agent_id": coder["id"],
             "prompt": "Implement the plan:\n{{ nodes.plan.output.plan }}"},
        ],
        "edges": [
            {"from": "plan", "to": "gate", "condition": "always"},
            {"from": "gate", "to": "code", "condition": "always"},
        ]})
    problems = call("POST", f"/api/flows/{flow['id']}/validate")
    print(f"  flow validation: {problems}")
    assert problems["ok"], problems

    run = call("POST", f"/api/flows/{flow['id']}/runs",
               {"inputs": {"task": "add unit tests"}, "isolate": True})
    gate = wait_for(
        lambda: next((n for n in call("GET", f"/api/flow-runs/{run['id']}")["node_runs"]
                      if n["node_key"] == "gate" and n["status"] == "waiting"), None),
        label="gate")
    print(f"  gate waiting: {gate['id'][:8]} — approving")
    call("POST", f"/api/node-runs/{gate['id']}/approve", {"decision": "approved"})

    done = wait_for(
        lambda: (r := call("GET", f"/api/flow-runs/{run['id']}")) and
        (r if r["flow_run"]["status"] not in ("running", "pending") else None),
        timeout=120, label="flow")
    print(f"  flow: {done['flow_run']['status']}")
    for node in done["node_runs"]:
        structured = (node.get("outputs") or {}).get("structured")
        print(f"    - {node['node_key']:6} {node['status']:10} "
              f"{json.dumps(structured, ensure_ascii=False)[:70] if structured else ''}")
    ctx = done["flow_run"]["context"]
    print(f"  flow worktree: {ctx.get('worktree_path')}")
    diff = call("GET", f"/api/flow-runs/{run['id']}/diff")
    print(f"  flow diff: {diff['stat'] or 'none'}")
    assert done["flow_run"]["status"] == "succeeded", done["flow_run"]

    # --- backup (export → import round-trip) ---------------------------------
    agents_before = call("GET", "/api/agents")
    document = call("GET", "/api/transfer/export")
    counts = {name: len(items) for name, items in document["sections"].items()}
    print(f"  backup: {' · '.join(f'{n}x{c}' for n, c in counts.items())}")
    assert counts["agents"] >= 2 and counts["flows"] >= 1, counts
    exported = {a["name"] for a in document["sections"]["agents"]}
    assert planner["name"] in exported and coder["name"] in exported
    report = call("POST", "/api/transfer/import",
                  {"document": document, "on_match": "skip"})
    total = report["total"]
    print(f"  backup re-import (skip): {total}")
    assert total["failed"] == 0, report["sections"]
    assert total["skipped"] == sum(counts.values()), total
    assert len(call("GET", "/api/agents")) == len(agents_before)   # no duplicates

    print("\n✅ smoke test finished successfully")
    return 0


if __name__ == "__main__":
    sys.exit(main())
