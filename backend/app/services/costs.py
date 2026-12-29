"""What a run cost: every agent turn it caused, sub-flows and repeated attempts included."""
from __future__ import annotations

import sqlalchemy as sa

from ..models import FlowRun, NodeRun, Turn


async def run_tree(db, flow_run_id: str) -> list[str]:
    """The run and every run it started, however deep."""
    found, layer = [flow_run_id], [flow_run_id]
    while layer:
        layer = [i for i in (await db.execute(sa.select(FlowRun.id).where(
            FlowRun.parent_run_id.in_(layer)))).scalars() if i not in found]
        found += layer
    return found


async def run_cost(db, flow_run_id: str) -> dict:
    """{cost_usd, turns, unpriced} — `unpriced` turns used tokens but their engine
    reported no price, so the sum is a lower bound."""
    rows = (await db.execute(
        sa.select(Turn.cost_usd, Turn.tokens_in, Turn.tokens_out)
        .join(NodeRun, NodeRun.id == Turn.node_run_id)
        .where(NodeRun.flow_run_id.in_(await run_tree(db, flow_run_id))))).all()
    return {"cost_usd": float(sum(cost or 0 for cost, _, _ in rows)), "turns": len(rows),
            "unpriced": sum(1 for cost, used, made in rows
                            if not cost and ((used or 0) + (made or 0)) > 0)}
