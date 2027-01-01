"""What Home and the Dashboard ask the server: what starts next, how far a run got, and
the tiles somebody arranged."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from app import db as db_mod
from app.api.routes import home
from app.config import settings
from app.models import FlowChain, FlowRun, NodeRun, Project, Trigger, utcnow
from app_harness import app_env_fixture, make_agent, make_flow, run_app  # noqa: F401
from test_decide_links import client


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "auth_token", "")
    home._next.clear()


STEP = {"nodes": [{"key": "s", "kind": "script", "command": "true"}], "edges": []}


def test_upcoming_has_set_times_first_and_a_plan_as_one_line(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        await make_agent(app_env, "A")                       # brings the project
        flows = {name: await make_flow(name, STEP) for name in ("one", "two", "three", "late")}
        async with db_mod.session_scope() as s:
            other = Project(name="Other", root_path=str(app_env / "project"))
            s.add(other)
            await s.flush()
            other_id = other.id
        async with client() as http:
            async def trigger(flow, **body):
                answer = await http.post(f"/api/flows/{flows[flow]}/triggers", json=body)
                assert answer.status_code == 200, answer.text
                return answer.json()["id"]
            await trigger("late", kind="cron", schedule="0 0 1 1 *")
            await trigger("three", kind="webhook")
            off = await trigger("three", kind="cron", schedule="* * * * *")
            await http.patch(f"/api/triggers/{off}", json={"enabled": False})
            await trigger("three", kind="flow_run", source_flow_id=flows["late"], source_outcome="failed")
            plan = await http.post("/api/flow-chains", json={
                "name": "Release", "project_id": (await http.get("/api/projects")).json()[0]["id"],
                "steps": [{"flow_id": flows["one"], "kind": "cron", "schedule": "*/5 * * * *"},
                          {"flow_id": flows["two"], "kind": "flow_run", "source_outcome": "succeeded"}]})
            assert plan.status_code == 200, plan.text
            rows = (await http.get("/api/upcoming")).json()
            assert [(r["kind"], r["flow_name"]) for r in rows] == [
                ("cron", "one"), ("cron", "late"), ("flow_run", "three"), ("webhook", "three")]
            assert rows[0]["plan"]["name"] == "Release" and rows[0]["plan"]["flows"] == 2
            assert rows[2]["source_flow_name"] == "late" and rows[2]["source_outcome"] == "failed"
            assert rows[1]["plan"] is None
            assert datetime.fromisoformat(rows[0]["next"]) <= datetime.now(UTC) + timedelta(minutes=5)
            assert len((await http.get("/api/upcoming?limit=2")).json()) == 2
            assert (await http.get(f"/api/upcoming?project_id={other_id}")).json() == []
            # A switched-off plan starts nothing, so it promises nothing.
            await http.patch(f"/api/flow-chains/{plan.json()['id']}", json={"enabled": False})
            assert "one" not in [r["flow_name"] for r in (await http.get("/api/upcoming")).json()]

    run_app(monkeypatch, scenario)


def test_a_plan_started_by_hand_is_not_upcoming(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        await make_agent(app_env, "A")
        flow = await make_flow("one", STEP)
        async with db_mod.session_scope() as s:
            head = Trigger(flow_id=flow, kind="flow_run", source_flow_id=None)
            broken = Trigger(flow_id=flow, kind="cron", schedule="not a cron")
            s.add_all([head, broken])
            await s.flush()
            s.add(FlowChain(name="By hand", steps=[{"flow_id": flow, "trigger_id": head.id}]))
        async with client() as http:
            assert (await http.get("/api/upcoming")).json() == []

    run_app(monkeypatch, scenario)


def test_the_next_time_is_found_once_and_again_when_it_has_passed(monkeypatch):
    asked = []
    real = home.svc.next_matches
    monkeypatch.setattr(home.svc, "next_matches", lambda *a, **k: asked.append(1) or real(*a, **k))
    now = datetime(2026, 5, 4, 10, 2, tzinfo=UTC)
    first = home._next_time("*/10 * * * *", "UTC", now)
    assert first == datetime(2026, 5, 4, 10, 10, tzinfo=UTC)
    assert home._next_time("*/10 * * * *", "UTC", now + timedelta(minutes=5)) == first
    assert len(asked) == 1
    assert home._next_time("*/10 * * * *", "UTC", first) == first + timedelta(minutes=10)


def test_a_run_says_how_far_it_got(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        await make_agent(app_env, "A")
        flow = await make_flow("F", {"nodes": [
            {"key": "last", "kind": "script", "label": "Report", "command": "true"},
            {"key": "b", "kind": "script", "command": "true"},
            {"key": "a", "kind": "script", "label": "Collect", "command": "true"}], "edges": []})
        began = utcnow()
        async with db_mod.session_scope() as s:
            run = FlowRun(flow_id=flow, status="running", started_at=began)
            ended = FlowRun(flow_id=flow, status="succeeded", started_at=began, finished_at=began)
            s.add_all([run, ended])
            await s.flush()
            s.add_all([
                NodeRun(flow_run_id=run.id, node_key="last", status="pending"),
                NodeRun(flow_run_id=run.id, node_key="b", status="running", started_at=began + timedelta(seconds=5)),
                NodeRun(flow_run_id=run.id, node_key="a", status="succeeded", started_at=began, finished_at=began)])
            run_id, ended_id = run.id, ended.id
        async with client() as http:
            rows = {r["id"]: r for r in (await http.get("/api/flow-runs?progress=true")).json()}
            assert [(s["label"], s["status"]) for s in rows[run_id]["steps"]] == [
                ("Collect", "succeeded"), ("b", "running"), ("Report", "pending")]
            assert rows[ended_id]["steps"] == []
            assert "steps" not in (await http.get("/api/flow-runs")).json()[0]
        async with db_mod.session_scope() as s:              # nothing is left for the supervisor
            await s.execute(sa.update(FlowRun).values(status="cancelled"))

    run_app(monkeypatch, scenario)


def test_the_dashboard_keeps_what_was_arranged(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        async with client() as http:
            assert (await http.get("/api/dashboard")).json() == {"tiles": None, "start_page": False}
            tiles = [{"id": "n1", "type": "note", "size": 2, "options": {"text": "Hi", "title": ""}},
                     {"id": "start", "type": "start", "size": 1, "options": {"flows": ["a", "b"]}}]
            assert (await http.patch("/api/dashboard", json={"tiles": tiles})).json()["tiles"] == tiles
            # Each field on its own: the switch does not touch the tiles, nor they the switch.
            assert (await http.patch("/api/dashboard", json={"start_page": True})).json() == {
                "tiles": tiles, "start_page": True}
            assert (await http.patch("/api/dashboard", json={"tiles": []})).json() == {
                "tiles": [], "start_page": True}              # empty on purpose, not the default
            assert (await http.patch("/api/dashboard", json={"tiles": None})).json()["tiles"] is None
            for bad in ({"id": "x", "type": "note", "size": 4}, {"id": "x", "type": "<b>", "size": 1},
                        {"id": "x", "type": "note", "options": {"text": "a" * 7000}}):
                assert (await http.patch("/api/dashboard", json={"tiles": [bad]})).status_code == 422

    run_app(monkeypatch, scenario)
