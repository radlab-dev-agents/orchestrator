"""Approvals of individual tool calls (MCP bridge) and human decisions."""
from __future__ import annotations

import asyncio
from datetime import UTC

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...config import settings
from ...db import session_scope
from ...flows.order import undecided
from ...models import Approval, ApprovalRule, ChatSession, Flow, FlowRun, NodeRun, Turn, utcnow
from ...realtime import bus
from ...services import approvals as approvals_svc
from ...services import budgets, notify_rules
from ...services.decide_links import link_for
from ...services.notifications import notify_soon
from .common import _log
from .schemas import ApprovalIn, BudgetDecisionIn, ToolDecisionIn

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
        row = Approval(turn_id=turn_id, node_run_id=turn.node_run_id, tool_name=body.tool_name,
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
        notify_soon("approval.pending", f"Approval needed: {body.tool_name}",
                    {"turn_id": turn_id, "approval_id": payload["id"],
                     "tool": body.tool_name, "reason": (body.reason or "")[:300]},
                    link_for("tool", payload["id"]),
                    channels=await notify_rules.decision_channels(turn_id=turn_id),
                    app_link=(await notify_rules.told_about_answer(turn_id))[1],
                    buttons=[{"label": "Allow", "decision": "yes"},
                             {"label": "Deny", "decision": "no"}])
    return payload


@router.post("/budget-questions/{ident}")
async def decide_budget(ident: str, body: BudgetDecisionIn):
    """Go on past a cost limit (as much again as it was), or stop the run."""
    async with session_scope() as db:
        state = await budgets.question(db, ident)
        if state is None:
            raise HTTPException(409, "this limit no longer waits for a decision")
        if body.decision == "allow":
            limit = await budgets.allow_more(db, state)
            _log(db, "budget.raised", state["scope"], state["id"], {"limit_usd": round(limit, 4)})
        elif state["scope"] == "month":
            raise HTTPException(400, "nothing to stop: work simply waits for the next month")
    if body.decision == "stop":
        from .flows import cancel_flow_run
        await cancel_flow_run(state["id"])
    await bus.publish("global", {"kind": "budget.decided", "id": ident, "decision": body.decision})
    return {"ok": True, "scope": state["scope"], "id": state["id"], "decision": body.decision}


# Registered before /approvals/{approval_id} on purpose: FastAPI resolves in
# order, and the literal "pending" would otherwise be eaten as an approval id.
@router.get("/approvals/pending")
async def pending_approvals(project_id: str | None = None,
                            run_id: str | None = None,
                            flow_id: str | None = None,
                            limit: int = 100):
    """Everything still waiting on a human, in one list.

    Two kinds share the amber chip across the UI: approval gates of runs that
    are still open (a node_run parked on ``waiting``) and pending tool
    approvals from the MCP bridge — whether they hang off a chat turn or a
    flow node. The project page reads it for its section, the flows and runs
    lists for their status chips.
    """
    items: list[dict] = []
    async with session_scope() as db:
        # --- gates: approval nodes of runs that are still open ---------------
        gates = (sa.select(NodeRun, FlowRun.flow_id, Flow)
                 .join(FlowRun, NodeRun.flow_run_id == FlowRun.id)
                 .join(Flow, FlowRun.flow_id == Flow.id)
                 .where(NodeRun.status == "waiting",
                        FlowRun.status.in_(("pending", "running", "waiting"))))
        if project_id:
            gates = gates.where(FlowRun.project_id == project_id)
        if run_id:
            gates = gates.where(NodeRun.flow_run_id == run_id)
        if flow_id:
            gates = gates.where(FlowRun.flow_id == flow_id)
        gates = gates.order_by(NodeRun.created_at).limit(limit)
        for node, _flow_id, flow in (await db.execute(gates)).all():
            nodes = {n.get("key"): n
                     for n in ((flow.graph or {}).get("nodes") or [])}
            definition = nodes.get(node.node_key) or {}
            items.append({
                "kind": "gate", "id": node.id, "run_id": node.flow_run_id,
                "flow_id": flow.id, "flow_name": flow.name,
                "node_key": node.node_key,
                "label": definition.get("label") or node.node_key,
                "message": definition.get("message") or "",
                # A clash of changes is not a yes/no question: it is settled in the run.
                "merge": bool((node.outputs or {}).get("merge_conflict")),
                "choose": undecided(node.outputs),
                "created_at": node.created_at.isoformat() if node.created_at else None,
            })

        # --- tool approvals: the bridge, on a chat turn or a flow node -------
        tools = (sa.select(Approval, Turn.session_id, ChatSession.title,
                           NodeRun.flow_run_id, FlowRun.flow_id, Flow.name)
                 .outerjoin(Turn, Approval.turn_id == Turn.id)
                 .outerjoin(ChatSession, Turn.session_id == ChatSession.id)
                 .outerjoin(NodeRun, Approval.node_run_id == NodeRun.id)
                 .outerjoin(FlowRun, NodeRun.flow_run_id == FlowRun.id)
                 .outerjoin(Flow, FlowRun.flow_id == Flow.id)
                 .where(Approval.status == "pending"))
        if project_id:
            tools = tools.where(sa.or_(ChatSession.project_id == project_id,
                                       FlowRun.project_id == project_id))
        if run_id:
            tools = tools.where(NodeRun.flow_run_id == run_id)
        if flow_id:
            tools = tools.where(FlowRun.flow_id == flow_id)
        tools = tools.order_by(Approval.created_at).limit(limit)
        for row in (await db.execute(tools)).all():
            approval, session_id, session_title, run_id_, flow_id_, flow_name = row
            items.append({
                "kind": "tool", "id": approval.id,
                "tool_name": approval.tool_name, "note": approval.note,
                "turn_id": approval.turn_id, "session_id": session_id,
                "session_title": session_title, "run_id": run_id_,
                "flow_id": flow_id_, "flow_name": flow_name,
                "created_at": approval.created_at.isoformat() if approval.created_at else None,
            })

        # --- cost limits that hold work back: a run's belongs to its project,
        # the month's to everybody ---------------------------------------------
        for state in await budgets.blocked(db):
            run = await db.get(FlowRun, state["id"]) if state["scope"] == "run" else None
            if (run_id and (run is None or run.id != run_id)) \
                    or (flow_id and (run is None or run.flow_id != flow_id)) \
                    or (project_id and run is not None and run.project_id != project_id):
                continue
            items.append({
                "kind": "budget", "id": budgets.question_id(state), "scope": state["scope"],
                "run_id": run.id if run else None, "flow_id": state.get("flow_id"),
                "flow_name": state.get("flow_name"), "spent": state["spent"],
                "limit": state["limit"], "step": state["step"], "created_at": None,
            })

    # oldest first — the longest wait is the most urgent
    items.sort(key=lambda item: item["created_at"] or "")
    return items[:limit]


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
