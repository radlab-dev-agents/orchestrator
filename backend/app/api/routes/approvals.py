"""Approvals of individual tool calls (MCP bridge) and human decisions."""
from __future__ import annotations

import asyncio
from datetime import UTC

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...config import settings
from ...db import session_scope
from ...models import Approval, ApprovalRule, ChatSession, Turn, utcnow
from ...realtime import bus
from ...services import approvals as approvals_svc
from ...services.notifications import notify
from .common import _log
from .schemas import ApprovalIn, ToolDecisionIn

router = APIRouter()


# --------------------------------------------------------------------------- #
#  Approvals of individual tool calls (MCP bridge)
# --------------------------------------------------------------------------- #
def _approval_out(row: Approval) -> dict:
    return {"id": row.id, "turn_id": row.turn_id, "tool_name": row.tool_name,
            "tool_input": row.tool_input, "status": row.status, "note": row.note,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "decided_at": row.decided_at.isoformat() if row.decided_at else None}


@router.post("/turns/{turn_id}/approvals")
async def create_approval(turn_id: str, body: ApprovalIn):
    """Called by the MCP bridge during a turn. May answer immediately (a rule matched)."""
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        session = await db.get(ChatSession, turn.session_id)
        rule = (await approvals_svc.rule_for(db, turn.session_id, body.tool_name)
                if session else None)
        row = Approval(turn_id=turn_id, tool_name=body.tool_name,
                       tool_input=body.tool_input, status="pending",
                       note=body.reason)
        db.add(row)
        await db.flush()
        if rule:
            row.status = "approved" if rule == "allow" else "denied"
            row.note = f"{rule} automatically (session rule)"
            row.decided_at = utcnow()
        _log(db, "approval.requested", "turn", turn_id,
             {"tool": body.tool_name, "auto": bool(rule)})
        payload = _approval_out(row)
    if not rule:
        await bus.publish(f"turn:{turn_id}", {
            "kind": "approval.requested", "approval": payload})
        await bus.publish("global", {"kind": "approval.requested", "turn_id": turn_id,
                                     "approval": payload})
        await notify("approval.pending", f"Approval needed: {body.tool_name}",
                    {"turn_id": turn_id, "approval_id": payload.get("id"),
                     "tool": body.tool_name, "reason": (body.reason or "")[:300]})
    return payload


@router.get("/approvals/{approval_id}")
async def get_approval(approval_id: str):
    async with session_scope() as db:
        row = await db.get(Approval, approval_id)
        if row is None:
            raise HTTPException(404, "approval request does not exist")
        return _approval_out(row)


@router.get("/approvals/{approval_id}/wait")
async def wait_approval(approval_id: str, timeout: float = 25):
    """Long-poll for the MCP bridge — returns once a human makes a decision."""
    deadline = asyncio.get_running_loop().time() + max(1.0, min(timeout, 60))
    while True:
        async with session_scope() as db:
            row = await db.get(Approval, approval_id)
            if row is None:
                raise HTTPException(404, "approval request does not exist")
            if row.status != "pending":
                return _approval_out(row)
            if row.created_at is not None:
                age = (utcnow() - row.created_at.replace(tzinfo=UTC)).total_seconds()
                if age > settings.approval_timeout_s:
                    row.status = "expired"
                    row.note = "expired without a decision"
                    row.decided_at = utcnow()
                    await db.flush()
                    payload = _approval_out(row)
                    return payload
        if asyncio.get_running_loop().time() > deadline:
            async with session_scope() as db:
                row = await db.get(Approval, approval_id)
                return _approval_out(row) if row else {"status": "pending"}
        await asyncio.sleep(0.4)


@router.post("/approvals/{approval_id}/decide")
async def decide_approval(approval_id: str, body: ToolDecisionIn):
    async with session_scope() as db:
        row = await db.get(Approval, approval_id)
        if row is None:
            raise HTTPException(404, "approval request does not exist")
        if row.status != "pending":
            return _approval_out(row)
        row.status = "approved" if body.decision == "allow" else "denied"
        row.note = body.note
        row.decided_at = utcnow()
        if body.remember and row.turn_id:
            turn = await db.get(Turn, row.turn_id)
            if turn is not None:
                await approvals_svc.remember(db, turn.session_id, row.tool_name,
                                             body.decision)
        _log(db, f"approval.{row.status}", "approval", row.id, {"tool": row.tool_name})
        payload = _approval_out(row)
    await bus.publish(f"turn:{payload['turn_id']}", {
        "kind": "approval.decided", "approval": payload})
    await bus.publish("global", {"kind": "approval.decided", "approval": payload})
    return payload


@router.get("/approvals")
async def list_approvals(turn_id: str | None = None, status: str | None = None,
                         limit: int = 50):
    async with session_scope() as db:
        query = sa.select(Approval).order_by(Approval.created_at.desc()).limit(limit)
        if turn_id:
            query = query.where(Approval.turn_id == turn_id)
        if status:
            query = query.where(Approval.status == status)
        rows = (await db.execute(query)).scalars().all()
        return [_approval_out(r) for r in rows]


# --------------------------------------------------------------------------- #
#  "Remember for this session" rules — the management the chat never had
# --------------------------------------------------------------------------- #
@router.get("/approval-rules")
async def list_approval_rules(session_id: str | None = None, limit: int = 200):
    """Every remembered rule, with the session and agent it belongs to."""
    async with session_scope() as db:
        stmt = (sa.select(ApprovalRule, ChatSession.title)
                .join(ChatSession, ChatSession.id == ApprovalRule.session_id)
                .order_by(ApprovalRule.created_at.desc()).limit(limit))
        if session_id:
            stmt = stmt.where(ApprovalRule.session_id == session_id)
        rows = (await db.execute(stmt)).all()
        return [{"id": rule.id, "session_id": rule.session_id,
                 "session_title": title, "tool_name": rule.tool_name,
                 "decision": rule.decision,
                 "created_at": rule.created_at.isoformat() if rule.created_at else None}
                for rule, title in rows]


@router.delete("/approval-rules/{rule_id}")
async def delete_approval_rule(rule_id: str):
    """Forget one rule without touching the session it was remembered in."""
    async with session_scope() as db:
        rule = await db.get(ApprovalRule, rule_id)
        if rule is None:
            raise HTTPException(404, "rule does not exist")
        tool = rule.tool_name
        _log(db, "approval.rule_deleted", "session", rule.session_id, {"tool": tool})
        await db.delete(rule)
    return {"ok": True}
