"""A step that repeats until its check passes: the output goes back to the agent."""
from __future__ import annotations

import subprocess

import pytest
import sqlalchemy as sa
from app import db as db_mod
from app.flows.validate import validate_graph_structure
from app.models import ChatSession, FlowRun, NodeRun, Turn
from app_harness import app_env_fixture, make_agent, make_flow, run_app  # noqa: F401
from test_decide_links import ended, start

# Every answer of the demo engine leaves its mark, so the check passes on the third one.
THIRD = "echo x >> count; echo run $(wc -l < count); test $(wc -l < count) -ge 3"


def graph(agent: str, **fields) -> dict:
    return {"nodes": [{"key": "fix", "kind": "agent", "agent_id": agent, "prompt": "Fix it", **fields},
                      {"key": "after", "kind": "script", "command": "wc -l < count"}],
            "edges": [{"from": "fix", "to": "after", "condition": "on_success"}]}


async def rows(run_id: str) -> tuple[dict, list[Turn]]:
    async with db_mod.session_scope() as s:
        nodes = {n.node_key: n for n in (await s.execute(sa.select(NodeRun).where(
            NodeRun.flow_run_id == run_id))).scalars()}
        turns = list((await s.execute(sa.select(Turn).order_by(Turn.seq))).scalars())
    return nodes, turns


def test_the_agent_gets_the_output_until_the_check_passes(app_env, monkeypatch):
    async def scenario(_queue, supervisor):
        agent = await make_agent(app_env, "A")
        run = await start(supervisor, await make_flow("F", graph(agent, until=THIRD)))
        assert await ended(run) == "succeeded"
        nodes, turns = await rows(run)
        assert len(turns) == 3 and len({t.session_id for t in turns}) == 1      # one chat
        assert "run 1" in turns[1].prompt and "run 2" in turns[2].prompt
        check = nodes["fix"].outputs["until"]
        assert (check["tries"], check["limit"], check["passed"]) == (3, 5, True)
        # The next step waited for the check, not just for the first answer.
        assert nodes["after"].outputs["text"].strip() == "3"

    run_app(monkeypatch, scenario)


def test_it_gives_up_after_the_last_try(app_env, monkeypatch):
    async def scenario(_queue, supervisor):
        agent = await make_agent(app_env, "A")
        flow = await make_flow("F", graph(agent, until="echo broken; exit 3", until_tries=2))
        run = await start(supervisor, flow)
        assert await ended(run) == "failed"
        nodes, turns = await rows(run)
        assert len(turns) == 2 and nodes["after"].status == "skipped"
        assert "still fails after 2 tries" in nodes["fix"].error and "exit code 3" in nodes["fix"].error

    run_app(monkeypatch, scenario)


def test_an_own_copy_is_checked_before_it_is_merged(app_env, monkeypatch):
    project = app_env / "project"
    subprocess.run("git init -qb main && git -c user.name=t -c user.email=t@t commit -q "
                   "--allow-empty -m init", shell=True, cwd=project, check=True)

    async def scenario(_queue, supervisor):
        agent = await make_agent(app_env, "A")
        flow = await make_flow("F", graph(agent, until=THIRD, isolate=True))
        run = await start(supervisor, flow)
        assert await ended(run) == "succeeded"
        nodes, turns = await rows(run)
        assert len(turns) == 3 and len({t.worktree_path for t in turns}) == 1
        assert nodes["after"].outputs["text"].strip() == "3"       # merged only once it passed
        assert not (project / "count").exists()

    run_app(monkeypatch, scenario)


def test_a_check_lost_with_a_restart_is_picked_up_again(app_env, monkeypatch):
    """The answer was saved, then the app stopped before the check: the run goes on."""
    async def scenario(_queue, supervisor):
        agent = await make_agent(app_env, "A")
        flow = await make_flow("F", graph(agent, until="true"))
        async with db_mod.session_scope() as s:
            run = FlowRun(flow_id=flow, status="running", context={})
            chat = ChatSession(agent_id=agent, title="c", working_dir=str(app_env / "project"))
            s.add_all([run, chat])
            await s.flush()
            node = NodeRun(flow_run_id=run.id, node_key="fix", kind="agent", status="running",
                           attempt=1, outputs={"held": True})
            s.add(node)
            await s.flush()
            turn = Turn(session_id=chat.id, seq=1, prompt="x", status="succeeded",
                        node_run_id=node.id, result_text="done")
            s.add(turn)
            await s.flush()
            node.turn_id = turn.id
            run_id = run.id
        (app_env / "project" / "count").write_text("1\n")
        supervisor.launch(run_id)
        assert await ended(run_id) == "succeeded"
        nodes, turns = await rows(run_id)
        assert nodes["fix"].outputs["until"]["passed"] and len(turns) == 1

    run_app(monkeypatch, scenario)


@pytest.mark.parametrize(("fields", "bad"), [
    ({"until": "make test"}, False), ({"until": "make test", "until_tries": 20}, False),
    ({"until": ["x"]}, True), ({"until": "x", "until_tries": 0}, True),
    ({"until": "x", "until_tries": 21}, True), ({"until": "x", "until_tries": True}, True)])
def test_the_fields_are_checked(fields, bad):
    problems = validate_graph_structure({"nodes": [{"key": "a", "kind": "agent", "agent_id": "1",
                                          "prompt": "p", **fields}], "edges": []})
    assert any("until" in p for p in problems) is bad
