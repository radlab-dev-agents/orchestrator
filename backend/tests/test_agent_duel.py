"""One step by several agents: own copies, the check drops the weak, a human chooses."""
from __future__ import annotations

import asyncio
import subprocess

import pytest
import sqlalchemy as sa
from app import db as db_mod
from app.config import settings
from app.flows.validate import validate_graph_structure
from app.models import Agent, ChatSession, FlowRun, NodeRun, Turn
from app.services import transfer, versions
from app_harness import app_env_fixture, make_agent, make_flow, run_app  # noqa: F401
from test_decide_links import client, ended, start

# Each demo answer names the copy it works in; the check writes who was here.
MARK = "pwd > who; "


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "auth_token", "")


@pytest.fixture(name="project")
def project_fixture(app_env):
    subprocess.run("git init -qb main && git -c user.name=t -c user.email=t@t commit -q "
                   "--allow-empty -m init", shell=True, cwd=app_env / "project", check=True)
    return app_env / "project"


def graph(agents: list[str], **fields) -> dict:
    return {"nodes": [{"key": "code", "kind": "agent", "agent_id": agents[0], "rivals": agents[1:],
                       "prompt": "Do it", **fields},
                      {"key": "after", "kind": "script", "command": "cat who"}],
            "edges": [{"from": "code", "to": "after", "condition": "on_success"}]}


async def node(run_id: str, key: str = "code") -> NodeRun:
    async with asyncio.timeout(20):
        while True:
            async with db_mod.session_scope() as s:
                row = (await s.execute(sa.select(NodeRun).where(
                    NodeRun.flow_run_id == run_id, NodeRun.node_key == key))).scalar_one_or_none()
            if row is not None:              # the run writes its rows a moment after its start
                return row
            await asyncio.sleep(0.02)


async def waiting(run_id: str) -> NodeRun:
    async with asyncio.timeout(40):
        while (row := await node(run_id)).status != "waiting":
            assert row.status not in ("failed", "succeeded"), row.error
            await asyncio.sleep(0.05)
    return row


async def three(app_env) -> list[str]:
    return [await make_agent(app_env, name) for name in ("Ann", "Bob", "Cid")]


def test_a_human_chooses_and_only_that_work_goes_on(app_env, project, monkeypatch):
    async def scenario(_queue, supervisor):
        agents = await three(app_env)
        flow = await make_flow("F", graph(agents, until=MARK + "case $(pwd) in *-3) exit 1;; esac",
                                          until_tries=1))
        run = await start(supervisor, flow)
        row = await waiting(run)
        entries = row.outputs["duel"]["entries"]
        assert [(e["name"], e["status"]) for e in entries] == [
            ("Ann", "ok"), ("Bob", "ok"), ("Cid", "failed")]
        assert all("who" in e["diff_stat"] for e in entries)
        async with client() as http:
            item = (await http.get("/api/approvals/pending")).json()[0]
            assert item["choose"] and item["run_id"] == run
            approve = await http.post(f"/api/node-runs/{row.id}/approve", json={"decision": "approved"})
            assert approve.status_code == 409
            shown = (await http.get(f"/api/node-runs/{row.id}/answers/1/diff")).json()
            assert entries[1]["path"] in shown["patch"]
            pick = f"/api/node-runs/{row.id}/pick"
            assert (await http.post(pick, json={"entry": 2})).status_code == 400    # it dropped out
            both = await asyncio.gather(*(http.post(pick, json={"entry": 1}) for _ in range(2)))
            assert sorted(r.status_code for r in both) == [200, 409]
            assert await ended(run) == "succeeded"
            # The answers that lost can still be read, their copies are gone.
            other = (await http.get(f"/api/node-runs/{row.id}/answers/0/diff")).json()
            assert entries[0]["path"] in other["patch"]
            done = await node(run)
            assert done.turn_id == entries[1]["turn_id"] and "demo engine" in done.outputs["text"]
            assert (await node(run, "after")).outputs["text"].strip() == entries[1]["path"]
            for _ in range(100):
                if not any((settings.worktrees_dir / e["path"]).exists() for e in entries):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("copies were left behind")
            # The run goes with all its chats, not only the winner's.
            assert (await http.delete(f"/api/flow-runs/{run}")).status_code == 200
        async with db_mod.session_scope() as s:
            assert not (await s.execute(sa.select(ChatSession))).scalars().all()

    run_app(monkeypatch, scenario)


