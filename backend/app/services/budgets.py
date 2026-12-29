"""Limits on money: for a month, for one flow run, and prices for engines that name none.

Every finished attempt of an agent leaves one row in `spend` (models.Spend). The sums come
from there and not from the turns, because a turn forgets its cost when it is tried again
and disappears with its chat — a limit must not.

A limit is checked where work starts: an agent turn whose run or month is used up stays in
the queue, nothing fails, and a human is asked whether to go on (`blocked`). What already
runs is let finish, so a run can end up above its limit by the steps that were under way.
The limit of a single agent (`Agent.max_budget_usd`) is the one that stops a turn midway.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import sqlalchemy as sa

from ..models import AppSetting, ChatSession, Flow, FlowRun, NodeRun, Spend, Turn, utcnow

KEY = "budgets"


@dataclass(frozen=True)
class Budgets:
    month_usd: float = 0.0                # everything together, per calendar month; 0 = no limit
    run_usd: float = 0.0                  # one flow run, unless the flow has its own; 0 = no limit
    # engine -> (in, out): dollars per million tokens, for engines that report no cost
    prices: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)   # "2026-12" -> what was added to that month


def _amount(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if 0 < number < 1e9 else 0.0


async def get_budgets(db) -> Budgets:
    row = await db.get(AppSetting, KEY)
    stored = (row.value or {}) if row else {}
    prices = {str(name): (_amount((pair or {}).get("in")), _amount((pair or {}).get("out")))
              for name, pair in (stored.get("prices") or {}).items()}
    return Budgets(_amount(stored.get("month_usd")), _amount(stored.get("run_usd")),
                   {name: pair for name, pair in prices.items() if any(pair)},
                   {str(k): _amount(v) for k, v in (stored.get("extra") or {}).items()})


async def set_budgets(db, **values) -> Budgets:
    row = await db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY, value={})
        db.add(row)
    row.value = {**(row.value or {}), **values}
    await db.flush()
    return await get_budgets(db)


# --------------------------------------------------------------------------- #
#  What was spent
# --------------------------------------------------------------------------- #
def cost_of(engine: str, prices: dict, cost_usd: float, tokens_in: int,
            tokens_out: int) -> tuple[float, bool]:
    """(dollars, estimated): what the engine said, or its tokens at the prices given."""
    if cost_usd:
        return float(cost_usd), False
    per_in, per_out = prices.get(engine) or (0.0, 0.0)
    guess = ((tokens_in or 0) * per_in + (tokens_out or 0) * per_out) / 1_000_000
    return guess, guess > 0


async def record(db, turn: Turn, engine: str, agent_id: str | None, cost_usd: float,
                 estimated: bool) -> None:
    run_id = root = None
    if turn.node_run_id:
        node = await db.get(NodeRun, turn.node_run_id)
        run_id = node.flow_run_id if node else None
        root = await root_of(db, run_id)
    db.add(Spend(turn_id=turn.id, agent_id=agent_id, engine=engine, flow_run_id=run_id,
                 root_run_id=root, cost_usd=cost_usd, estimated=estimated,
                 tokens_in=turn.tokens_in or 0, tokens_out=turn.tokens_out or 0))


async def root_of(db, run_id: str | None) -> str | None:
    """The run a human or a trigger started, for a sub-flow at any depth."""
    seen: set[str] = set()
    while run_id and run_id not in seen:
        seen.add(run_id)
        run = await db.get(FlowRun, run_id)
        if run is None or not run.parent_run_id:
            break
        run_id = run.parent_run_id
    return run_id


async def backfill(db) -> int:
    """First start with this table: the turns of before count too."""
    if (await db.execute(sa.select(Spend.id).limit(1))).scalar() is not None:
        return 0
    rows = (await db.execute(
        sa.select(Turn, ChatSession.agent_id, NodeRun.flow_run_id)
        .join(ChatSession, ChatSession.id == Turn.session_id)
        .outerjoin(NodeRun, NodeRun.id == Turn.node_run_id)
        .where(sa.or_(Turn.cost_usd > 0, Turn.tokens_in > 0, Turn.tokens_out > 0)))).all()
    for turn, agent_id, run_id in rows:
        db.add(Spend(at=turn.finished_at or turn.created_at, turn_id=turn.id, agent_id=agent_id,
                     engine="", flow_run_id=run_id, root_run_id=await root_of(db, run_id),
                     cost_usd=turn.cost_usd or 0.0, estimated=False,
                     tokens_in=turn.tokens_in or 0, tokens_out=turn.tokens_out or 0))
    return len(rows)


def _month(now: datetime | None = None) -> tuple[str, datetime]:
    """(its name, its first moment in UTC) — the calendar of this computer decides."""
    local = (now or utcnow()).astimezone()
    start = datetime(local.year, local.month, 1).astimezone()
    return f"{local:%Y-%m}", start.astimezone(UTC)


async def _sum(db, *where) -> float:
    return float((await db.execute(
        sa.select(sa.func.coalesce(sa.func.sum(Spend.cost_usd), 0.0)).where(*where))).scalar())


async def month_state(db, budgets: Budgets | None = None) -> dict:
    budgets = budgets or await get_budgets(db)
    name, start = _month()
    limit = budgets.month_usd + budgets.extra.get(name, 0.0) if budgets.month_usd else 0.0
    return {"scope": "month", "id": name, "limit": limit, "step": budgets.month_usd,
            "spent": await _sum(db, Spend.at >= start)}


async def run_state(db, root_run_id: str, budgets: Budgets | None = None) -> dict:
    budgets = budgets or await get_budgets(db)
    run = await db.get(FlowRun, root_run_id)
    flow = await db.get(Flow, run.flow_id) if run else None
    own = flow.max_cost_usd if flow else None         # None = the app's, 0 = none at all
    step = budgets.run_usd if own is None else _amount(own)
    limit = step + (run.extra_budget_usd or 0.0) if run and step else 0.0
    return {"scope": "run", "id": root_run_id, "limit": limit, "step": step,
            "flow_id": flow.id if flow else None, "flow_name": flow.name if flow else "Flow",
            "spent": await _sum(db, Spend.root_run_id == root_run_id)}


def used_up(state: dict) -> bool:
    # A cent's fraction must not decide: sums of floats are never exactly the limit.
    return bool(state["limit"]) and state["spent"] >= state["limit"] - 1e-9


def reason(state: dict) -> str:
    what = "this month's" if state["scope"] == "month" else "the run's"
    return (f"{what} cost limit is used up (${state['spent']:.2f} of ${state['limit']:.2f}) — "
            "it waits for your decision")


async def blocker(db, root_run_id: str | None) -> dict | None:
    """The limit that holds back a turn of this run (or of a chat), if one does."""
    budgets = await get_budgets(db)
    if budgets.month_usd:
        state = await month_state(db, budgets)
        if used_up(state):
            return state
    if root_run_id:
        state = await run_state(db, root_run_id, budgets)
        if used_up(state):
            return state
    return None


# --------------------------------------------------------------------------- #
#  Asking a human
# --------------------------------------------------------------------------- #
def question_id(state: dict) -> str:
    """One question = one limit of one run or month: raised, the same id asks no more."""
    return f"{state['scope']}_{state['id']}_{round(state['limit'] * 100)}"


async def question(db, ident: str) -> dict | None:
    """The state behind a question id, None when it is no longer asked."""
    scope, _, rest = ident.partition("_")
    subject, _, _cents = rest.rpartition("_")
    if scope == "month" and subject == _month()[0]:
        state = await month_state(db)
    elif scope == "run" and await db.get(FlowRun, subject) is not None:
        state = await run_state(db, subject)
        run = await db.get(FlowRun, subject)
        if run.status not in ("pending", "running", "waiting"):
            return None
    else:
        return None
    return state if used_up(state) and question_id(state) == ident else None


async def answer(db, ident: str) -> str:
    """How a question that is no longer asked was settled: yes, no, or expired."""
    scope, _, rest = ident.partition("_")
    subject, _, cents = rest.rpartition("_")
    run = await db.get(FlowRun, subject) if scope == "run" else None
    if run is not None and run.status == "cancelled":
        return "no"
    if run is None and (scope != "month" or subject != _month()[0]):
        return "expired"
    state = await run_state(db, subject) if run else await month_state(db)
    raised = not state["limit"] or round(state["limit"] * 100) > int(cents)
    return "yes" if raised else "expired"


async def blocked(db) -> list[dict]:
    """Every limit that holds something back right now."""
    queued = (await db.execute(
        sa.select(Turn.node_run_id, NodeRun.flow_run_id)
        .outerjoin(NodeRun, NodeRun.id == Turn.node_run_id)
        .where(Turn.status == "queued"))).all()
    if not queued:
        return []
    budgets = await get_budgets(db)
    found = []
    if budgets.month_usd:
        state = await month_state(db, budgets)
        if used_up(state):
            found.append(state)
    for root in {await root_of(db, run_id) for _, run_id in queued if run_id}:
        state = await run_state(db, root, budgets)
        if used_up(state):
            found.append(state)
    return found


async def allow_more(db, state: dict) -> float:
    """As much again as the limit was, counted from what is already spent."""
    limit = state["spent"] + state["step"]
    if state["scope"] == "run":
        run = await db.get(FlowRun, state["id"])
        run.extra_budget_usd = limit - state["step"]
    else:
        budgets = await get_budgets(db)
        await set_budgets(db, extra={state["id"]: limit - budgets.month_usd})
    return limit
