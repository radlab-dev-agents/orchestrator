"""A chat turned into a flow: its messages as steps, the tests it ran as the check."""
from __future__ import annotations

import pytest
import sqlalchemy as sa
from app import db as db_mod
from app.config import settings
from app.flows.templates import render
from app.models import ChatSession, Project, RunEvent, Turn
from app.services import chat_flow
from app_harness import app_env_fixture, make_agent, run_app  # noqa: F401
from test_decide_links import client, ended, start


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "auth_token", "")


async def make_chat(app_env, messages: list[tuple], commands=()) -> str:
    agent = await make_agent(app_env, "A")
    async with db_mod.session_scope() as s:
        project = (await s.execute(sa.select(Project))).scalar_one()
        chat = ChatSession(agent_id=agent, title="Login bug", project_id=project.id)
        s.add(chat)
        await s.flush()
        for seq, (prompt, status, *extra) in enumerate(messages, 1):
            turn = Turn(session_id=chat.id, seq=seq, prompt=prompt, status=status,
                        checkpoint=bool(extra))
            s.add(turn)
            await s.flush()
        for command in commands:
            s.add(RunEvent(turn_id=turn.id, type="tool.call",
                           payload={"tool": "Bash", "input": {"command": command}}))
        return chat.id


def test_messages_become_steps_and_the_flow_runs(app_env, monkeypatch):
    async def scenario(_queue, supervisor):
        chat = await make_chat(app_env, [
            ("Find the bug. It is in {{ login }}.\n\n[attachment] log.txt", "succeeded"),
            ("this one failed", "failed"),
            ("Summarize this", "succeeded", "checkpoint"),
            ("<branch-context>old</branch-context>\nFix it", "succeeded")],
            commands=["ls", "cat a", "npm test", "cd web && npm run lint", "npm test"])
        async with client() as http:
            plan = (await http.get(f"/api/sessions/{chat}/flow")).json()
            assert plan["steps"] == [
                {"label": "Find the bug", "prompt": "Find the bug. It is in {{ login }}."},
                {"label": "Fix it", "prompt": "Fix it"}]
            assert plan["name"] == "Login bug"
            assert plan["checks"] == ["npm test", "cd web && npm run lint"]     # the last one first
            made = await http.post(f"/api/sessions/{chat}/flow", json={
                "name": "Fix a bug", "steps": plan["steps"], "check": "true"})
            assert made.status_code == 200, made.text
            flow = made.json()
            report = (await http.post(f"/api/flows/{flow['id']}/validate")).json()
        assert not report.get("problems"), report
        assert flow["project_id"] and flow["graph"]["nodes"][1]["until"] == "true"
        run = await start(supervisor, flow["id"])
        assert await ended(run) == "succeeded"
        async with db_mod.session_scope() as s:
            sent = list((await s.execute(sa.select(Turn.prompt).where(
                Turn.node_run_id.is_not(None)).order_by(Turn.created_at))).scalars())
        assert sent[0] == "Find the bug. It is in {{ login }}."       # its braces stayed text
        assert sent[1].startswith("Fix it") and "answer of the **demo engine**" in sent[1]

    run_app(monkeypatch, scenario)


def test_a_flow_and_its_chat_link_to_each_other(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        chat = await make_chat(app_env, [("Do it", "succeeded")])
        async with client() as http:
            made = (await http.post(f"/api/sessions/{chat}/flow", json={
                "name": "Made", "steps": [{"label": "Do", "prompt": "Do it"}]})).json()
            node = {"key": "a", "kind": "script", "command": "true"}
            draft = {"scope": "global", "flow": {"name": "Drafted", "nodes": [node]}}
            applied = await http.post("/api/flow-draft/apply", json={**draft, "session_id": chat})
            assert applied.status_code == 200, applied.text
            drafted = applied.json()["flow"]
            draft["flow"]["name"] = "Alone"
            alone = (await http.post("/api/flow-draft/apply", json={
                **draft, "session_id": "gone"})).json()["flow"]

            shown = (await http.get(f"/api/sessions/{chat}")).json()["flows"]
            assert {(f["id"], f["name"]) for f in shown} == {
                (made["id"], "Made"), (drafted["id"], "Drafted")}
            for flow in (made, drafted):
                # an edit in the editor keeps the link
                await http.patch(f"/api/flows/{flow['id']}", json={
                    "name": flow["name"], "nodes": flow["graph"]["nodes"]})
                found = (await http.get(f"/api/flows/{flow['id']}")).json()
                assert found["source_chat"] == {"id": chat, "title": "Login bug"}
            assert (await http.get(f"/api/flows/{alone['id']}")).json()["source_chat"] is None

            assert (await http.delete(f"/api/sessions/{chat}")).status_code == 200
            assert (await http.get(f"/api/flows/{made['id']}")).json()["source_chat"] is None

    run_app(monkeypatch, scenario)


def test_the_task_of_a_run_can_replace_the_first_message():
    graph = chat_flow.build([{"label": "1. Do", "prompt": "a"}, {"label": "1. Do", "prompt": "b"}],
                            "agent", ask_task=True)
    first, second = graph["nodes"]
    assert first["prompt"] == "{{ inputs.task }}" and "until" not in second
    assert (first["key"], second["key"]) == ("step_1_do", "step_1_do_2")
    assert "{{ nodes.step_1_do.text }}" in second["prompt"]


def test_braces_of_the_chat_survive_the_template():
    for text in ("a {{ b }} {% if x %} {# c #}", "{{% x", "{ {"):
        node = chat_flow.build([{"label": "x", "prompt": text}], "a")["nodes"][0]
        assert render(node["prompt"], {}) == text


@pytest.mark.parametrize(("given", "command"), [
    ({"command": "npm test"}, "npm test"), ({"command": ["bash", "-lc", "npm test"]}, "npm test"),
    ({"command": "/bin/bash -lc 'npm test'"}, "npm test"), ({"path": "x"}, ""), (None, "")])
def test_the_command_is_found_in_the_events_of_every_engine(given, command):
    assert chat_flow.command_of({"input": given}) == command


def test_an_empty_chat_has_nothing_to_offer(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        chat = await make_chat(app_env, [("x", "failed")])
        async with client() as http:
            assert (await http.get(f"/api/sessions/{chat}/flow")).json()["steps"] == []
            assert (await http.post(f"/api/sessions/{chat}/flow",
                                    json={"name": "x", "steps": []})).status_code == 422
            assert (await http.get("/api/sessions/nope/flow")).status_code == 404

    run_app(monkeypatch, scenario)
