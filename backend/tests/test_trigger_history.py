"""What a trigger did and what it missed, and times that keep their zone."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from app import db as db_mod
from app.api.routes.planned import _next_times
from app.config import settings
from app.models import Flow, FlowRun, Trigger
from app.services import triggers
from app.services.triggers import cron_tick, missed_times, parse_cron
from app_harness import app_env_fixture, make_flow, run_app  # noqa: F401
from test_decide_links import client

NOON = datetime(2026, 12, 25, 12, 0, 20, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "auth_token", "")


async def cron(schedule: str, created: datetime = NOON, **fields) -> str:
    flow = await make_flow("F", {"nodes": [{"key": "s", "kind": "script", "command": "true"}],
                                 "edges": []})
    async with db_mod.session_scope() as s:
        row = Trigger(flow_id=flow, kind="cron", schedule=schedule, created_at=created, **fields)
        s.add(row)
        await s.flush()
        return row.id


async def history(trigger_id: str) -> list[dict]:
    async with client() as http:
        answer = await http.get(f"/api/triggers/{trigger_id}/firings")
        assert answer.status_code == 200, answer.text
        return answer.json()


def test_a_start_is_written_down_with_its_run(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        trigger = await cron("0 12 * * *")
        assert await cron_tick(NOON) == [trigger]
        async with client() as http:
            await http.post(f"/api/triggers/{trigger}/fire")
        by_hand, by_time = await history(trigger)
        assert (by_hand["source"], by_time["source"]) == ("manual", "cron")
        assert by_time["status"] == "started" and by_time["flow_run_id"]
        assert by_time["run_status"] in ("pending", "running", "succeeded")
        async with db_mod.session_scope() as s:       # a deleted run leaves its firing
            await s.execute(sa.delete(FlowRun).where(FlowRun.id == by_time["flow_run_id"]))
        assert (await history(trigger))[1]["flow_run_id"] is None

    run_app(monkeypatch, scenario)


def test_times_missed_while_the_app_was_off(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        hourly = await cron("30 * * * *")
        off = await cron("30 * * * *", enabled=False)
        young = await cron("30 * * * *", created=NOON + timedelta(hours=2))
        assert await cron_tick(NOON) == []
        assert await cron_tick(NOON + timedelta(hours=3)) == []       # 12:30, 13:30, 14:30
        [row] = await history(hourly)
        assert (row["status"], row["count"], row["flow_run_id"]) == ("missed", 3, None)
        assert row["since"] == "2026-12-25T12:30:00+00:00"
        assert row["at"] == "2026-12-25T14:30:00+00:00"
        assert await history(off) == []
        assert [r["count"] for r in await history(young)] == [1]
        async with client() as http:
            shown = {i["id"]: i["missed"] for i in (await http.get("/api/planned-runs")).json()["items"]}
            assert shown == {hourly: 3, off: 0, young: 1}
            await http.post(f"/api/triggers/{hourly}/fire")           # made up for
            shown = {i["id"]: i["missed"] for i in (await http.get("/api/planned-runs")).json()["items"]}
            assert shown[hourly] == 0
            assert (await http.get("/api/triggers/nope/firings")).status_code == 404

    run_app(monkeypatch, scenario)


def test_a_running_app_misses_nothing(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        trigger = await cron("* * * * *", created=NOON - timedelta(hours=1))
        fired = 0
        for n in range(12):                 # uneven ticks, one or two in every minute
            fired += len(await cron_tick(NOON + timedelta(seconds=31 * n + n % 3)))
            async with db_mod.session_scope() as s:      # last_fired_at is the real clock
                (await s.get(Trigger, trigger)).last_fired_at = NOON + timedelta(seconds=31 * n)
        assert fired >= 6
        assert {r["status"] for r in await history(trigger)} == {"started"}
        # the clock set back, then on: no invented misses
        await cron_tick(NOON - timedelta(minutes=30))
        assert {r["status"] for r in await history(trigger)} == {"started"}

    run_app(monkeypatch, scenario)


def test_one_broken_trigger_does_not_hold_back_the_others(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        first, second = await cron("0 12 * * *"), await cron("0 12 * * *")
        real = triggers.fire

        async def fire(trigger_id, **kwargs):
            if trigger_id == first:
                raise RuntimeError("disk full")
            return await real(trigger_id, **kwargs)
        monkeypatch.setattr(triggers, "fire", fire)
        assert await cron_tick(NOON) == [second]

    run_app(monkeypatch, scenario)


def test_only_the_latest_firings_are_kept(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        monkeypatch.setattr(triggers, "KEEP_FIRINGS", 3)
        trigger = await cron("0 12 * * *")
        async with db_mod.session_scope() as s:
            for n in range(5):
                await triggers._record(s, trigger, "missed", at=NOON + timedelta(days=n))
        assert [r["at"][8:10] for r in await history(trigger)] == ["29", "28", "27"]

    run_app(monkeypatch, scenario)


def test_missed_times_are_counted_by_the_local_clock_and_a_month_back():
    zone = timezone(timedelta(hours=2))
    found = missed_times({"a": (parse_cron("0 9 * * *"), NOON - timedelta(days=365))}, NOON,
                         lambda moment: moment.astimezone(zone))
    count, first, last = found["a"]
    assert count == 31 and last == datetime(2026, 12, 25, 7, 0, tzinfo=UTC)
    assert NOON - first <= timedelta(days=31)


def test_the_next_start_is_told_by_the_local_clock():
    times = [datetime.fromisoformat(t) for t in _next_times("0 9 * * *")]
    assert len(times) == 5
    assert all(t.astimezone().hour == 9 and t.tzinfo for t in times)


def test_times_come_back_from_the_database_with_their_zone(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        elsewhere = datetime(2026, 12, 25, 14, 0, tzinfo=timezone(timedelta(hours=2)))
        trigger = await cron("0 12 * * *", last_fired_at=elsewhere)
        async with db_mod.session_scope() as s:
            row = await s.get(Trigger, trigger)
            assert row.last_fired_at.isoformat() == "2026-12-25T12:00:00+00:00"
            assert (await s.scalar(sa.select(sa.func.max(Flow.created_at)))).tzinfo
            assert await s.scalar(sa.select(Trigger.id).where(
                Trigger.last_fired_at == elsewhere)) == trigger
        async with client() as http:
            for flow in (await http.get("/api/flows")).json():
                assert flow["created_at"].endswith("+00:00")

    run_app(monkeypatch, scenario)
