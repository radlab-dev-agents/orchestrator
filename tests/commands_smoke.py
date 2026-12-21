#!/usr/bin/env python3
"""Predefined-command E2E: library CRUD -> machine assignment -> flow run.

Creates a machine, starts a real worker process (the "remote" side, same
protocol as a second computer), then walks the whole feature: a command on the
remote machine, a local one and an inline node in one flow — plus the delete
guard and the validation of a dangling reference.

    python tests/commands_smoke.py [base_url]
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:8080"
PY = sys.executable if "venv" in sys.executable else str(ROOT / ".venv/bin/python")


def call(method: str, path: str, body=None, expect: int | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            payload = res.read()
            code = res.status
            parsed = json.loads(payload) if payload else None
    except urllib.error.HTTPError as exc:
        code = exc.code
        parsed = json.loads(exc.read() or b"null")
    if expect is not None and code != expect:
        raise SystemExit(f"FAIL {method} {path}: HTTP {code} (expected {expect}): {parsed}")
    if expect is None and code >= 400:
        raise SystemExit(f"FAIL {method} {path}: HTTP {code}: {parsed}")
    return parsed


def wait_for(predicate, timeout=60, interval=0.5, message="condition"):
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

    # 1) a machine + a worker process (the "remote" side)
    runner = call("POST", "/api/runners", {"name": "commands-smoke"})
    print(f"✓ machine created: {runner['id'][:8]}…")
    # Flows live inside a project now — the script nodes run in its directory.
    project = call("POST", "/api/projects",
                   {"name": f"commands-smoke-{int(time.time())}", "root_path": str(ROOT)})
    print(f"✓ project created: {project['id'][:8]}…")
    proc = subprocess.Popen(
        [PY, str(ROOT / "worker/worker.py"), "--url", BASE,
         "--id", runner["id"], "--secret", runner["secret"],
         "--name", "commands-smoke", "--once"],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, start_new_session=True)
    try:
        wait_for(lambda: next((r for r in call("GET", "/api/runners")
                               if r["id"] == runner["id"]), {"online": False})["online"],
                 timeout=25, message="the worker did not connect")
        print("✓ worker online")

        # 2) the command library
        remote_cmd = call("POST", "/api/commands", {
            "name": "Remote echo", "description": "runs on the worker",
            "command": "echo remote-hello-from-$HOSTNAME",
            "timeout_s": 30, "runner_id": runner["id"]})
        local_cmd = call("POST", "/api/commands", {
            "name": "Local echo", "command": "echo local-hello", "timeout_s": 30})
        print(f"✓ commands created: {remote_cmd['name']} (machine), "
              f"{local_cmd['name']} (local)")

        live = next(r for r in call("GET", "/api/runners") if r["id"] == runner["id"])
        assert live["commands"] == 1, live
        print(f"✓ the machine card shows {live['commands']} command(s)")

        # 3) a flow: script node on the remote machine + local + inline nodes
        flow = call("POST", "/api/flows", {
            "name": "commands-smoke", "description": "",
            "nodes": [
                {"key": "remote", "kind": "script", "label": "Remote",
                 "command_id": remote_cmd["id"], "command": remote_cmd["command"],
                 "position": {"x": 60, "y": 40}},
                {"key": "local", "kind": "script", "label": "Local",
                 "command_id": local_cmd["id"], "command": local_cmd["command"],
                 "position": {"x": 60, "y": 180}},
                {"key": "adhoc", "kind": "script", "label": "Ad hoc",
                 "command": "echo ad-hoc-inline",
                 "position": {"x": 60, "y": 320}},
            ],
            "edges": [
                {"from": "remote", "to": "local", "condition": "always"},
                {"from": "local", "to": "adhoc", "condition": "always"},
            ],
            "project_id": project["id"]})
        verdict = call("POST", f"/api/flows/{flow['id']}/validate", {})
        assert verdict["ok"], verdict
        print("✓ flow created and validates")

        # 4) run it — every node must succeed, on its own machine
        run = call("POST", f"/api/flows/{flow['id']}/runs",
                   {"inputs": {}, "isolate": False})
        state: dict = {}

        def finished():
            nonlocal state
            state = call("GET", f"/api/flow-runs/{run['id']}")
            return state["flow_run"]["status"] in ("succeeded", "failed", "cancelled")

        wait_for(finished, timeout=90, message="the flow run did not finish")
        nodes = {n["node_key"]: n for n in state["node_runs"]}
        for key in ("remote", "local", "adhoc"):
            node = nodes.get(key, {})
            outputs = node.get("outputs") or {}
            print(f"   [{key}] {node.get('status')} · "
                  f"runner={(outputs.get('structured') or {}).get('runner')} · "
                  f"text={(outputs.get('text') or '').strip()[:70]!r}")
        assert state["flow_run"]["status"] == "succeeded", state["flow_run"].get("error")
        assert "remote-hello-from-" in nodes["remote"]["outputs"]["text"]
        assert nodes["remote"]["outputs"]["structured"]["runner"] == "commands-smoke"
        assert "local-hello" in nodes["local"]["outputs"]["text"]
        assert nodes["local"]["outputs"]["structured"]["runner"] == "local"
        assert "ad-hoc-inline" in nodes["adhoc"]["outputs"]["text"]
        print("✓ the remote command ran on the worker, the local ones here")

        # 5) delete guard: a command used by a flow node cannot be deleted
        call("DELETE", f"/api/commands/{remote_cmd['id']}", expect=409)
        print("✓ DELETE of a used command refused with 409")

        # 6) after detaching every node, the delete goes through
        call("PATCH", f"/api/flows/{flow['id']}", {
            "name": flow["name"], "description": "", "project_id": project["id"],
            "nodes": [{"key": "x", "kind": "script", "command": "echo x",
                       "label": "x", "position": {"x": 0, "y": 0}}],
            "edges": []})
        call("DELETE", f"/api/commands/{remote_cmd['id']}", expect=200)
        print("✓ after detaching, DELETE succeeds")

        # 7) validation flags a dangling reference
        flow2 = call("POST", "/api/flows", {
            "name": "commands-smoke dangling", "description": "",
            "project_id": project["id"],
            "nodes": [{"key": "x", "kind": "script", "label": "x",
                       "command_id": remote_cmd["id"], "command": "",
                       "position": {"x": 0, "y": 0}}],
            "edges": []})
        verdict = call("POST", f"/api/flows/{flow2['id']}/validate", {})
        assert not verdict["ok"] and any("command does not exist" in p
                                         for p in verdict["problems"]), verdict
        print("✓ validation catches a dangling command reference")

        print("\nALL CHECKS PASSED")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
