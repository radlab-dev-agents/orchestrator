"""What a run cost: every attempt of an agent it caused, sub-flows included."""
from __future__ import annotations

import sqlalchemy as sa

from ..models import FlowRun, Spend


async def run_tree(db, flow_run_id: str) -> list[str]:
    """The run and every run it started, however deep."""
    found, layer = [flow_run_id], [flow_run_id]
    while layer:
        layer = [i for i in (await db.execute(sa.select(FlowRun.id).where(
            FlowRun.parent_run_id.in_(layer)))).scalars() if i not in found]
        found += layer
    return found


async def run_cost(db, flow_run_id: str) -> dict:
    """{cost_usd, turns, unpriced, estimated} — `unpriced` attempts used tokens at a price
    nobody named, so the sum is a lower bound; `estimated` = some of it is tokens at a set price."""
    rows = (await db.execute(
        sa.select(Spend.cost_usd, Spend.tokens_in + Spend.tokens_out, Spend.estimated)
        .where(Spend.flow_run_id.in_(await run_tree(db, flow_run_id))))).all()
    return {"cost_usd": float(sum(cost or 0 for cost, _, _ in rows)), "turns": len(rows),
            "unpriced": sum(1 for cost, tokens, _ in rows if not cost and (tokens or 0) > 0),
            "estimated": any(guess for _, _, guess in rows)}
