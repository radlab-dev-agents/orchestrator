"""Duplicating agents and flows, global (project-less) flows, directory uploads."""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.datastructures import UploadFile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import realtime
from app.api.routes import agents as agents_mod
from app.api.routes import chains as chains_mod
from app.api.routes import flows as flows_mod
from app.api.routes import sessions as sessions_mod
from app.api.routes.common import copy_name
from app.api.routes.schemas import FlowIn, FlowRunIn, SessionIn, TurnIn
from app.config import settings
from app.db import Base
from app.flows import engine as engine_mod
from app.models import (
    Agent,
    AgentEnvSet,
    Artifact,
    CommandDef,
    EnvSet,
    Flow,
    FlowChain,
    FlowRun,
    Project,
    Trigger,
)
from app.services import capabilities as caps_mod
from app.services import triggers as triggers_svc


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lib.db'}",
                                 poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    asyncio.run(prepare())

    async def publish(*_args, **_kwargs):
        return None

    class Queue:
        async def enqueue_turn(self, turn_id, priority=100):
            return turn_id

    class Supervisor:
        def launch(self, run_id):
            return None

    for module in (agents_mod, chains_mod, flows_mod, sessions_mod, caps_mod,
                   engine_mod, triggers_svc):
        monkeypatch.setattr(module, "session_scope", scope)
    monkeypatch.setattr(sessions_mod, "runner", Queue())
    monkeypatch.setattr(flows_mod, "supervisor", Supervisor())
    monkeypatch.setattr(engine_mod, "supervisor", Supervisor())
    monkeypatch.setattr(realtime.bus, "publish", publish)
    previous = settings.data_dir
    object.__setattr__(settings, "data_dir", tmp_path / "data")
    (tmp_path / "data" / "uploads").mkdir(parents=True)
    yield factory
    object.__setattr__(settings, "data_dir", previous)
    asyncio.run(engine.dispose())


async def _add(factory, *rows):
    async with factory() as s:
        s.add_all(rows)
        await s.commit()
    return rows[0]


async def _project(factory, name="P", root="/tmp"):
    return await _add(factory, Project(name=name, root_path=root))


# --- duplicate ----------------------------------------------------------------
def test_copy_names_count_up_and_never_stack():
    assert copy_name("Coder", {"Coder"}, 120) == "Coder (copy 00)"
    assert copy_name("Coder", {"Coder", "Coder (copy 00)"}, 120) == "Coder (copy 01)"
    assert copy_name("Coder (copy 00)", {"Coder (copy 00)"}, 120) == "Coder (copy 01)"
    taken = {f"x (copy {n:02d})" for n in range(100)}
    assert copy_name("x", taken, 120) == "x (copy 100)"
    long = copy_name("n" * 120, set(), 120)
    assert len(long) == 120 and long.endswith(" (copy 00)")


def test_duplicating_an_agent_copies_the_definition_and_env_sets(db):
    async def scenario():
        env = await _add(db, EnvSet(name="keys"))
        source = await _add(db, Agent(
            name="Coder", slug="coder", engine="claude", effort="high",
            system_prompt="be careful", capabilities={"ingest": {"folder": "in"}},
            is_archived=False))
        await _add(db, AgentEnvSet(agent_id=source.id, env_set_id=env.id, position=0))
        first = await agents_mod.duplicate_agent(source.id)
        second = await agents_mod.duplicate_agent(source.id)
        async with db() as s:
            links = (await s.execute(sa.select(AgentEnvSet.env_set_id).where(
                AgentEnvSet.agent_id == first["id"]))).scalars().all()
        return source, env, first, second, links

    source, env, first, second, links = asyncio.run(scenario())
    assert [first["name"], second["name"]] == ["Coder (copy 00)", "Coder (copy 01)"]
    assert first["slug"] == "coder-copy-00" and first["id"] != source.id
    assert (first["engine"], first["effort"], first["system_prompt"]) == \
        ("claude", "high", "be careful")
    assert first["capabilities"] == {"ingest": {"folder": "in"}}
    assert links == [env.id]