def test_the_only_one_that_passes_is_taken_without_asking(app_env, project, monkeypatch):
    async def scenario(_queue, supervisor):
        agents = await three(app_env)
        flow = await make_flow("F", graph(agents[:2], until_tries=2,
                                          until=MARK + "case $(pwd) in *-1) exit 1;; esac"))
        run = await start(supervisor, flow)
        assert await ended(run) == "succeeded"
        done = await node(run)
        assert done.outputs["duel"]["winner"] == 1
        assert done.outputs["duel"]["entries"][0]["until"]["tries"] == 2       # it did try again
        assert (await node(run, "after")).outputs["text"].strip().endswith("-2")

    run_app(monkeypatch, scenario)


def test_nobody_passes(app_env, project, monkeypatch):
    async def scenario(_queue, supervisor):
        agents = await three(app_env)
        run = await start(supervisor, await make_flow(
            "F", graph(agents[:2], until="exit 1", until_tries=1)))
        assert await ended(run) == "failed"
        assert "Ann: " in (row := await node(run)).error and "Bob: " in row.error

    run_app(monkeypatch, scenario)


def test_stopping_the_run_stops_every_agent(app_env, project, monkeypatch):
    monkeypatch.setenv("DEMO_DELAY", "2")

    async def scenario(_queue, supervisor):
        run = await start(supervisor, await make_flow("F", graph((await three(app_env))[:2])))
        async with asyncio.timeout(20):
            while True:
                async with db_mod.session_scope() as s:
                    turns = (await s.execute(sa.select(Turn.status))).scalars().all()
                if turns == ["running", "running"]:
                    break
                await asyncio.sleep(0.05)
        async with client() as http:
            assert (await http.post(f"/api/flow-runs/{run}/cancel")).json()["cancelled_turns"] == 2
        async with asyncio.timeout(20):
            while True:
                async with db_mod.session_scope() as s:
                    turns = (await s.execute(sa.select(Turn.status))).scalars().all()
                if turns == ["cancelled", "cancelled"]:
                    break
                await asyncio.sleep(0.05)

    run_app(monkeypatch, scenario)


def test_without_a_repository_the_step_says_why(app_env, monkeypatch):
    async def scenario(_queue, supervisor):
        run = await start(supervisor, await make_flow("F", graph((await three(app_env))[:2])))
        assert await ended(run) == "failed"
        assert "not a git repository" in (await node(run)).error

    run_app(monkeypatch, scenario)


def test_a_restart_goes_on_with_the_answers_there_are(app_env, project, monkeypatch):
    async def scenario(_queue, supervisor):
        agents = await three(app_env)
        run = await start(supervisor, await make_flow("F", graph(agents[:2], until=MARK)))
        while not (await node(run)).outputs.get("duel"):
            await asyncio.sleep(0.02)
        await supervisor.stop()                      # the app goes down while they work
        supervisor._stopping = False
        supervisor._tasks.clear()
        supervisor._node_tasks.clear()
        await supervisor.start()
        row = await waiting(run)
        assert [e["status"] for e in row.outputs["duel"]["entries"]] == ["ok", "ok"]

    run_app(monkeypatch, scenario)


def test_every_agent_of_the_step_is_known_elsewhere(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        agents = await three(app_env)
        flow_id = await make_flow("F", graph(agents))
        async with db_mod.session_scope() as s:
            run = FlowRun(flow_id=flow_id, status="pending")
            s.add(run)
            await s.flush()
            await versions.stamp_run(s, run)
            assert set(run.agent_versions) == set(agents)
            assert await s.get(Agent, agents[2]) is not None
        async with client() as http:
            refused = await http.delete(f"/api/agents/{agents[2]}")
            assert refused.status_code in (200, 409)
        moved = transfer._remap_nodes(graph(agents)["nodes"], {"agents": {agents[1]: "new"}})
        assert moved[0]["rivals"] == ["new", agents[2]]

    run_app(monkeypatch, scenario)


@pytest.mark.parametrize(("fields", "bad"), [
    ({"rivals": ["b"]}, False), ({"rivals": []}, False), ({"rivals": "b"}, True),
    ({"rivals": ["b"] * 4}, True), ({"rivals": ["b"], "isolate": False}, True)])
def test_the_field_is_checked(fields, bad):
    problems = validate_graph_structure({"nodes": [
        {"key": "a", "kind": "agent", "agent_id": "1", "prompt": "p", **fields}], "edges": []})
    assert bool(problems) is bad, problems
