"""Approval bridge: the MCP configuration file + the "remember for session" rules.

The CLI (Claude Code) launches `tools/mcp_approval.py` as an MCP server and calls
`request_approval`. The bridge talks to us over HTTP, we surface the question in the UI.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import ApprovalRule

TOOL_NAME = "mcp__orchestrator__request_approval"
BRIDGE_SCRIPT = Path(__file__).resolve().parents[3] / "tools" / "mcp_approval.py"


def config_path(turn_id: str) -> Path:
    return settings.data_dir / "mcp" / f"{turn_id}.json"


def write_mcp_config(turn_id: str, base_url: str | None = None,
                     python: str | None = None) -> Path:
    """Creates the `--mcp-config` file for the CLI (locally or on a remote machine)."""
    target = config_path(turn_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    config = {
        "mcpServers": {
            "orchestrator": {
                "command": python or sys.executable,
                "args": [str(BRIDGE_SCRIPT)],
                "env": {
                    "SYQENZA_BASE_URL": base_url or settings.base_url,
                    "SYQENZA_TOKEN": settings.auth_token,
                    "SYQENZA_TURN_ID": turn_id,
                    "SYQENZA_APPROVAL_TIMEOUT": str(int(settings.approval_timeout_s)),
                },
            },
        },
    }
    target.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return target


def bridge_payload(turn_id: str) -> dict:
    """What the worker receives so it can build an identical configuration locally."""
    return {
        "script": str(BRIDGE_SCRIPT),
        "base_url": settings.base_url,
        "token": settings.auth_token,
        "turn_id": turn_id,
        "timeout_s": int(settings.approval_timeout_s),
    }


async def rule_for(db: AsyncSession, session_id: str, tool_name: str) -> str | None:
    rule = (await db.execute(
        sa.select(ApprovalRule).where(
            ApprovalRule.session_id == session_id,
            ApprovalRule.tool_name == tool_name))).scalars().first()
    return rule.decision if rule else None


async def remember(db: AsyncSession, session_id: str, tool_name: str, decision: str) -> None:
    existing = (await db.execute(
        sa.select(ApprovalRule).where(
            ApprovalRule.session_id == session_id,
            ApprovalRule.tool_name == tool_name))).scalars().first()
    if existing is not None:
        existing.decision = decision
        return
    db.add(ApprovalRule(session_id=session_id, tool_name=tool_name, decision=decision))