def test_duplicating_a_flow_copies_the_graph_but_no_triggers(db):
    async def scenario():
        flow = await _add(db, Flow(name="Release", description="d",
                                   graph={"nodes": [{"key": "a", "kind": "script"}]}))
        await _add(db, Trigger(flow_id=flow.id, kind="cron", schedule="0 * * * *"))
        made = await flows_mod.duplicate_flow(flow.id)
        async with db() as s:
            triggers = (await s.execute(sa.select(Trigger.flow_id))).scalars().all()
        return flow, made, triggers

    flow, made, triggers = asyncio.run(scenario())
    assert made["name"] == "Release (copy 00)" and made["id"] != flow.id
    assert made["graph"] == flow.graph and made["project_id"] is None
    assert triggers == [flow.id]


# --- global flows ---------------------------------------------------------------
def test_flows_can_be_global_and_lists_include_them(db):
    async def scenario():
        project = await _project(db)
        glob = await flows_mod.create_flow(FlowIn(name="g"))
        own = await flows_mod.create_flow(FlowIn(name="p", project_id=project.id))
        names = {
            key: [f["name"] for f in await flows_mod.list_flows(value)]
            for key, value in (("project", project.id), ("global", "global"), ("all", None))}
        # strict is the Flows tab: only the scope's own flows
        strict_names = {
            key: [f["name"] for f in await flows_mod.list_flows(value, strict=True)]
            for key, value in (("project", project.id), ("global", "global"), ("none", None))}
        # a PATCH without the key keeps the project; an explicit null frees the flow
        kept = await flows_mod.update_flow(own["id"], FlowIn(name="p2"))
        freed = await flows_mod.update_flow(own["id"], FlowIn(name="p3", project_id=None))
        with pytest.raises(HTTPException):
            await flows_mod.create_flow(FlowIn(name="x", project_id="nope"))
        return project, glob, names, strict_names, kept, freed

    project, glob, names, strict_names, kept, freed = asyncio.run(scenario())
    assert glob["project_id"] is None
    assert names == {"project": ["g", "p"], "global": ["g"], "all": ["g", "p"]}
    assert strict_names == {"project": ["p"], "global": ["g"], "none": ["g"]}
    assert kept["project_id"] == project.id and freed["project_id"] is None


def test_strict_lists_show_only_the_scopes_own_agents_and_commands(db, monkeypatch):
    from app.api.routes import commands as commands_mod

    # the shared fixture patches session_scope for the other route modules
    @asynccontextmanager
    async def scope():
        async with db() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise
    monkeypatch.setattr(commands_mod, "session_scope", scope)

    async def scenario():
        project = await _project(db)
        other = await _project(db, "other")
        await _add(db, Agent(name="Glob", slug="glob", engine="demo"),
                   Agent(name="Own", slug="own", engine="demo", project_id=project.id),
                   Agent(name="Other", slug="other", engine="demo", project_id=other.id))
        await _add(db, CommandDef(name="G", command="true"),
                   CommandDef(name="O", command="true", project_id=project.id),
                   CommandDef(name="X", command="true", project_id=other.id))
        loose = [a["name"] for a in await agents_mod.list_agents(project.id)]
        strict = [a["name"] for a in await agents_mod.list_agents(project.id, strict=True)]
        global_strict = [a["name"] for a in await agents_mod.list_agents("global", strict=True)]
        cmds_loose = [c["name"] for c in await commands_mod.list_commands(project.id)]
        cmds_strict = [c["name"] for c in await commands_mod.list_commands(project.id, strict=True)]
        cmds_global = [c["name"] for c in await commands_mod.list_commands("global", strict=True)]
        return loose, strict, global_strict, cmds_loose, cmds_strict, cmds_global

    loose, strict, global_strict, cmds_loose, cmds_strict, cmds_global = \
        asyncio.run(scenario())
    # the editor's loose form still mixes global + the project's own
    assert loose == ["Glob", "Own"]
    assert cmds_loose == ["G", "O"]
    # the list tabs' strict form shows only the scope's own
    assert strict == ["Own"]
    assert global_strict == ["Glob"]
    assert cmds_strict == ["O"]
    assert cmds_global == ["G"]


