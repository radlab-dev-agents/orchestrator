"""The app stops (or is killed) while agents and steps work, and goes on after the start."""
from __future__ import annotations

import asyncio
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app import runner as runner_mod
from app.api.routes import flows as flows_routes
from app.api.routes import sessions as sessions_routes
from app.api.routes.schemas import SessionIn, TurnIn
from app.flows import engine as engine_mod
from app.models import Approval, FlowRun, Job, NodeRun, Project, RunEvent, Turn, utcnow
from app.services import handover
from app_harness import app_env_fixture, make_agent, make_flow  # noqa: F401


class App:
    """One life of the application on the shared database."""

    def __init__(self, monkeypatch):
        self.patch = monkeypatch

    async def __aenter__(self):
        await db_mod.init_db()
        self.queue, self.flows = runner_mod.Runner(), engine_mod.FlowSupervisor()
        for module in (runner_mod, flows_routes, sessions_routes):
            self.patch.setattr(module, "runner", self.queue)
        for module in (engine_mod, flows_routes):
            self.patch.setattr(module, "supervisor", self.flows)
        await self.queue.start()
        await self.flows.start()
        return self

    async def __aexit__(self, *_):
        await self.flows.stop()
        await self.queue.stop()


async def _until(test, model=Turn):
    for _ in range(600):
        async with db_mod.session_scope() as s:
            rows = (await s.execute(sa.select(model))).scalars().all()
        if test(rows):
            return rows
        await asyncio.sleep(0.05)
    raise AssertionError([(type(r).__name__, r.status, getattr(r, "error", "")) for r in rows])


async def _events(turn_id):
    async with db_mod.session_scope() as s:
        return (await s.execute(sa.select(RunEvent).where(RunEvent.turn_id == turn_id)
                                .order_by(RunEvent.seq))).scalars().all()


def _play(scenario):
    async def main():
        try:
            return await asyncio.wait_for(scenario(), 80)
        finally:
            await db_mod.engine.dispose()
    return asyncio.run(main())


async def _has_events(turn_id):
    while not any(e.type == "tool.call" for e in await _events(turn_id)):
        await asyncio.sleep(0.05)


def _working(turns):
    return any(t.status == "running" and t.seq for t in turns)


@pytest.fixture()
def slow(app_env, monkeypatch):
    monkeypatch.setenv("DEMO_DELAY", "0.15")
    return app_env


def test_a_chat_goes_on_in_the_same_conversation(slow, monkeypatch):
    sent = []
    build = runner_mod.get_engine("demo").__class__.build_command
    monkeypatch.setattr(runner_mod.get_engine("demo").__class__, "build_command",
                        lambda self, req: (sent.append(req), build(self, req))[1])

    async def scenario():
        async with App(monkeypatch) as app:
            agent = await make_agent(slow, "Solo")
            chat = await sessions_routes.create_session(SessionIn(agent_id=agent))
            turn = await sessions_routes.create_turn(chat["id"], TurnIn(prompt="Do the work"))
            await _until(_working)
            await _has_events(turn["id"])
            pid = next(iter(app.queue._procs.values())).pid
            async with db_mod.session_scope() as s:
                s.add(Approval(turn_id=turn["id"], tool_name="Bash", tool_input={}))
        between = (await _until(bool))[0]
        seen = await _events(turn["id"])
        gone = not Path(f"/proc/{pid}").exists()
        async with App(monkeypatch):
            done = (await _until(lambda t: t[0].status not in ("queued", "running")))[0]
            asked = (await _until(bool, Approval))[0]
        return between, seen, gone, done, await _events(turn["id"]), asked

    between, seen, gone, done, events, asked = _play(scenario)
    assert (between.status, between.error) == ("queued", "")
    assert gone                                             # no second agent on the same files
    assert done.status == "succeeded"
    assert sent[-1].session_ref and sent[-1].session_ref == next(
        e.payload["session_id"] for e in seen if e.type == "session.init")
    assert sent[-1].user_prompt.startswith(runner_mod.RESUME_NOTE)
    assert sent[-1].user_prompt.endswith("Do the work") and sent[0].user_prompt == "Do the work"
    numbers = [e.seq for e in events]
    assert numbers == sorted(set(numbers)) and len(events) > len(seen)
    assert any("restarted" in str(e.payload.get("message")) for e in events)
    assert asked.status == "expired"


def test_a_turn_stopped_by_a_human_stays_stopped(slow, monkeypatch):
    async def scenario():
        async with App(monkeypatch) as app:
            agent = await make_agent(slow, "Solo")
            chat = await sessions_routes.create_session(SessionIn(agent_id=agent))
            turn = await sessions_routes.create_turn(chat["id"], TurnIn(prompt="x"))
            await _until(_working)
            await app.queue.request_cancel(turn["id"])
        return (await _until(bool))[0]
    assert _play(scenario).status == "cancelled"


def _repo(path):
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@l"],
                 ["config", "user.name", "t"], ["add", "-A"],
                 ["commit", "-q", "--allow-empty", "-m", "i"]):
        subprocess.run(["git", *args], cwd=path, check=True)


