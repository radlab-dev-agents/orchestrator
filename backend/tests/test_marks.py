"""Pinning and archiving of anything, and letting a revoked machine back in."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db as db_mod
from app.api.routes import agents, chains, envs, flows, marks, provider_chats, runners, sessions
from app.api.routes.schemas import MarksIn, RunnerIn
from app.db import session_scope
from app.models import (
    Agent,
    ChatSession,
    EntityMark,
    EnvSet,
    Flow,
    FlowChain,
    FlowRun,
    ModelProvider,
    NodeRun,
    Project,
    ProviderChat,
    ProviderMessage,
    Runner,
    Trigger,
    Turn,
)
from app.runners.hub import verify_secret
from app.services import tags as tag_svc
from app_harness import app_env_fixture  # noqa: F401


def play(scenario):
    async def main():
        await db_mod.init_db()
        return await scenario()
    return asyncio.run(main())


async def add(*rows):
    async with session_scope() as db:
        for row in rows:
            db.add(row)
            await db.flush()


async def mark(entity_type, *ids, **what):
    return await marks.set_marks(MarksIn(entity_type=entity_type, ids=list(ids), **what))


async def base():
    await add(Project(id="p1", name="One", root_path="/tmp/one"),
              Project(id="p2", name="Two", root_path="/tmp/two"),
              Agent(id="a1", name="Ann", slug="ann", engine="demo", emoji="🦉"),
              Flow(id="f1", name="Release", graph={}, project_id="p1"),
              Flow(id="f2", name="Audit", graph={}, project_id="p2"))


def test_archived_things_leave_the_lists_and_come_back(app_env):
    async def scenario():
        await base()
        await add(FlowRun(id="r1", flow_id="f1", status="succeeded", inputs={"task": "ship it"}),
                  FlowRun(id="r2", flow_id="f1", status="failed"), EnvSet(id="e1", name="Keys"))
        for kind, listing, one in (("flow", flows.list_flows, "f1"), ("run", flows.list_flow_runs, "r1"),
                                   ("agent", agents.list_agents, "a1"), ("env", envs.list_env_sets, "e1")):
            # a direct call sees the Query default of `flow_id`, not None
            args = {"flow_id": None} if kind == "run" else {}
            assert (await mark(kind, one, archived=True)) == {"updated": [one], "refused": []}
            assert one not in [row["id"] for row in await listing(archived=False, **args)], kind
            assert [row["id"] for row in await listing(archived=True, **args)] == [one], kind
            everything = {row["id"]: row for row in await listing(**args)}
            assert everything[one]["archived"] is True and everything[one]["pinned"] is False
            assert (await marks.list_archive())[0]["id"] == one
            await mark(kind, one, archived=False)
            assert one in [row["id"] for row in await listing(archived=False, **args)], kind
        assert await marks.list_archive() == []
        counts = await flows.mark_status_counts(flow_id=None, archived=False)
        assert counts["all"] == 2
        async with session_scope() as db:                    # no mark left behind
            assert await db.get(EntityMark, ("flow", "f1")) is None
    play(scenario)


def test_an_agent_has_one_archive_whichever_way_it_got_there(app_env):
    async def scenario():
        await base()
        await agents.delete_agent("a1")                      # the plain DELETE archives
        assert [(r["entity_type"], r["title"]) for r in await marks.list_archive()] == [("agent", "Ann")]
        await mark("agent", "a1", archived=False)
        assert (await agents.list_agents(archived=False))[0]["is_archived"] is False
        await mark("agent", "a1", archived=True)
        await agents.unarchive_agent("a1")
        assert await marks.list_archive() == []
    play(scenario)


def test_what_still_works_is_not_archived_and_does_not_stop_the_rest(app_env):
    async def scenario():
        await base()
        await add(FlowRun(id="r1", flow_id="f1", status="running"), FlowRun(id="r2", flow_id="f1", status="failed"),
                  Trigger(id="t1", flow_id="f1", kind="cron", schedule="0 3 * * *"),
                  FlowChain(id="c1", name="Night", project_id="p1", enabled=True,
                            steps=[{"flow_id": "f1", "trigger_id": "t1"}]),
                  ChatSession(id="s1", agent_id="a1", title="Busy"),
                  Turn(id="u1", session_id="s1", prompt="hi", status="running"))
        result = await mark("run", "r1", "r2", "gone", archived=True)
        assert result["updated"] == ["r2"]
        assert [item["id"] for item in result["refused"]] == ["r1", "gone"]
        assert "not finished" in result["refused"][0]["reason"]
        for kind, one in (("flow", "f1"), ("plan", "c1"), ("session", "s1")):
            assert (await mark(kind, one, archived=True))["updated"] == [], kind
        # a paused plan holds its triggers: nothing starts by itself any more
        async with session_scope() as db:
            (await db.get(FlowChain, "c1")).enabled = False
        for kind, one in (("plan", "c1"), ("flow", "f1")):
            assert (await mark(kind, one, archived=True))["updated"] == [one], kind
        assert (await chains.list_chains(archived=False)) == []
        assert (await chains.list_planned_runs(archived=False))["chains"] == []
    play(scenario)


def test_the_chats_of_an_archived_run_leave_with_it(app_env):
    async def scenario():
        await base()
        await add(FlowRun(id="r1", flow_id="f1", status="succeeded"),
                  ChatSession(id="s1", agent_id="a1", title="Step", origin="flow"),
                  ChatSession(id="s2", agent_id="a1", title="Other", origin="flow"),
                  NodeRun(id="n1", flow_run_id="r1", node_key="a", session_id="s1"))
        await mark("run", "r1", archived=True)
        assert [s["id"] for s in await sessions.list_sessions(origin="flow", archived=False)] == ["s2"]
    play(scenario)


def test_pins_list_messages_and_things_within_the_project(app_env):
    async def scenario():
        await base()
        await add(ChatSession(id="s1", agent_id="a1", title="Login bug", project_id="p1"),
                  Turn(id="u1", session_id="s1", status="succeeded", result_text="Fixed  it",
                       prompt="<branch-context>\nold\n</branch-context>\n\nFix the login"),
                  Turn(id="u2", session_id="s1", prompt="sum", pinned=True, checkpoint=True),
                  ModelProvider(id="m1", name="Local", kind="ollama", base_url="http://x"),
                  ProviderChat(id="c1", provider_id="m1", title="Ideas", model="m"),
                  ProviderMessage(id="g1", chat_id="c1", role="assistant", content="Use a queue"))
        await mark("turn", "u1", pinned=True)
        await mark("message", "g1", pinned=True)
        await mark("flow", "f1", "f2", pinned=True)
        rows = {row["id"]: row for row in await marks.list_pins()}
        assert set(rows) == {"u1", "g1", "f1", "f2"}         # a summary point pins itself: not listed
        assert (rows["u1"]["title"], rows["u1"]["note"], rows["u1"]["sub"], rows["u1"]["parent_id"]) \
            == ("Fix the login", "Fixed it", "Login bug", "s1")
        assert (rows["g1"]["title"], rows["g1"]["parent_id"]) == ("Use a queue", "c1")
        assert {row["id"] for row in await marks.list_pins(project_id="p1")} == {"u1", "g1", "f1"}
        chat = await provider_chats.get_provider_chat("c1")
        assert chat["messages"][0]["pinned"] is True
        # archived, the pin waits and comes back with the thing
        await mark("flow", "f1", archived=True)
        assert "f1" not in {row["id"] for row in await marks.list_pins()}
        await mark("flow", "f1", archived=False)
        assert "f1" in {row["id"] for row in await marks.list_pins()}
        # deleted, it takes its marks along
        async with session_scope() as db:
            await tag_svc.purge_entity_tags(db, "flow", "f1")
        assert "f1" not in {row["id"] for row in await marks.list_pins()}
    play(scenario)


def test_marks_refuse_what_makes_no_sense(app_env):
    async def scenario():
        for body, code in ((MarksIn(entity_type="nope", ids=["x"], pinned=True), 400),
                           (MarksIn(entity_type="turn", ids=["x"], archived=True), 400),
                           (MarksIn(entity_type="flow", ids=["x"]), 422)):
            with pytest.raises(HTTPException) as caught:
                await marks.set_marks(body)
            assert caught.value.status_code == code
    play(scenario)


def test_a_revoked_machine_comes_back_with_a_new_secret(app_env):
    async def scenario():
        made = await runners.create_runner(RunnerIn(name="Box"))
        with pytest.raises(HTTPException) as caught:
            await runners.restore_runner(made["id"])
        assert caught.value.status_code == 409
        await runners.revoke_runner(made["id"])
        back = await runners.restore_runner(made["id"])
        assert back["secret"] != made["secret"] and back["secret"] in back["command"]
        async with session_scope() as db:
            row = await db.get(Runner, made["id"])
            assert row.revoked_at is None and row.status == "offline"
            assert verify_secret(back["secret"], row.secret_hash)
            assert not verify_secret(made["secret"], row.secret_hash)
    play(scenario)


# --- read-only ----------------------------------------------------------------- #
async def _conflict(fn):
    with pytest.raises(HTTPException) as caught:
        await fn
    assert caught.value.status_code == 409


def test_readonly_persists_and_keeps_row_with_other_marks(app_env):
    async def scenario():
        await base()
        assert (await mark("flow", "f1", readonly=True)) == {"updated": ["f1"], "refused": []}
        rows = {r["id"]: r for r in await flows.list_flows()}
        assert rows["f1"]["readonly"] is True and rows["f1"]["read_only"] is True
        assert rows["f2"]["readonly"] is False
        assert (await flows.get_flow("f1"))["readonly"] is True
        # unlocking while pinned keeps the row; unpinning a readonly flow keeps it too
        await mark("flow", "f1", pinned=True)
        await mark("flow", "f1", readonly=False)
        async with session_scope() as db:
            assert (await db.get(EntityMark, ("flow", "f1"))).pinned_at is not None
        await mark("flow", "f1", pinned=False)
        async with session_scope() as db:
            assert await db.get(EntityMark, ("flow", "f1")) is None
        await mark("flow", "f1", readonly=True)
        await mark("flow", "f1", archived=True)      # pin/archive still work read-only
        await mark("flow", "f1", archived=False)
        assert (await flows.get_flow("f1"))["readonly"] is True
        with pytest.raises(HTTPException) as caught:  # readonly only for definition kinds
            await marks.set_marks(MarksIn(entity_type="run", ids=["x"], readonly=True))
        assert caught.value.status_code == 400
    play(scenario)


def test_readonly_guards_agent_edits_but_not_smoke_or_unarchive(app_env):
    from app.api.routes import agents as agents_routes
    from app.api.routes.schemas import AgentFilesIn, AgentIn, ProjectMoveIn
    async def scenario():
        await base()
        await mark("agent", "a1", readonly=True)
        await _conflict(agents_routes.update_agent("a1", AgentIn(name="Ann", engine="demo")))
        await _conflict(agents_routes.move_agent("a1", ProjectMoveIn(project_id="p1")))
        await _conflict(agents_routes.update_agent_files("a1", AgentFilesIn()))
        await _conflict(agents_routes.duplicate_agent("a1"))
        await _conflict(agents_routes.delete_agent("a1"))
        await agents_routes.unarchive_agent("a1")    # allowed
        await mark("agent", "a1", readonly=False)    # unlocking restores edits
        assert (await agents_routes.update_agent(
            "a1", AgentIn(name="Ann", engine="demo")))["readonly"] is False
    play(scenario)


def test_readonly_guards_command_flow_and_prompt_edits(app_env):
    from app.api.routes import chat_prompts as prompts_routes, commands as commands_routes
    from app.api.routes.schemas import (BulkDeleteIn, ChatPromptIn, CommandIn, FlowIn,
                                        FlowRunIn, ProjectMoveIn)
    async def scenario():
        await base()
        cmd = await commands_routes.create_command(
            CommandIn(name="Tests", command="pytest -q"))
        prompt = await prompts_routes.create_chat_prompt(
            ChatPromptIn(name="P", body="do it"))
        for kind, fid in (("command", cmd["id"]), ("prompt", prompt["id"])):
            await mark(kind, fid, readonly=True)
        await _conflict(commands_routes.update_command(
            cmd["id"], CommandIn(name="Tests", command="pytest")))
        await _conflict(commands_routes.delete_command(cmd["id"]))
        await _conflict(prompts_routes.update_chat_prompt(
            prompt["id"], ChatPromptIn(name="P", body="other")))
        await _conflict(prompts_routes.delete_chat_prompt(prompt["id"]))
        assert (await commands_routes.get_command(cmd["id"]))["readonly"] is True
        assert (await prompts_routes.get_chat_prompt(prompt["id"]))["readonly"] is True
        # bulk-delete refuses the read-only prompt but deletes the editable one
        other = await prompts_routes.create_chat_prompt(ChatPromptIn(name="Q", body="x"))
        result = await prompts_routes.bulk_delete_chat_prompts(
            BulkDeleteIn(ids=[prompt["id"], other["id"]]))
        assert result["deleted"] == 1 and result["refused_ids"] == [prompt["id"]]
        await mark("flow", "f1", readonly=True)
        await _conflict(flows.update_flow("f1", FlowIn(name="Release")))
        await _conflict(flows.move_flow("f1", ProjectMoveIn(project_id="p2")))
        await _conflict(flows.delete_flow("f1"))
        await _conflict(flows.duplicate_flow("f1"))
        # execution and validation stay allowed on a read-only flow
        assert await flows.validate_flow("f1") is not None
        assert (await flows.run_flow("f1", FlowRunIn()))["flow_id"] == "f1"
    play(scenario)
