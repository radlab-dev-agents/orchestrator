"""How many agents and flow runs may work at once — set on the Settings page.

Enforced where work starts: the job queue claims an agent turn only while the
total and the per-flow limit leave room (runner.py), and a new flow run stays
`pending` until the number of running ones allows it (flows/engine.py). What has
to wait stays queued; nothing fails because a limit is reached.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..config import settings
from ..models import AppSetting

KEY = "concurrency"
MAX_LIMIT = 100


@dataclass(frozen=True)
class Limits:
    max_agents: int            # agent turns at once — chats and flows together
    max_agents_per_flow: int   # within one flow run, sub-flows included; 0 = no own limit
    max_flows: int             # flow runs running at once; 0 = no limit


def _number(value, lowest: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, lowest), MAX_LIMIT)


async def get_limits(db) -> Limits:
    """The stored limits; `MAX_CONCURRENT_TURNS` stands in until a total is saved."""
    row = await db.get(AppSetting, KEY)
    stored = (row.value or {}) if row else {}
    return Limits(
        _number(stored.get("max_agents"), 1, max(1, settings.max_concurrent_turns)),
        _number(stored.get("max_agents_per_flow"), 0, 0),
        _number(stored.get("max_flows"), 0, 0))


async def set_limits(db, **values: int) -> Limits:
    row = await db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY, value={})
        db.add(row)
    row.value = {**(row.value or {}), **values}
    await db.flush()
    return await get_limits(db)