async def _run_flow(app, nodes, edges, **context):
    flow = await make_flow("f", {"nodes": nodes, "edges": edges})
    async with db_mod.session_scope() as s:
        project = (await s.execute(sa.select(Project))).scalars().first()
        run = FlowRun(flow_id=flow, project_id=project.id, status="pending", inputs={}, context=context)
        s.add(run)
        await s.flush()
        run_id = run.id
    app.flows.launch(run_id)
    return run_id


def _ended(runs):
    return all(r.status in ("succeeded", "failed", "cancelled") for r in runs)


def test_steps_side_by_side_go_on_in_their_own_copies(slow, monkeypatch):
    (slow / "project" / ".gitignore").write_text("orch-demo-report.md\n")     # both write it
    _repo(slow / "project")

    async def scenario():
        async with App(monkeypatch) as app:
            agent = await make_agent(slow, "Solo")
            steps = [{"key": k, "kind": "agent", "agent_id": agent, "prompt": k} for k in "ab"]
            await _run_flow(app, [*steps, {"key": "end", "kind": "script", "command": "echo ok"}],
                            [{"from": k, "to": "end", "condition": "on_success"} for k in "ab"],
                            isolate=True, isolate_agents=True)
            turns = await _until(lambda t: len(t) == 2 and all(x.status == "running" for x in t))
            for turn in turns:
                await _has_events(turn.id)
        first = {t.id: t.worktree_path for t in turns}
        async with App(monkeypatch):
            runs = await _until(_ended, FlowRun)
            nodes = await _until(bool, NodeRun)
            turns = await _until(bool)
        return first, runs[0], nodes, turns

    first, run, nodes, turns = _play(scenario)
    assert run.status == "succeeded", run.error
    assert {n.status for n in nodes} == {"succeeded"}
    assert {t.id: t.worktree_path for t in turns} == first      # the same turns, the same copies


def test_a_script_runs_again(app_env, monkeypatch):
    async def scenario():
        async with App(monkeypatch) as app:
            await make_agent(app_env, "Solo")
            await _run_flow(app, [{"key": "s", "kind": "script",
                                   "command": "echo x >> n; test $(wc -l < n) -gt 1 || sleep 60"}], [])
            while not (app_env / "project" / "n").exists():
                await asyncio.sleep(0.05)
        between = (await _until(bool, NodeRun))[0]
        async with App(monkeypatch):
            runs = await _until(_ended, FlowRun)
        return between, runs[0], (await _until(bool, NodeRun))[0]

    between, run, node = _play(scenario)
    assert between.status == "running"
    assert (run.status, node.status, node.attempt) == ("succeeded", "succeeded", 1)


def test_a_failure_while_the_app_goes_down_does_not_count(app_env, monkeypatch):
    """The stop signal reaches a script (or a link to a machine closes) before `stop()`."""
    async def scenario():
        async with App(monkeypatch) as app:
            await make_agent(app_env, "Solo")
            await _run_flow(app, [{"key": "s", "kind": "script",
                                   "command": "test -e go && exit 0; touch here; sleep 1; exit 3"}], [])
            while not (app_env / "project" / "here").exists():
                await asyncio.sleep(0.05)
            app.queue.going_down()
            app.flows.going_down()
            await asyncio.sleep(1.5)
        between = (await _until(bool, NodeRun))[0]
        (app_env / "project" / "go").touch()
        async with App(monkeypatch):
            return between, (await _until(_ended, FlowRun))[0]

    between, run = _play(scenario)
    assert (between.status, run.status) == ("running", "succeeded")


@pytest.mark.parametrize("where,age,back", [
    ("here", 1, True),          # killed a second ago: no need to wait for the heartbeat
    ("elsewhere", 1, False),    # another computer may still be at it
    ("elsewhere", 100, True),
])
def test_after_a_kill(app_env, monkeypatch, where, age, back):
    async def scenario():
        await db_mod.init_db()
        agent = await make_agent(app_env, "Solo")
        chat = await sessions_routes.create_session(SessionIn(agent_id=agent))
        dead = await asyncio.create_subprocess_exec("true")
        await dead.wait()
        host = runner_mod.socket.gethostname() if where == "here" else "far"
        async with db_mod.session_scope() as s:
            turn = Turn(session_id=chat["id"], seq=1, prompt="x", status="running")
            s.add(turn)
            await s.flush()
            s.add(Job(kind="turn", ref_id=turn.id, state="running", locked_by=f"{host}:{dead.pid}",
                      heartbeat_at=utcnow() - timedelta(seconds=age)))
        await runner_mod.Runner()._recover()
        return (await _until(bool))[0]

    turn = _play(scenario)
    assert turn.status == ("queued" if back else "running")
    assert bool((turn.output or {}).get("interrupted")) is back


def test_reports_of_both_parts_are_one():
    before = {"root": "/r", "tree": "/t", "changed": ["a", "b"], "strayed": [], "maybe_strayed": []}
    now = {"root": "/r", "tree": "/t", "changed": ["b", "c"], "strayed": ["z"], "maybe_strayed": []}
    assert handover.together(before, now) == before | {"changed": ["a", "b", "c"], "strayed": ["z"]}
    assert handover.together({}, now) == now and handover.together(before, {}) == before
