"""Limits on money: work waits at a limit, a human lets it go on, nothing is forgotten."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from itertools import pairwise

import pytest
import sqlalchemy as sa
from app import db as db_mod
from app import runner as runner_mod
from app.config import settings
from app.models import Agent, ChatSession, FlowRun, NodeRun, Spend, Turn, utcnow
from app.services import budgets, notifications, transfer
from app_harness import app_env_fixture, make_agent, make_flow, run_app, wait_for_runs  # noqa: F401
from test_decide_links import client, ended, path_of, start


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "auth_token", "")
    monkeypatch.setitem(settings.__dict__, "notify_webhook_url", "")
    notifications._saved.clear()
    monkeypatch.setenv("DEMO_COST", "1.0")          # what every demo answer costs
    yield
    notifications._saved.clear()


def steps(agent: str, count: int) -> dict:
    keys = [f"s{n}" for n in range(count)]
    return {"nodes": [{"key": k, "kind": "agent", "agent_id": agent, "prompt": "hi"} for k in keys],
            "edges": [{"from": a, "to": b} for a, b in pairwise(keys)]}


async def asked(http, **query) -> dict:
    async with asyncio.timeout(20):
        while True:
            items = (await http.get("/api/approvals/pending", params=query)).json()
            if found := [i for i in items if i["kind"] == "budget"]:
                return found[0]
            await asyncio.sleep(0.05)


async def heard(told: list, count: int) -> None:
    async with asyncio.timeout(20):
        while len(told) < count:
            await asyncio.sleep(0.05)


async def spent() -> float:
    async with db_mod.session_scope() as s:
        return (await s.execute(sa.select(sa.func.sum(Spend.cost_usd)))).scalar() or 0


def test_a_run_waits_at_its_limit_and_goes_on_when_allowed(app_env, monkeypatch):
    told = []
    monkeypatch.setattr(runner_mod, "notify_soon", lambda *a, **_: told.append(a))

    async def scenario(_queue, supervisor):
        agent = await make_agent(app_env, "A")
        flow = await make_flow("F", steps(agent, 5), max_cost_usd=2)
        run = await start(supervisor, flow)
        async with client() as http:
            item = await asked(http)
            await heard(told, 1)                      # an answer quicker than that needs no message
            assert (item["spent"], item["limit"], item["step"], item["run_id"]) == (2, 2, 2, run)
            page = (await http.get(f"/api/flow-runs/{run}")).json()
            assert page["cost"]["question"] == item["id"] and page["cost"]["limit"] == 2
            assert any("cost limit" in (n.get("waiting_for") or "") for n in page["node_runs"])
            answer = await http.post(f"/api/budget-questions/{item['id']}", json={"decision": "allow"})
            assert answer.status_code == 200
            # A second click on the same question must not add money again.
            again = await http.post(f"/api/budget-questions/{item['id']}", json={"decision": "allow"})
            assert again.status_code == 409
            second = await asked(http)
            assert (second["spent"], second["limit"]) == (4, 4) and second["id"] != item["id"]
            # The second one from the phone.
            await heard(told, 2)
            path = path_of(told[-1][3])
            shown = (await http.get(path)).text
            assert "Allow $2.00 more" in shown and "Stop the run" in shown and "Note" not in shown
            assert (await http.post(path, data={"decision": "yes"})).status_code == 303
            assert "class=\"yes\"" not in (after := (await http.get(path)).text)
            assert "Approved" in after
        assert await ended(run) == "succeeded"
        assert await spent() == 5

    run_app(monkeypatch, scenario)
    assert len(told) == 2                             # one message per limit, not per look


def test_stop_ends_the_run_and_sub_flows_count_to_the_run_that_started_them(app_env, monkeypatch):
    async def scenario(_queue, supervisor):
        agent = await make_agent(app_env, "A")
        inner = await make_flow("Inner", steps(agent, 3))
        outer = await make_flow("Outer", {"nodes": [
            {"key": "sub", "kind": "subflow", "flow_id": inner}], "edges": []}, max_cost_usd=2)
        run = await start(supervisor, outer)
        async with client() as http:
            item = await asked(http)
            assert item["run_id"] == run and item["flow_name"] == "Outer"
            await http.post(f"/api/budget-questions/{item['id']}", json={"decision": "stop"})
            assert await ended(run) == "cancelled"
            while (await http.get("/api/approvals/pending")).json():
                await asyncio.sleep(0.05)
        async with db_mod.session_scope() as s:
            kid = (await s.execute(sa.select(FlowRun).where(
                FlowRun.parent_run_id == run))).scalar_one()
        assert await ended(kid.id) == "cancelled"
        assert await spent() == 2

    run_app(monkeypatch, scenario)


def test_the_month_holds_chats_and_flows_and_a_flow_may_have_no_limit(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        agent = await make_agent(app_env, "A")
        flow = await make_flow("F", steps(agent, 2), max_cost_usd=0)
        async with client() as http:
            saved = (await http.patch("/api/system/budgets",
                                      json={"run_usd": 1, "month_usd": 2})).json()
            assert saved["month_usd"] == 2 and saved["month_spent"] == 0
            # 0 on the flow means "no limit", although the app has one of $1.
            assert (await wait_for_runs([await start(supervisor, flow)]))["final"] == ["succeeded"]
            # The money of deleted work and of another month: one stays, one does not count.
            async with db_mod.session_scope() as s:
                await s.execute(sa.delete(NodeRun))
                await s.execute(sa.delete(Turn))
                s.add(Spend(at=utcnow() - timedelta(days=40), turn_id="old", cost_usd=50))
                chat = ChatSession(agent_id=agent, title="C",
                                   project_id=(await s.get(Agent, agent)).project_id)
                s.add(chat)
                await s.flush()
                turn = Turn(session_id=chat.id, seq=1, prompt="hi", status="queued")
                s.add(turn)
                await s.flush()
                turn_id = turn.id
            await queue.enqueue_turn(turn_id)
            item = await asked(http, project_id="somewhere")   # the month concerns everybody
            assert item["scope"] == "month" and item["spent"] == 2
            refused = await http.post(f"/api/budget-questions/{item['id']}", json={"decision": "stop"})
            assert refused.status_code == 400
            await http.post(f"/api/budget-questions/{item['id']}", json={"decision": "allow"})
            async with asyncio.timeout(20):
                while True:
                    async with db_mod.session_scope() as s:
                        turn = await s.get(Turn, turn_id)
                    if turn.status not in ("queued", "running"):
                        break
                    await asyncio.sleep(0.05)
            assert turn.status == "succeeded", turn.error
            now = (await http.get("/api/system/budgets")).json()
            assert (now["month_usd"], now["month_limit"], now["month_spent"]) == (2, 4, 3)
            # Another number for the month is meant as it stands; the same one changes nothing.
            assert (await http.patch("/api/system/budgets", json={"month_usd": 2})).json()["month_limit"] == 4
            assert (await http.patch("/api/system/budgets", json={"month_usd": 10})).json()["month_limit"] == 10

    run_app(monkeypatch, scenario)


def test_an_engine_without_a_price_is_estimated_from_its_tokens():
    prices = {"codex": (2.0, 10.0)}
    assert budgets.cost_of("codex", prices, 0, 500_000, 100_000) == (2.0, True)
    assert budgets.cost_of("codex", prices, 0.7, 500_000, 100_000) == (0.7, False)
    assert budgets.cost_of("gemini", prices, 0, 500_000, 100_000) == (0.0, False)


def test_an_agent_is_stopped_midway_at_its_budget(app_env, monkeypatch):
    """An engine that says what it used while it works does not get to the end."""
    from app.engines.demo import DemoEngine
    parse = DemoEngine.parse_line

    def with_cost(self, line, state):
        state.cost_usd = (state.cost_usd or 0) + 0.4
        return parse(self, line, state)

    monkeypatch.setattr(DemoEngine, "parse_line", with_cost)
    monkeypatch.setenv("DEMO_COST", "0")

    async def scenario(_queue, supervisor):
        agent = await make_agent(app_env, "A", max_budget_usd=1)
        run = await start(supervisor, await make_flow("F", steps(agent, 1)))
        assert await ended(run) == "failed"
        async with db_mod.session_scope() as s:
            turn = (await s.execute(sa.select(Turn))).scalar_one()
        assert "cost limit of this agent" in turn.error and "$1.00 allowed" in turn.error
        assert await spent() == pytest.approx(turn.cost_usd) and turn.cost_usd > 1

    run_app(monkeypatch, scenario)


def test_costs_from_before_the_ledger_are_taken_over_once(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        agent = await make_agent(app_env, "A")
        async with db_mod.session_scope() as s:
            chat = ChatSession(agent_id=agent, title="C")
            s.add(chat)
            await s.flush()
            s.add(Turn(session_id=chat.id, seq=1, prompt="x", status="succeeded", cost_usd=3,
                       finished_at=utcnow()))
        async with db_mod.session_scope() as s:
            assert await budgets.backfill(s) == 1
        async with db_mod.session_scope() as s:
            assert await budgets.backfill(s) == 0
            assert (await budgets.month_state(s))["spent"] == 3
            assert (await s.get(Agent, agent)) is not None

    run_app(monkeypatch, scenario)


def test_the_limit_of_a_flow_is_saved_kept_and_carried_in_an_export(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        await make_agent(app_env, "A")
        body = {"name": "F", "nodes": [{"key": "s", "kind": "script", "command": "true"}], "edges": []}
        async with client() as http:
            flow = (await http.post("/api/flows", json={**body, "max_cost_usd": 1.5})).json()
            url = f"/api/flows/{flow['id']}"
            put = await http.request("PATCH", url, json={"name": "F2"})
            put = put if put.status_code != 405 else await http.put(url, json={**body, "name": "F2"})
            assert put.status_code == 200, put.text
            assert (await http.get(url)).json()["max_cost_usd"] == 1.5
            async with db_mod.session_scope() as s:
                assert (await transfer._export_flows(s))[0]["max_cost_usd"] == 1.5

    run_app(monkeypatch, scenario)
