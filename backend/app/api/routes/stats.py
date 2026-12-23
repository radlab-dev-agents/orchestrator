"""Analytics overview: cost, tokens and KPIs aggregated from turns and flow runs.

Read-only: every endpoint only SELECTs. The numbers already live in ``turns``,
``sessions``, ``agents`` and ``flow_runs`` — this module just rolls them up so
the UI can show spend, throughput and reliability without anyone exporting CSVs.

Portability: no dialect-specific SQL. Date bucketing uses ``date()`` (valid in
both SQLite and PostgreSQL) and durations are computed in Python from the two
timestamps, so the same code runs on either database.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query

from ...db import session_scope
from ...models import Agent, ChatSession, FlowRun, Project, Turn

router = APIRouter()

# A turn reaches a terminal state when it is one of these. "succeeded" is the
# only good outcome; everything else counts against the success rate.
_TERMINAL = ("succeeded", "failed", "cancelled", "timeout")


def _parse_dt(value: str | None, *, end_of_day: bool) -> datetime | None:
    """Parse an ISO ``from``/``to`` argument into an aware datetime.

    A bare date becomes the start (or end) of that day so the comparison is
    inclusive; a missing value is ``None`` and means "no bound on this side".
    """
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(400, f"invalid date: {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    if end_of_day:
        dt = dt.replace(hour=23, minute=59, second=59, microsecond=999_999)
    return dt


def _turn_wheres(from_dt: datetime | None, to_dt: datetime | None,
                 project_id: str | None) -> list[sa.BinaryExpression]:
    """Where-clauses for any turn aggregation.

    Every turn query joins ``ChatSession`` (and sometimes ``Agent``); these
    conditions assume that join is already present, so they stay unambiguous.
    """
    conds: list[sa.BinaryExpression] = []
    if from_dt is not None:
        conds.append(Turn.started_at >= from_dt)
    if to_dt is not None:
        conds.append(Turn.started_at <= to_dt)
    if project_id:
        conds.append(ChatSession.project_id == project_id)
    return conds


def _sum(expr) -> sa.Function:
    return sa.func.coalesce(sa.func.sum(expr), 0)


def _count_status(status: str) -> sa.Function:
    return _sum(sa.case((Turn.status == status, 1), else_=0))


def _count_terminal_bad() -> sa.Function:
    return _sum(sa.case((Turn.status.in_(_TERMINAL[1:]), 1), else_=0))


async def _duration_seconds(db, from_dt, to_dt, project_id) -> float:
    """Average turn wall-time in seconds, computed in Python (portable)."""
    stmt = sa.select(Turn.started_at, Turn.finished_at).select_from(Turn) \
        .join(ChatSession, ChatSession.id == Turn.session_id) \
        .where(Turn.finished_at.isnot(None), *_turn_wheres(from_dt, to_dt, project_id))
    rows = (await db.execute(stmt)).all()
    total = 0.0
    n = 0
    for start, finish in rows:
        if start is None or finish is None:
            continue
        delta = (finish - start).total_seconds()
        if delta >= 0:
            total += delta
            n += 1
    return round(total / n, 1) if n else 0.0


async def _totals(db, from_dt, to_dt, project_id) -> dict:
    stmt = sa.select(
        sa.func.count(Turn.id),
        _sum(Turn.cost_usd),
        _sum(Turn.tokens_in),
        _sum(Turn.tokens_out),
        _count_status("succeeded"),
        _count_terminal_bad(),
    ).select_from(Turn).join(ChatSession, ChatSession.id == Turn.session_id) \
        .where(*_turn_wheres(from_dt, to_dt, project_id))
    count, cost, tin, tout, succ, bad = (await db.execute(stmt)).first()
    count = int(count or 0)
    succ = int(succ or 0)
    done = succ + int(bad or 0)
    return {
        "turns": count,
        "cost_usd": round(float(cost or 0), 4),
        "tokens_in": int(tin or 0),
        "tokens_out": int(tout or 0),
        "succeeded": succ,
        "failed": int(bad or 0),
        "success_rate": round(succ / done, 4) if done else 0.0,
        "avg_duration_s": await _duration_seconds(db, from_dt, to_dt, project_id),
    }


async def _by_agent(db, from_dt, to_dt, project_id) -> list[dict]:
    stmt = sa.select(
        Agent.id, Agent.name, Agent.emoji, Agent.color, Agent.engine, Agent.model,
        sa.func.count(Turn.id),
        _sum(Turn.cost_usd),
        _sum(Turn.tokens_in),
        _sum(Turn.tokens_out),
        _count_status("succeeded"),
        _count_terminal_bad(),
    ).select_from(Turn) \
        .join(ChatSession, ChatSession.id == Turn.session_id) \
        .join(Agent, Agent.id == ChatSession.agent_id) \
        .where(*_turn_wheres(from_dt, to_dt, project_id)) \
        .group_by(Agent.id).order_by(sa.func.count(Turn.id).desc())
    out = []
    for row in (await db.execute(stmt)).all():
        (aid, name, emoji, color, engine, model, cnt, cost, tin, tout, succ, bad) = row
        cnt = int(cnt or 0)
        succ = int(succ or 0)
        done = succ + int(bad or 0)
        out.append({
            "id": aid, "name": name, "emoji": emoji, "color": color,
            "engine": engine, "model": model or "",
            "turns": cnt,
            "cost_usd": round(float(cost or 0), 4),
            "tokens_in": int(tin or 0),
            "tokens_out": int(tout or 0),
            "success_rate": round(succ / done, 4) if done else 0.0,
        })
    return out


async def _by_project(db, from_dt, to_dt, project_id) -> list[dict]:
    stmt = sa.select(
        ChatSession.project_id,
        sa.func.max(Project.name),
        sa.func.count(Turn.id),
        _sum(Turn.cost_usd),
        _count_status("succeeded"),
        _count_terminal_bad(),
    ).select_from(Turn) \
        .join(ChatSession, ChatSession.id == Turn.session_id) \
        .outerjoin(Project, Project.id == ChatSession.project_id) \
        .where(*_turn_wheres(from_dt, to_dt, project_id)) \
        .group_by(ChatSession.project_id).order_by(sa.func.count(Turn.id).desc())
    out = []
    for row in (await db.execute(stmt)).all():
        (pid, pname, cnt, cost, succ, bad) = row
        cnt = int(cnt or 0)
        succ = int(succ or 0)
        done = succ + int(bad or 0)
        out.append({
            "id": pid or "",
            "name": pname or "Global",
            "turns": cnt,
            "cost_usd": round(float(cost or 0), 4),
            "success_rate": round(succ / done, 4) if done else 0.0,
        })
    return out


async def _by_engine(db, from_dt, to_dt, project_id) -> list[dict]:
    stmt = sa.select(
        Agent.engine, Agent.model,
        sa.func.count(Turn.id),
        _sum(Turn.cost_usd),
        _sum(Turn.tokens_in),
        _sum(Turn.tokens_out),
    ).select_from(Turn) \
        .join(ChatSession, ChatSession.id == Turn.session_id) \
        .join(Agent, Agent.id == ChatSession.agent_id) \
        .where(*_turn_wheres(from_dt, to_dt, project_id)) \
        .group_by(Agent.engine, Agent.model).order_by(sa.func.count(Turn.id).desc())
    out = []
    for row in (await db.execute(stmt)).all():
        (engine, model, cnt, cost, tin, tout) = row
        out.append({
            "engine": engine, "model": model or "",
            "turns": int(cnt or 0),
            "cost_usd": round(float(cost or 0), 4),
            "tokens_in": int(tin or 0),
            "tokens_out": int(tout or 0),
        })
    return out


async def _daily(db, from_dt, to_dt, project_id) -> list[dict]:
    day = sa.func.date(Turn.started_at).label("day")
    stmt = sa.select(
        day,
        sa.func.count(Turn.id),
        _sum(Turn.cost_usd),
        _sum(Turn.tokens_in),
        _sum(Turn.tokens_out),
        _count_status("succeeded"),
        _count_terminal_bad(),
    ).select_from(Turn).join(ChatSession, ChatSession.id == Turn.session_id) \
        .where(Turn.started_at.isnot(None), *_turn_wheres(from_dt, to_dt, project_id)) \
        .group_by(day).order_by(day)
    out = []
    for row in (await db.execute(stmt)).all():
        (d, cnt, cost, tin, tout, succ, bad) = row
        cnt = int(cnt or 0)
        succ = int(succ or 0)
        done = succ + int(bad or 0)
        out.append({
            "date": str(d)[:10],
            "turns": cnt,
            "cost_usd": round(float(cost or 0), 4),
            "tokens_in": int(tin or 0),
            "tokens_out": int(tout or 0),
            "success_rate": round(succ / done, 4) if done else 0.0,
        })
    return out


async def _flow_runs(db, from_dt, to_dt, project_id) -> dict:
    conds = []
    if from_dt is not None:
        conds.append(FlowRun.started_at >= from_dt)
    if to_dt is not None:
        conds.append(FlowRun.started_at <= to_dt)
    if project_id:
        conds.append(FlowRun.project_id == project_id)
    stmt = sa.select(
        sa.func.count(FlowRun.id),
        _sum(sa.case((FlowRun.status == "succeeded", 1), else_=0)),
        _sum(sa.case((FlowRun.status.in_(("failed", "cancelled")), 1), else_=0)),
    ).select_from(FlowRun).where(*conds)
    total, succ, bad = (await db.execute(stmt)).first()
    total = int(total or 0)
    succ = int(succ or 0)
    done = succ + int(bad or 0)
    return {
        "total": total,
        "succeeded": succ,
        "failed": int(bad or 0),
        "success_rate": round(succ / done, 4) if done else 0.0,
    }


@router.get("/stats/overview")
async def stats_overview(
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    project_id: str | None = None,
):
    """Roll-up of cost, tokens and reliability for a date window and (optionally) a project.

    Defaults to the last 30 days when ``from`` is omitted. The project filter
    follows each turn to its session, so chat turns and flow-node turns are
    counted under the same project they ran in.
    """
    to_dt = _parse_dt(to, end_of_day=True) or datetime.now(UTC).replace(
        hour=23, minute=59, second=59, microsecond=999_999)
    if from_ is None:
        from_dt = to_dt.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=30)
    else:
        from_dt = _parse_dt(from_, end_of_day=False)

    async with session_scope() as db:
        totals = await _totals(db, from_dt, to_dt, project_id)
        by_agent = await _by_agent(db, from_dt, to_dt, project_id)
        by_project = await _by_project(db, from_dt, to_dt, project_id)
        by_engine = await _by_engine(db, from_dt, to_dt, project_id)
        daily = await _daily(db, from_dt, to_dt, project_id)
        flow_runs = await _flow_runs(db, from_dt, to_dt, project_id)

    return {
        "range": {"from": from_dt.isoformat(), "to": to_dt.isoformat(),
                  "project_id": project_id or ""},
        "totals": totals,
        "by_agent": by_agent,
        "by_project": by_project,
        "by_engine": by_engine,
        "daily": daily,
        "flow_runs": flow_runs,
    }
