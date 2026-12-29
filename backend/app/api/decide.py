"""The page behind a signed link (`services/decide_links.py`): one question, two buttons.

It lives outside `/api` on purpose — a phone has no app token, the link is the permission.
Nothing is decided by opening it (chat apps open links to preview them), only by the form,
and the page shows nothing beyond the one decision it was made for.
"""
from __future__ import annotations

import json
from datetime import UTC, timedelta
from pathlib import Path

import sqlalchemy as sa
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ..config import settings
from ..db import session_scope
from ..flows.order import incoming_edges, undecided
from ..models import Agent, Approval, ChatSession, Flow, FlowRun, NodeRun, Turn, utcnow
from ..services import budgets, versions, worktrees
from ..services.decide_links import open_link
from .routes.approvals import decide_approval, decide_budget
from .routes.flows import approve_node
from .routes.schemas import BudgetDecisionIn, DecisionIn, ToolDecisionIn

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))

MAX_TEXT = 6000
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",          # the address is the permission
    "X-Robots-Tag": "noindex",
    "Content-Security-Policy":
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
}


def _clip(text) -> str:
    text = str(text or "").strip()
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n… (shortened)"


def _tool_blocks(tool_input: dict) -> list[tuple[str, str]]:
    """What the tool wants to do, one block per argument — the whole of it, not a summary."""
    blocks = []
    for name, value in (tool_input or {}).items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
        blocks.append((name.replace("_", " "), _clip(text)))
    return blocks


async def _tool_page(db, ident: str) -> dict | None:
    row = await db.get(Approval, ident)
    if row is None:
        return None
    turn = await db.get(Turn, row.turn_id) if row.turn_id else None
    session = await db.get(ChatSession, turn.session_id) if turn else None
    agent = await db.get(Agent, session.agent_id) if session else None
    status = row.status
    asked = row.created_at if row.created_at is None or row.created_at.tzinfo \
        else row.created_at.replace(tzinfo=UTC)
    if status == "pending" and asked is not None \
            and utcnow() - asked > timedelta(seconds=settings.approval_timeout_s):
        status = "expired"
    return {
        "state": {"pending": "open", "approved": "yes", "denied": "no"}.get(status, "expired"),
        "title": f"{agent.name if agent else 'An agent'} wants to use {row.tool_name}",
        "where": session.title if session else "",
        "message": row.note if status == "pending" else "",
        "blocks": _tool_blocks(row.tool_input), "changes": "",
        "yes": "Allow", "no": "Deny",
    }


async def _gate_page(db, ident: str) -> dict | None:
    node_run = await db.get(NodeRun, ident)
    run = await db.get(FlowRun, node_run.flow_run_id) if node_run else None
    flow = await db.get(Flow, run.flow_id) if run else None
    if flow is None:
        return None
    graph = await versions.graph_for_run(db, run, flow) or {}
    nodes = {n.get("key"): n for n in graph.get("nodes") or []}
    definition = nodes.get(node_run.node_key) or {}
    outputs = node_run.outputs or {}
    if node_run.status == "waiting":
        state = "open" if run.status in ("pending", "running", "waiting") \
            and not outputs.get("merge_conflict") and not undecided(outputs) else "expired"
    else:
        decision = (outputs.get("structured") or {}).get("decision") \
            if isinstance(outputs.get("structured"), dict) else ""
        state = {"approved": "yes", "rejected": "no"}.get(decision, "expired")
    blocks = []
    task = (run.inputs or {}).get("task")
    if task:
        blocks.append(("task", _clip(task)))
    before = [e["from"] for e in incoming_edges(nodes, graph.get("edges") or [],
                                                node_run.node_key)]
    done = {n.node_key: n for n in (await db.execute(
        sa.select(NodeRun).where(NodeRun.flow_run_id == run.id,
                              NodeRun.node_key.in_(before)))).scalars()}
    for key in before:
        text = ((done[key].outputs or {}).get("text") or "") if key in done else ""
        if text.strip():
            blocks.append((nodes[key].get("label") or key, _clip(text)))
    context = run.context or {}
    return {
        "state": state, "title": definition.get("label") or node_run.node_key,
        "where": flow.name, "message": definition.get("message") or "",
        "blocks": blocks, "yes": "Approve", "no": "Reject",
        "worktree": context.get("worktree_path"), "base": context.get("fork_commit") or "HEAD",
        "changes": "",
    }


async def _budget_page(db, ident: str) -> dict | None:
    state = await budgets.question(db, ident)
    if state is None:
        return {"state": await budgets.answer(db, ident), "title": "Cost limit",
                "where": "", "message": ""}
    month = state["scope"] == "month"
    spent = f"${state['spent']:.2f} of ${state['limit']:.2f} is spent."
    return {
        "state": "open", "title": "This month's cost limit is used up" if month
        else "The run used up its cost limit",
        "where": "" if month else state["flow_name"],
        "message": f"{spent} Nothing new starts until you decide." if month
        else f"{spent} The next step waits for you.",
        "blocks": [], "changes": "", "no_note": True,
        "yes": f"Allow ${state['step']:.2f} more", "no": "" if month else "Stop the run",
    }


PAGES = {"gate": _gate_page, "tool": _tool_page, "budget": _budget_page}


async def _page(token: str) -> tuple[str, str, dict]:
    opened = open_link(token)
    if opened is None:
        raise HTTPException(404, "this link is not valid")
    kind, ident = opened
    async with session_scope() as db:
        page = await PAGES[kind](db, ident)
    if page is None:
        raise HTTPException(404, "this decision no longer exists")
    worktree = page.pop("worktree", None)
    if page["state"] == "open" and worktree and Path(worktree).is_dir():
        page["changes"] = _clip(await worktrees.diff_stat(worktree, page["base"]))
    return kind, ident, page


def _render(request: Request, page: dict, status: int = 200) -> HTMLResponse:
    return templates.TemplateResponse(request, "decide.html", {"page": page},
                                      status_code=status, headers=HEADERS)


@router.get("/a/{token}", response_class=HTMLResponse)
async def show_decision(request: Request, token: str):
    try:
        _, _, page = await _page(token)
    except HTTPException as exc:
        return _render(request, {"state": "missing", "title": "Nothing to decide here",
                                 "message": f"Sorry, {exc.detail}."}, exc.status_code)
    return _render(request, page)


@router.post("/a/{token}")
async def make_decision(request: Request, token: str,
                        decision: str = Form(pattern="^(yes|no)$"),
                        note: str = Form(default="", max_length=4000)):
    try:
        kind, ident, page = await _page(token)
    except HTTPException as exc:
        return _render(request, {"state": "missing", "title": "Nothing to decide here",
                                 "message": f"Sorry, {exc.detail}."}, exc.status_code)
    if page["state"] == "open":
        try:
            if kind == "gate":
                await approve_node(ident, DecisionIn(
                    decision="approved" if decision == "yes" else "rejected", note=note.strip()))
            elif kind == "budget":
                await decide_budget(ident, BudgetDecisionIn(
                    decision="allow" if decision == "yes" else "stop"))
            else:
                await decide_approval(ident, ToolDecisionIn(
                    decision="allow" if decision == "yes" else "deny", note=note.strip()))
        except HTTPException as exc:
            if exc.status_code != 409:      # 409 = decided elsewhere a moment ago
                raise
    # Redirect, so a refresh of the page asks nothing again; it shows what was decided.
    return RedirectResponse(f"/a/{token}", status_code=303, headers=HEADERS)
