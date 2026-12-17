#!/usr/bin/env python3
"""Remote machine E2E: creates a "machine", starts the worker and dispatches a turn to it.

It exercises the whole client-server loop without a second physical computer (the worker
is a separate process, so the protocol, the authentication and the event stream are really
tested): hello -> job -> event* -> result -> turn status and diff.

    python tests/worker_smoke.py [base_url] [--keep]
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:8080"
PY = sys.executable if "venv" in sys.executable else str(ROOT / ".venv/bin/python")


def call(method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as res:
        payload = res.read()
        return json.loads(payload) if payload else None


def wait_for(predicate, timeout=30, interval=0.4, message="condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    raise TimeoutError(message)


def main() -> int:
    global BASE
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if args:
        BASE = args[0].rstrip("/")

    print(f"-> orchestrator: {BASE}")
    call("GET", "/api/health") if False else None

    runner = call("POST", "/api/runners", {"name": "Worker-test"})
    print(f"✓ machine created: {runner['name']} (secret: {runner['secret'][:12]}…)")
    assert runner["secret"].startswith("orch_"), "the secret should have the orch_ prefix"

    proc = subprocess.Popen(
        [PY, str(ROOT / "worker/worker.py"),
         "--url", BASE, "--id", runner["id"], "--secret", runner["secret"],
         "--name", "Worker-test", "--max-concurrency", "2", "--once"],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        start_new_session=True)

    try:
        wait_for(lambda: next((r for r in call("GET", "/api/runners")
                               if r["id"] == runner["id"]), {"online": False})["online"],
                 timeout=25, message="the worker did not connect")
        live = next(r for r in call("GET", "/api/runners") if r["id"] == runner["id"])
        print(f"✓ worker online: {live['host']} · engines: {[e['name'] for e in live['engines']]}")
        assert any(e["name"] == "demo" for e in live["engines"]), "the worker did not report the demo engine"

        projects = call("GET", "/api/projects")
        project = next((p for p in projects if p["name"] == "Demo repo"), None)
        agent = call("POST", "/api/agents", {
            "name": f"Remote {int(time.time()) % 10000}",
            "description": "agent on a remote machine",
            "engine": "demo", "permission_preset": "safe-edit",
            "project_id": project["id"] if project else None,
            "runner_id": runner["id"], "isolate_worktree": True,
        })
        print(f"✓ remote agent: {agent['name']}")

        session = call("POST", "/api/sessions", {"agent_id": agent["id"], "title": "remote turn"})
        turn = call("POST", f"/api/sessions/{session['id']}/turns",
                    {"prompt": "Write a short report to a file and summarize it."})

        def terminal():
            return call("GET", f"/api/turns/{turn['id']}")["status"] in (
                "succeeded", "failed", "timeout", "cancelled")

        wait_for(terminal, timeout=90, message="the remote turn did not finish")
        finished = call("GET", f"/api/turns/{turn['id']}")
        print(f"✓ remote turn: {finished['status']} ({finished.get('duration_s') or ''}"
              f"{(finished.get('output') or {}).get('duration_s', '')} s)")
        assert finished["status"] == "succeeded", f"expected success, got {finished['status']}: {finished.get('error')}"

        events = call("GET", f"/api/turns/{turn['id']}/events")
        kinds = {e["type"] for e in events}
        print(f"✓ events from the worker: {len(events)}, types: {sorted(kinds)}")
        assert {"message", "turn.completed"} & kinds or "tool.call" in kinds, "no events from the worker"

        out = finished.get("output") or {}
        assert out.get("runner_id") == runner["id"], "the turn is not marked as remote"
        print(f"✓ ran on: {out.get('runner_name')} (worktree: {out.get('worktree')})")
        if finished.get("diff_stat"):
            print(f"✓ diff from the worker: {finished['diff_stat'].strip().splitlines()[0][:60]}")

        # stop the worker and check the clear error
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=15)
        wait_for(lambda: not next((r for r in call("GET", "/api/runners")
                                   if r["id"] == runner["id"]), {"online": True})["online"],
                 timeout=20, message="the offline status was not recorded")
        print("✓ worker disconnected -> machine offline")

        session2 = call("POST", "/api/sessions", {"agent_id": agent["id"], "title": "offline"})
        turn2 = call("POST", f"/api/sessions/{session2['id']}/turns", {"prompt": "offline test"})
        wait_for(lambda: call("GET", f"/api/turns/{turn2['id']}")["status"] in
                 ("failed", "succeeded", "cancelled"), timeout=60, message="the offline turn")
        failed = call("GET", f"/api/turns/{turn2['id']}")
        assert failed["status"] == "failed", f"expected a failure, got {failed['status']}"
        assert "offline" in (failed.get("error") or "").lower(), failed.get("error")
        print(f"✓ turn while offline: {failed['status']} — \"{(failed.get('error') or '')[:70]}\"")

        call("POST", f"/api/runners/{runner['id']}/revoke", {})
        print("✓ secret revoked")
        print("\n✅ worker E2E OK")
        return 0
    finally:
        if proc.poll() is None:
            with_suppress = getattr(os, "killpg", None)
            if with_suppress:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


if __name__ == "__main__":
    sys.exit(main())
