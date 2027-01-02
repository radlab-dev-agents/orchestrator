"""What a trigger did and what it missed, and times that keep their zone."""
from __future__ import annotations

import asyncio
import subprocess
from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from app import db as db_mod
from app.api.routes.planned import _next_times
from app.api.routes.schemas import TriggerIn, TriggerUpdateIn
from app.api.routes.triggers import create_trigger, update_trigger
from app.config import settings
from app.flows import engine as engine_mod
from app.models import Flow, FlowRun, Trigger
from app.services import triggers
from app.services.triggers import cron_tick, missed_times, parse_cron
from app_harness import app_env_fixture, make_agent, make_flow, run_app  # noqa: F401
from fastapi import HTTPException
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


# --- a zone of its own for every cron ------------------------------------------------ #
def test_a_cron_fires_on_the_clock_of_its_own_zone(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        warsaw = await cron("0 12 * * *", timezone="Europe/Warsaw")
        utc = await cron("0 12 * * *", timezone="UTC")
        # 12:00 UTC = 13:00 in Warsaw (winter); 11:00 UTC = 12:00 there.
        assert await cron_tick(NOON) == [utc]
        assert await cron_tick(NOON - timedelta(hours=1)) == [warsaw]

    run_app(monkeypatch, scenario)


def test_missed_times_take_a_clock_per_trigger():
    clocks = {"a": lambda moment: moment.astimezone(ZoneInfo("Europe/Warsaw")),
              "b": lambda moment: moment.astimezone(UTC)}
    since = NOON - timedelta(days=2)
    found = missed_times({"a": (parse_cron("0 9 * * *"), since),
                          "b": (parse_cron("0 9 * * *"), since)}, NOON, clocks)
    assert (found["a"][0], found["b"][0]) == (2, 2)
    assert found["a"][2] == datetime(2026, 12, 25, 8, 0, tzinfo=UTC)   # 9:00 in Warsaw
    assert found["b"][2] == datetime(2026, 12, 25, 9, 0, tzinfo=UTC)


def test_next_times_are_told_in_the_trigger_zone():
    times = [datetime.fromisoformat(t) for t in _next_times("0 9 * * *", "Europe/Warsaw")]
    assert len(times) == 5
    assert all(t.hour == 9 and t.utcoffset() in (timedelta(hours=1), timedelta(hours=2))
               for t in times)


def test_a_zone_is_validated_and_kept_by_the_api(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        flow = await make_flow("Z", {"nodes": [], "edges": []})
        with pytest.raises(HTTPException) as bad:
            await create_trigger(flow, TriggerIn(kind="cron", schedule="0 9 * * *",
                                                 timezone="Mars/Olympus"))
        assert bad.value.status_code == 400
        made = await create_trigger(flow, TriggerIn(kind="cron", schedule="0 9 * * *",
                                                    timezone="Europe/Warsaw"))
        assert made["timezone"] == "Europe/Warsaw"
        async with client() as http:
            items = {i["id"]: i for i in (await http.get("/api/planned-runs")).json()["items"]}
            assert all(datetime.fromisoformat(t).hour == 9
                       for t in items[made["id"]]["next_times"])
        utc = await update_trigger(made["id"], TriggerUpdateIn(timezone="UTC"))
        assert utc["timezone"] == "UTC"
        local = await update_trigger(made["id"], TriggerUpdateIn(timezone=""))
        assert local["timezone"] == ""
        with pytest.raises(HTTPException) as bad2:
            await update_trigger(made["id"], TriggerUpdateIn(timezone="Nope/Nope"))
        assert bad2.value.status_code == 400

    run_app(monkeypatch, scenario)


def test_finishing_without_the_failed_step_does_not_start_the_next_flow_twice(app_env, monkeypatch):
    """The whole way: the last step fails, somebody finishes the run without it, and the flow
    that waits for it runs once, on its own branch."""
    project = app_env / "project"

    def git(*args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.org", *args],
                              cwd=project, check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q", "-b", "main")
    (project / "a.txt").write_text("main\n")
    git("add", ".")
    git("commit", "-qm", "first")
    git("branch", "docs")
    (project / "a.txt").write_text("later\n")
    git("commit", "-qam", "second")
    docs = git("rev-parse", "docs")

    async def scenario(_queue, supervisor):
        await make_agent(app_env, "A")
        first = await make_flow("First", {
            "nodes": [{"key": "work", "kind": "script", "command": "true"},
                      {"key": "push", "kind": "script", "command": "exit 1"}],
            "edges": [{"from": "work", "to": "push"}]})
        second = await make_flow("Second", {"nodes": [
            {"key": "read", "kind": "script", "command": "cat a.txt"}], "edges": []}, target_branch="docs")
        async with db_mod.session_scope() as s:
            trigger = Trigger(flow_id=second, kind="flow_run", source_flow_id=first,
                              source_outcome="any", isolate=True)
            run = FlowRun(flow_id=first, status="pending", inputs={})
            s.add_all([trigger, run])
            await s.flush()
            trigger_id, run_id = trigger.id, run.id

        async def until(check):
            async with asyncio.timeout(30):
                while not (value := await check()):
                    await asyncio.sleep(0.05)
            return value

        async def skipped():
            rows = await history(trigger_id)
            return rows if len(rows) == 2 else None

        async def both_done():
            async with db_mod.session_scope() as s:
                rows = (await s.execute(sa.select(FlowRun).where(FlowRun.flow_id == second))).scalars().all()
            return rows if rows and all(r.status in ("succeeded", "failed") for r in rows) else None
        supervisor.launch(run_id)
        await until(both_done)
        await engine_mod.leave_out(run_id, "push")
        rows = await until(skipped)
        assert sorted(r["status"] for r in rows) == ["skipped", "started"]
        [only] = await until(both_done)
        assert only.context["fork_commit"] == docs
        async with db_mod.session_scope() as s:
            assert (await s.get(FlowRun, run_id)).status == "succeeded"

    run_app(monkeypatch, scenario)
