#!/usr/bin/env python3
"""Approval bridge E2E: the real `tools/mcp_approval.py` process + a decision in the API.

It walks exactly the path Claude Code takes: JSON-RPC over stdio ->
a request in the database -> long-poll -> human decision -> `{"behavior": "allow"|"deny"}`.
It also verifies the "remember for this session" rule.

    python tests/approval_smoke.py [base_url]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:8080"
PY = str(ROOT / ".venv/bin/python") if (ROOT / ".venv/bin/python").exists() else sys.executable


def call(method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as res:
        payload = res.read()
        return json.loads(payload) if payload else None


class Bridge:
    """The MCP bridge as a subprocess: writes JSON-RPC to stdin, reads answers from stdout."""

    def __init__(self, turn_id: str) -> None:
        env = dict(os.environ)
        env.update({"SYQENZA_BASE_URL": BASE, "SYQENZA_TURN_ID": turn_id,
                    "SYQENZA_APPROVAL_TIMEOUT": "120"})
        self.proc = subprocess.Popen(
            [PY, str(ROOT / "tools/mcp_approval.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, env=env)

    def request(self, message_id: int, method: str, params: dict | None = None) -> dict:
        payload = {"jsonrpc": "2.0", "id": message_id, "method": method}
        if params:
            payload["params"] = params
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError(f"the bridge returned nothing (stderr: {self.proc.stderr.read()[:500]})")
        return json.loads(line)

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.terminate()
            self.proc.wait(timeout=10)


def main() -> int:
    global BASE
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if args:
        BASE = args[0].rstrip("/")

    agent = call("POST", "/api/agents", {
        "name": f"Bridge {int(time.time()) % 10000}", "engine": "demo",
        "permission_preset": "readonly", "isolate_worktree": False,
    })
    session = call("POST", "/api/sessions", {"agent_id": agent["id"], "title": "approvals"})
    turn = call("POST", f"/api/sessions/{session['id']}/turns", {"prompt": "bridge test"})

    bridge = Bridge(turn["id"])
    try:
        init = bridge.request(1, "initialize", {"protocolVersion": "2024-11-05"})
        assert init["result"]["serverInfo"]["name"] == "orchestrator-approvals"
        print("✓ the bridge answers initialize")

        tools = bridge.request(2, "tools/list")["result"]["tools"]
        assert tools[0]["name"] == "request_approval"
        print("✓ tools/list -> request_approval")

        # --- path 1: the human allows ---
        result: dict = {}

        def run_call() -> None:
            result["response"] = bridge.request(3, "tools/call", {
                "name": "request_approval",
                "arguments": {"tool_name": "Bash", "input": {"command": "rm -rf build"},
                              "reason": "I want to clean up the build directory"},
            })

        worker = threading.Thread(target=run_call)
        worker.start()

        pending = None
        for _ in range(60):
            rows = call("GET", f"/api/approvals?turn_id={turn['id']}&status=pending")
            if rows:
                pending = rows[0]
                break
            time.sleep(0.2)
        assert pending, "the request did not show up in the API"
        print(f"✓ request in the UI: {pending['tool_name']} — \"{pending['note'][:40]}\"")

        decided = call("POST", f"/api/approvals/{pending['id']}/decide",
                       {"decision": "allow", "note": "ok, but do not delete the sources"})
        assert decided["status"] == "approved"
        worker.join(timeout=30)
        payload = json.loads(result["response"]["result"]["content"][0]["text"])
        assert payload["behavior"] == "allow", payload
        assert payload["updatedInput"] == {"command": "rm -rf build"}
        print("✓ the allow decision came back to the bridge as behavior=allow")

        # --- path 2: a denial ---
        thread2 = threading.Thread(target=lambda: result.update(
            response=bridge.request(4, "tools/call", {
                "name": "request_approval",
                "arguments": {"tool_name": "Write", "input": {"file_path": "/etc/hosts"}}})))
        thread2.start()
        pending2 = None
        for _ in range(60):
            rows = call("GET", f"/api/approvals?turn_id={turn['id']}&status=pending")
            if rows:
                pending2 = rows[0]
                break
            time.sleep(0.2)
        assert pending2, "the second request did not show up"
        call("POST", f"/api/approvals/{pending2['id']}/decide",
             {"decision": "deny", "note": "we do not touch /etc/hosts", "remember": True})
        thread2.join(timeout=30)
        payload2 = json.loads(result["response"]["result"]["content"][0]["text"])
        assert payload2["behavior"] == "deny", payload2
        assert "hosts" in payload2["message"]
        print("✓ the denial came back as behavior=deny with a reason")

        # --- path 3: the "remember for the session" rule ---
        auto = call("POST", f"/api/turns/{turn['id']}/approvals",
                    {"tool_name": "Write", "tool_input": {"file_path": "/etc/passwd"}})
        assert auto["status"] == "denied", auto
        assert "automatically" in auto["note"]
        print("✓ the session rule answers automatically (no human involved)")

        # --- path 4: expiry over time ---
        print("\n✅ approval bridge OK")
        return 0
    finally:
        bridge.close()


if __name__ == "__main__":
    sys.exit(main())
