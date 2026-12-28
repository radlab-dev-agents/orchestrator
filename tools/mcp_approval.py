#!/usr/bin/env python3
"""MCP bridge: "may I run this tool?" → a question in the orchestrator UI.

Claude Code starts this script as an MCP server (`--mcp-config`) and calls the
`request_approval` tool whenever it wants to do something outside the allowlist. We create
an approval request in the orchestrator, wait for a human decision and return the answer in
the format the CLI expects:

    {"behavior": "allow", "updatedInput": {...}}
    {"behavior": "deny", "message": "..."}

Protocol: JSON-RPC 2.0 over stdio (one message per line), as in the MCP specification.
Environment variables (set by the orchestrator in the MCP configuration file):

    SYQENZA_BASE_URL, SYQENZA_TOKEN, SYQENZA_TURN_ID
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "orchestrator-approvals", "version": "1.0"}

BASE_URL = os.environ.get("SYQENZA_BASE_URL", "http://127.0.0.1:8080").rstrip("/")
TOKEN = os.environ.get("SYQENZA_TOKEN", "")
TURN_ID = os.environ.get("SYQENZA_TURN_ID", "")
WAIT_TIMEOUT = float(os.environ.get("SYQENZA_APPROVAL_TIMEOUT", "600"))


def log(message: str) -> None:
    print(f"[mcp-approval] {message}", file=sys.stderr, flush=True)


def api(method: str, path: str, body: dict | None = None, timeout: float = 30):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE_URL + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if TOKEN:
        request.add_header("X-App-Token", TOKEN)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read()
        return json.loads(payload) if payload else None


TOOL = {
    "name": "request_approval",
    "description": (
        "Ask a human to approve running a tool. Returns the decision in the "
        "behavior field (allow/deny). Always use it when the operation may change the system, "
        "delete data or reach the network."),
    "inputSchema": {
        "type": "object",
        "properties": {
            "tool_name": {"type": "string", "description": "tool name, e.g. Bash"},
            "input": {"type": "object", "description": "call arguments"},
            "reason": {"type": "string", "description": "why you need it"},
        },
        "required": ["tool_name"],
    },
}


def request_approval(arguments: dict) -> dict:
    tool_name = str(arguments.get("tool_name") or "unknown")
    tool_input = arguments.get("input") or {}
    reason = str(arguments.get("reason") or "")

    try:
        created = api("POST", f"/api/turns/{TURN_ID}/approvals", {
            "tool_name": tool_name,
            "tool_input": tool_input if isinstance(tool_input, dict) else {"value": tool_input},
            "reason": reason,
        })
    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
        log(f"cannot reach the orchestrator ({exc}) — denying")
        return {"behavior": "deny",
                "message": f"No connection to the orchestrator ({exc}). Do not perform this operation."}

    approval_id = created["id"]
    if created.get("status") in ("approved", "denied"):
        return _decision(created, tool_input)

    deadline = time.time() + WAIT_TIMEOUT
    while time.time() < deadline:
        try:
            decision = api("GET", f"/api/approvals/{approval_id}/wait?timeout=25", timeout=40)
        except (urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
            log(f"wait failed: {exc}")
            return {"behavior": "deny", "message": "Lost the connection to the orchestrator."}
        if decision.get("status") in ("approved", "denied", "expired"):
            return _decision(decision, tool_input)
    return {"behavior": "deny",
            "message": "The human did not answer in time — do not perform this operation."}


def _decision(payload: dict, tool_input: dict) -> dict:
    status = payload.get("status")
    note = (payload.get("note") or "").strip()
    if status == "approved":
        result = {"behavior": "allow", "updatedInput": tool_input}
        if note:
            result["message"] = note
        return result
    message = note or ("The human denied the request." if status == "denied"
                       else "The request expired without a decision.")
    return {"behavior": "deny", "message": message}


def handle(message: dict) -> dict | None:
    method = message.get("method")
    message_id = message.get("id")

    def reply(result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": message_id, "result": result}

    if method == "initialize":
        return reply({
            "protocolVersion": message.get("params", {}).get("protocolVersion", PROTOCOL_VERSION),
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        })
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply({"tools": [TOOL]})
    if method == "tools/call":
        params = message.get("params") or {}
        if params.get("name") != TOOL["name"]:
            return {"jsonrpc": "2.0", "id": message_id,
                    "error": {"code": -32601, "message": f"unknown tool: {params.get('name')}"}}
        decision = request_approval(params.get("arguments") or {})
        return reply({
            "content": [{"type": "text", "text": json.dumps(decision, ensure_ascii=False)}],
            "isError": False,
        })
    if method in ("resources/list", "prompts/list"):
        key = "resources" if method.startswith("resources") else "prompts"
        return reply({key: []})
    if message_id is None:
        return None
    return {"jsonrpc": "2.0", "id": message_id,
            "error": {"code": -32601, "message": f"unsupported method: {method}"}}


def main() -> int:
    if not TURN_ID:
        log("SYQENZA_TURN_ID is missing — the bridge cannot tell which turn the request belongs to")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        response = handle(message)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