def test_a_global_flow_runs_where_the_caller_says(db):
    async def scenario():
        here, elsewhere = await _project(db, "here"), await _project(db, "else")
        glob = await flows_mod.create_flow(FlowIn(name="g"))
        own = await flows_mod.create_flow(FlowIn(name="p", project_id=here.id))
        runs = [
            await flows_mod.run_flow(glob["id"], FlowRunIn(project_id=here.id)),
            await flows_mod.run_flow(glob["id"], FlowRunIn()),
            await flows_mod.run_flow(own["id"], FlowRunIn(project_id=elsewhere.id)),
        ]
        return here, [r["project_id"] for r in runs]

    here, projects = asyncio.run(scenario())
    assert projects == [here.id, None, here.id]


def test_a_global_flow_with_agents_of_two_projects_is_flagged(db):
    async def scenario():
        one, two = await _project(db, "1"), await _project(db, "2")
        a = await _add(db, Agent(name="a", slug="a", engine="demo", project_id=one.id))
        b = await _add(db, Agent(name="b", slug="b", engine="demo", project_id=two.id))
        nodes = [{"key": k, "kind": "agent", "agent_id": agent.id, "prompt": "go"}
                 for k, agent in (("x", a), ("y", b))]
        flow = await flows_mod.create_flow(FlowIn(name="g", nodes=nodes))
        return await flows_mod.validate_flow(flow["id"])

    result = asyncio.run(scenario())
    assert not result["ok"] and "different projects" in result["problems"][0]


def test_a_chained_global_flow_inherits_the_upstream_project(db, monkeypatch):
    monkeypatch.setattr(engine_mod.supervisor, "launch", lambda _r: None)

    async def scenario():
        project = await _project(db)
        first = await _add(db, Flow(name="first", project_id=project.id, graph={}))
        after = await _add(db, Flow(name="after", graph={}))
        run = await _add(db, FlowRun(flow_id=first.id, project_id=project.id))
        trigger = await _add(db, Trigger(flow_id=after.id, kind="flow_run",
                                         source_flow_id=first.id))
        fired = await triggers_svc.fire(
            trigger.id, context={"upstream": {"flow_run_id": run.id}})
        async with db() as s:
            return project, (await s.get(FlowRun, fired["flow_run_id"])).project_id

    project, inherited = asyncio.run(scenario())
    assert inherited == project.id


def test_the_project_view_shows_the_global_flows_its_plans_use(db):
    async def scenario():
        project = await _project(db)
        used = await _add(db, Flow(name="used", graph={}))
        await _add(db, Flow(name="unused", graph={}))
        await _add(db, FlowChain(name="plan", project_id=project.id,
                                 steps=[{"flow_id": used.id}]))
        return await chains_mod.list_planned_runs(project.id)

    payload = asyncio.run(scenario())
    assert payload["chains"][0]["steps"][0]["flow_name"] == "used"
    assert "unused" not in str(payload)


# --- uploads ---------------------------------------------------------------------
def _upload(session_id, name, body=b"x", path=""):
    return sessions_mod.upload_attachment(
        session_id, UploadFile(file=BytesIO(body), filename=name), path=path)


async def _ingest_chat(factory, folder=""):
    agent = await _add(factory, Agent(name="I", slug=f"i{folder}", engine="demo",
                                      capabilities={"ingest": {"folder": folder}}))
    return (await sessions_mod.create_session(SessionIn(agent_id=agent.id)))["id"]


def test_file_names_with_spaces_are_accepted(db):
    async def scenario():
        chat = await _ingest_chat(db)
        staged = await _upload(chat, "my notes (v2).txt")
        return await sessions_mod.create_turn(
            chat, TurnIn(prompt="read", attachment_ids=[staged["id"]]))

    turn = asyncio.run(scenario())
    assert turn["prompt"].endswith("[attachment] my notes _v2_.txt")


