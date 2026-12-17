"""Approval bridge tests: the MCP configuration, CLI flags and the "remember" rules."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.engines.base import TurnRequest  # noqa: E402
from app.engines.claude import ClaudeEngine  # noqa: E402
from app.services import approvals as svc  # noqa: E402


def make_request(**kwargs) -> TurnRequest:
    base = dict(turn_id="t1", prompt="do something", user_prompt="do something", cwd="/tmp",
                permission_preset="safe-edit", max_turns=5)
    base.update(kwargs)
    return TurnRequest(**base)


def test_config_file_is_valid_mcp_json(tmp_path, monkeypatch):
    monkeypatch.setattr(svc.settings, "data_dir", tmp_path, raising=False) \
        if False else None
    import app.config as config_mod
    monkeypatch.setattr(config_mod.settings, "public_url", "http://orch.local:8080",
                        raising=False) if False else None

    target = svc.write_mcp_config("turn-123", base_url="http://orch.local:8080",
                                  python="/usr/bin/python3")
    config = json.loads(target.read_text(encoding="utf-8"))
    server = config["mcpServers"]["orchestrator"]
    assert server["command"] == "/usr/bin/python3"
    assert server["args"] == [str(svc.BRIDGE_SCRIPT)]
    assert server["env"]["ORCH_BASE_URL"] == "http://orch.local:8080"
    assert server["env"]["ORCH_TURN_ID"] == "turn-123"
    target.unlink()


def test_bridge_payload_has_everything_worker_needs():
    payload = svc.bridge_payload("turn-9")
    assert payload["turn_id"] == "turn-9"
    assert payload["script"].endswith("mcp_approval.py")
    assert payload["base_url"].startswith("http")
    assert isinstance(payload["timeout_s"], int)


def test_claude_uses_permission_prompt_tool_when_bridge_enabled():
    engine = ClaudeEngine()
    argv = engine.build_command(make_request(engine_opts={
        "approval_tool": svc.TOOL_NAME,
        "mcp_config": "/tmp/mcp.json",
    }))
    assert "--permission-prompt-tool" in argv
    assert argv[argv.index("--permission-prompt-tool") + 1] == svc.TOOL_NAME
    assert "--mcp-config" in argv
    assert argv[argv.index("--mcp-config") + 1] == "/tmp/mcp.json"
    # without a bridge it must not hang on approval questions
    assert "--permission-prompts" not in argv


def test_claude_refuses_to_hang_without_bridge():
    engine = ClaudeEngine()
    argv = engine.build_command(make_request())
    assert "--permission-prompt-tool" not in argv
    assert argv[argv.index("--permission-prompts") + 1] == "none"


def test_claude_autonomous_skips_bridge():
    engine = ClaudeEngine()
    argv = engine.build_command(make_request(
        permission_preset="autonomous", allow_dangerous=True,
        engine_opts={"approval_tool": svc.TOOL_NAME}))
    assert "--permission-prompt-tool" not in argv      # "no questions" = no bridge
    assert "--dangerously-skip-permissions" in argv


def test_bridge_script_speaks_mcp(tmp_path):
    """The real bridge script answers initialize and tools/list (stdio JSON-RPC)."""
    import subprocess

    script = svc.BRIDGE_SCRIPT
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    proc = subprocess.run(
        [sys.executable, str(script)],
        input="\n".join(json.dumps(m) for m in messages) + "\n",
        capture_output=True, text=True, timeout=20,
        env={"ORCH_TURN_ID": "t1", "ORCH_BASE_URL": "http://127.0.0.1:1",
             "PATH": "/usr/bin:/bin"})
    lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
    by_id = {line["id"]: line for line in lines}
    assert by_id[1]["result"]["serverInfo"]["name"] == "orchestrator-approvals"
    assert by_id[1]["result"]["capabilities"] == {"tools": {}}
    tools = by_id[2]["result"]["tools"]
    assert tools[0]["name"] == "request_approval"
    assert "tool_name" in tools[0]["inputSchema"]["properties"]