@pytest.mark.parametrize("path", [
    "../etc/passwd", "a/../../b", "/abs/file", "a//b", "a/./b", "repo/.git/hooks/pre-commit",
    "a\\..\\..\\b", "/".join("d" * 30),
])
def test_unsafe_upload_paths_are_refused(db, path):
    async def scenario():
        chat = await _ingest_chat(db)
        with pytest.raises(HTTPException) as exc:
            await _upload(chat, "b", path=path)
        return exc.value.status_code

    assert asyncio.run(scenario()) == 400


def test_a_directory_arrives_as_a_tree_and_never_merges_into_an_old_one(db, tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "in" / "proj").mkdir(parents=True)
    (workspace / "in" / "proj" / "app.py").write_text("old")

    async def scenario():
        chat = await _ingest_chat(db, "in")
        staged = [await _upload(chat, "app.py", b"new", "proj/app.py"),
                  await _upload(chat, "util.py", b"u", "proj/pkg/util.py"),
                  await _upload(chat, "todo.md", b"t")]
        turn = await sessions_mod.create_turn(
            chat, TurnIn(prompt="go", attachment_ids=[s["id"] for s in staged]))
        first = await caps_mod.deliver_attachments(turn["id"], str(workspace), turn["prompt"])
        again = await caps_mod.deliver_attachments(turn["id"], str(workspace), turn["prompt"])
        return turn["prompt"], first, again

    queued, first, again = asyncio.run(scenario())
    assert queued == ("go\n\n[attachment] in/proj/ (directory, 2 files)\n"
                      "[attachment] in/todo.md")
    assert (workspace / "in" / "proj" / "app.py").read_text() == "old"
    assert (workspace / "in" / "proj-1" / "app.py").read_text() == "new"
    assert (workspace / "in" / "proj-1" / "pkg" / "util.py").read_text() == "u"
    assert first == ("go\n\n[attachment] in/proj-1/ (directory, 2 files)\n"
                     "[attachment] in/todo.md")
    assert again == first, "a resumed or retried turn keeps its copies"
    assert not (workspace / "in" / "proj-2").exists()


def test_a_retry_copies_again_when_the_workspace_is_new(db, tmp_path):
    async def scenario():
        chat = await _ingest_chat(db)
        staged = await _upload(chat, "spec.md", b"# spec")
        turn = await sessions_mod.create_turn(
            chat, TurnIn(prompt="p", attachment_ids=[staged["id"]]))
        prompts = []
        for name in ("first", "second"):          # e.g. the worktree was removed
            (tmp_path / name).mkdir()
            prompts.append(await caps_mod.deliver_attachments(
                turn["id"], str(tmp_path / name), turn["prompt"]))
        async with db() as s:
            row = (await s.execute(sa.select(Artifact))).scalars().one()
        return prompts, row.meta

    prompts, meta = asyncio.run(scenario())
    assert prompts == ["p\n\n[attachment] spec.md"] * 2
    assert (tmp_path / "second" / "spec.md").read_text() == "# spec"
    assert Path(meta["staged"]).is_file()


def test_agent_archive_then_unarchive(db):
    """Archive is soft (plain DELETE); unarchive brings the agent back to
    the active list, is idempotent, and 404s on an unknown id."""
    async def scenario():
        agent = await _add(db, Agent(name="Old timer", slug="old-timer",
                                     engine="claude"))
        await agents_mod.delete_agent(agent.id)          # plain DELETE = archive
        async with db() as s:
            assert (await s.get(Agent, agent.id)).is_archived is True

        result = await agents_mod.unarchive_agent(agent.id)
        assert result == {"ok": True, "is_archived": False}
        async with db() as s:
            assert (await s.get(Agent, agent.id)).is_archived is False

        assert (await agents_mod.unarchive_agent(agent.id))["is_archived"] is False
        with pytest.raises(HTTPException) as exc:
            await agents_mod.unarchive_agent("missing")
        assert exc.value.status_code == 404
        return None

    asyncio.run(scenario())
