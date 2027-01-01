"""Retry, continuing after a stop, and deleting chats.

A real `Runner` on a throw-away database: the CLI is a tiny python script standing
in for the engine, so `_execute_turn` runs for real (spawn, parse, finalize).
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import realtime
from app import runner as runner_mod
from app.api.routes import flows as flows_routes
from app.api.routes import sessions as sessions_mod
from app.api.routes.schemas import BulkDeleteIn
from app.config import settings
from app.db import Base
from app.engines.base import NormalizedEvent, lost_session
from app.flows import engine as engine_mod
from app.models import (
    Agent,
    Approval,
    Artifact,
    ChatBranch,
    ChatSession,
    Flow,
    FlowRun,
    NodeRun,
    RunEvent,
    SearchDoc,
    Turn,
)
from app.services import capabilities as caps_mod
from app.services import triggers as triggers_svc
from app.services.envs import EnvResolution
from app.services.search import index_turn


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'life.db'}",
                                 poolclass=NullPool)

    @sa.event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys(connection, _record):
        connection.cursor().execute("PRAGMA foreign_keys=ON")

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
            await conn.exec_driver_sql(
                "CREATE VIRTUAL TABLE search_fts USING fts5(text, turn_id UNINDEXED)")
    asyncio.run(prepare())

    async def publish(*_args, **_kwargs):
        return None

    for module in (runner_mod, caps_mod, sessions_mod, engine_mod, flows_routes,
                   triggers_svc):
        monkeypatch.setattr(module, "session_scope", scope)
    monkeypatch.setattr(realtime.bus, "publish", publish)
    previous = settings.data_dir
    object.__setattr__(settings, "data_dir", tmp_path / "data")
    for name in ("logs", "artifacts", "uploads", "worktrees"):
        (tmp_path / "data" / name).mkdir(parents=True, exist_ok=True)
    yield factory
    object.__setattr__(settings, "data_dir", previous)
    asyncio.run(engine.dispose())


@pytest.fixture()
def runner(monkeypatch):
    instance = runner_mod.Runner()
    monkeypatch.setattr(sessions_mod, "runner", instance)
    monkeypatch.setattr(runner_mod, "runner", instance)

    async def version(_name):
        return "test"

    monkeypatch.setattr(runner_mod, "engine_version", version)
    return instance


# The stand-in CLI: fails like a real one when asked to resume a conversation it
# does not have, otherwise announces its session and answers.
CLI = """
import json, sys, time
ref, mode = sys.argv[1], sys.argv[2]
if ref and mode == "lost":
    sys.stderr.write("No conversation found with session ID: " + ref + chr(10))
    sys.exit(1)
if ref and mode == "crash":
    sys.stderr.write("boom" + chr(10))
    sys.exit(1)
print(json.dumps({"sid": ref or "new-1"}), flush=True)
time.sleep(float(sys.argv[3]))
print(json.dumps({"text": "hello"}), flush=True)
"""


class ScriptEngine:
    name = "demo"

    def __init__(self, mode: str = "ok", delay: float = 0.0) -> None:
        self.mode, self.delay = mode, delay
        self.refs: list[str | None] = []

    def build_command(self, req):
        return [sys.executable, "-c", CLI, req.session_ref or "", self.mode, str(self.delay)]

    def build_env(self, req):
        self.refs.append(req.session_ref)
        return dict(os.environ)

    def parse_line(self, line, state):
        data = json.loads(line)
        if "sid" in data:
            state.session_id = data["sid"]
            return [NormalizedEvent("session.init", {"session_id": data["sid"]})]
        state.text_parts.append(data["text"])
        return [NormalizedEvent("message", {"text": data["text"]})]


async def _chat(factory, tmp_path, *, engine_session_id=None, **turn_fields):
    """An agent, a chat and one turn; returns (session id, turn id)."""
    async with factory() as s:
        agent = Agent(name="A", slug=f"a-{os.urandom(4).hex()}", engine="demo",
                      working_dir=str(tmp_path), isolate_worktree=False)
        s.add(agent)
        await s.flush()
        chat = ChatSession(agent_id=agent.id, isolate_worktree=False,
                           engine_session_id=engine_session_id)
        s.add(chat)
        await s.flush()
        turn = Turn(session_id=chat.id, seq=1, prompt="task",
                    **{"status": "queued", **turn_fields})
        s.add(turn)
        await s.commit()
        return chat.id, turn.id


async def _get(factory, model, ident):
    async with factory() as s:
        return await s.get(model, ident)


async def _events(factory, turn_id):
    async with factory() as s:
        return (await s.execute(sa.select(RunEvent).where(RunEvent.turn_id == turn_id)
                                .order_by(RunEvent.seq))).scalars().all()


# --- continuing a conversation ------------------------------------------------
def test_the_engine_session_is_stored_while_the_turn_still_runs(
        db, runner, tmp_path, monkeypatch):
    monkeypatch.setattr(runner_mod, "get_engine", lambda _n: ScriptEngine(delay=2.0))

    async def scenario():
        chat_id, turn_id = await _chat(db, tmp_path)
        task = asyncio.create_task(runner._execute_turn(turn_id))
        seen = None
        for _ in range(60):
            await asyncio.sleep(0.05)
            seen = (await _get(db, ChatSession, chat_id)).engine_session_id
            if seen:
                break
        status_then = (await _get(db, Turn, turn_id)).status
        await task
        return seen, status_then

    assert asyncio.run(scenario()) == ("new-1", "running")


def test_an_armed_cli_fork_is_used_once_and_then_cleared(db, runner, tmp_path, monkeypatch):
    class ForkEngine(ScriptEngine):
        def __init__(self):
            super().__init__()
            self.caps = {"resume": True, "fork": True}
            self.opts: list[dict] = []

        def build_env(self, req):
            self.opts.append(dict(req.engine_opts or {}))
            return super().build_env(req)

    cli = ForkEngine()
    monkeypatch.setattr(runner_mod, "get_engine", lambda _n: cli)

    async def scenario():
        chat_id, turn_id = await _chat(db, tmp_path)
        async with db() as s:
            s.add(ChatBranch(session_id=chat_id, branch_id="b1", name="alt",
                             fork_from_engine_session_id="sess-parent"))
            (await s.get(Turn, turn_id)).branch_id = "b1"
            await s.commit()
        status, error = await runner._execute_turn(turn_id)
        return status, error, await _get(db, ChatBranch, (chat_id, "b1"))

    status, error, row = asyncio.run(scenario())
    assert status == "succeeded", error
    assert cli.refs == ["sess-parent"]        # --resume/--fork-session source
    assert cli.opts == [{"fork": True}]       # the adapter's flag is switched on
    assert row.engine_session_id == "sess-parent"
    assert row.fork_from_engine_session_id is None


def test_a_lost_conversation_is_replaced_by_a_new_one(db, runner, tmp_path, monkeypatch):
    cli = ScriptEngine("lost")
    monkeypatch.setattr(runner_mod, "get_engine", lambda _n: cli)

    async def scenario():
        chat_id, turn_id = await _chat(db, tmp_path, engine_session_id="old-9")
        status, error = await runner._execute_turn(turn_id)
        return (status, error, await _get(db, ChatSession, chat_id),
                await _get(db, Turn, turn_id), await _events(db, turn_id))

    status, error, chat, turn, events = asyncio.run(scenario())
    assert (status, turn.result_text) == ("succeeded", "hello"), error
    assert cli.refs == ["old-9", None], "resume first, then once without it"
    assert chat.engine_session_id == "new-1"
    assert any(e.type == "info" and e.payload["message"] == runner_mod.LOST_SESSION_NOTE
               for e in events)


def test_a_finished_turn_can_still_be_merged_without_a_project(
        db, runner, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"],
                 ["config", "user.name", "t"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)

    class Writer(ScriptEngine):
        def build_command(self, req):
            script = "open('made.txt', 'w').write('x')\n" + CLI
            return [sys.executable, "-c", script, "", "ok", "0"]

    monkeypatch.setattr(runner_mod, "get_engine", lambda _n: Writer())

    async def scenario():
        chat_id, turn_id = await _chat(db, repo)
        async with db() as s:
            chat = await s.get(ChatSession, chat_id)
            chat.isolate_worktree = True
            (await s.get(Agent, chat.agent_id)).isolate_worktree = True
            await s.commit()
        status, error = await runner._execute_turn(turn_id)
        assert status == "succeeded", error
        return await sessions_mod.merge_turn(turn_id)

    merged = asyncio.run(scenario())
    assert merged["ok"] and merged["repo"] == str(repo.resolve())
    assert (repo / "made.txt").read_text(encoding="utf-8") == "x"


def test_other_failures_keep_the_conversation(db, runner, tmp_path, monkeypatch):
    cli = ScriptEngine("crash")
    monkeypatch.setattr(runner_mod, "get_engine", lambda _n: cli)

    async def scenario():
        chat_id, turn_id = await _chat(db, tmp_path, engine_session_id="old-9")
        status, _ = await runner._execute_turn(turn_id)
        return status, (await _get(db, ChatSession, chat_id)).engine_session_id

    assert asyncio.run(scenario()) == ("failed", "old-9")
    assert cli.refs == ["old-9"]


def test_lost_session_needs_the_message_and_the_id():
    assert lost_session("abc", ["Error: ... no rollout found for thread id abc (code -32600)"])
    assert not lost_session("abc", ["No conversation found with session ID: zzz"])
    assert not lost_session("abc", ["something about abc"])
    assert not lost_session(None, ["No conversation found with session ID: None"])


class FakeHub:
    def __init__(self, *results):
        self.results, self.sent = list(results), []

    def is_online(self, _runner_id):
        return True

    async def dispatch(self, _runner_id, payload, on_event, _timeout):
        self.sent.append(dict(payload))
        return self.results.pop(0)


async def _remote(runner, turn_id, chat_id, factory):
    chat = await _get(factory, ChatSession, chat_id)
    return await runner._execute_remote(
        turn_id, {"runner_id": "r1", "engine": "claude"},
        {"id": chat_id, "engine_session_id": chat.engine_session_id},
        "task", 1, None, EnvResolution(values={}, sources=[]), engine_name="claude")


def test_a_remote_turn_stopped_before_dispatch_is_never_sent(
        db, runner, tmp_path, monkeypatch):
    hub = FakeHub()
    monkeypatch.setattr("app.runners.hub.hub", hub)

    async def scenario():
        chat_id, turn_id = await _chat(db, tmp_path)
        runner._cancel.add(turn_id)
        status, _ = await _remote(runner, turn_id, chat_id, db)
        return status, (await _get(db, Turn, turn_id)).status

    assert asyncio.run(scenario()) == ("cancelled", "cancelled")
    assert hub.sent == []


def test_a_remote_lost_conversation_is_replaced_too(db, runner, tmp_path, monkeypatch):
    hub = FakeHub(
        {"status": "failed", "text": "", "error": "exit code 1",
         "stderr_tail": ["No conversation found with session ID: old-9"]},
        {"status": "succeeded", "text": "done", "engine_session_id": "new-2"})
    monkeypatch.setattr("app.runners.hub.hub", hub)

    async def scenario():
        chat_id, turn_id = await _chat(db, tmp_path, engine_session_id="old-9")
        status, _ = await _remote(runner, turn_id, chat_id, db)
        return status, (await _get(db, ChatSession, chat_id)).engine_session_id

    assert asyncio.run(scenario()) == ("succeeded", "new-2")
    assert [p["session_ref"] for p in hub.sent] == ["old-9", None]


# --- retry ---------------------------------------------------------------------
def test_retry_starts_a_clean_attempt(db, runner, tmp_path):
    async def scenario():
        _, turn_id = await _chat(db, tmp_path, status="failed", error="x",
                                 result_text="partial", exit_code=1,
                                 diff_patch_path="/tmp/old.patch",
                                 output={"base_root": "/repo", "warnings": ["w"]})
        async with db() as s:
            s.add(RunEvent(turn_id=turn_id, seq=1, type="message", payload={"text": "old"}))
            s.add(Approval(turn_id=turn_id, tool_name="Bash", status="approved"))
            s.add(Artifact(turn_id=turn_id, kind="review_verdict", meta={}))
            s.add(Artifact(turn_id=turn_id, kind="attachment", meta={"name": "a"}))
            await s.commit()
        await sessions_mod.retry_turn(turn_id)
        async with db() as s:
            kinds = (await s.execute(sa.select(Artifact.kind))).scalars().all()
            approvals = (await s.execute(sa.select(Approval))).scalars().all()
        return await _get(db, Turn, turn_id), await _events(db, turn_id), kinds, approvals

    turn, events, kinds, approvals = asyncio.run(scenario())
    assert (turn.status, turn.error, turn.result_text, turn.exit_code) == ("queued", "", "", None)
    assert turn.diff_patch_path is None
    assert turn.output == {"base_root": "/repo"}, "merging still needs the repository"
    assert events == [] and approvals == []
    assert kinds == ["attachment"]


def test_a_turn_stopped_in_the_queue_runs_when_retried(db, runner, tmp_path, monkeypatch):
    monkeypatch.setattr(runner_mod, "get_engine", lambda _n: ScriptEngine())

    async def scenario():
        _, turn_id = await _chat(db, tmp_path)
        await runner.request_cancel(turn_id)          # never started
        await sessions_mod.retry_turn(turn_id)
        return await runner._execute_turn(turn_id)

    status, error = asyncio.run(scenario())
    assert status == "succeeded", error


@pytest.mark.parametrize("status", ["queued", "running", "waiting_approval"])
def test_retry_refuses_an_unfinished_turn(db, runner, tmp_path, status):
    async def scenario():
        _, turn_id = await _chat(db, tmp_path, status=status)
        with pytest.raises(HTTPException) as exc:
            await sessions_mod.retry_turn(turn_id)
        return exc.value.status_code

    assert asyncio.run(scenario()) == 409


def test_retry_waits_for_the_previous_attempt_to_wind_down(db, runner, tmp_path):
    async def scenario():
        _, turn_id = await _chat(db, tmp_path, status="failed")
        runner._active_sessions["chat"] = turn_id     # still inside _run_job
        with pytest.raises(HTTPException) as exc:
            await sessions_mod.retry_turn(turn_id)
        return exc.value.status_code

    assert asyncio.run(scenario()) == 409


# --- retry inside a flow ---------------------------------------------------------
async def _failed_flow(factory, tmp_path):
    """`plan` (agent) failed, so `ship` (script) was skipped and the run closed."""
    async with factory() as s:
        agent = Agent(name="A", slug="a", engine="demo", working_dir=str(tmp_path))
        flow = Flow(name="f", graph={
            "nodes": [{"key": "plan", "kind": "agent"},
                      {"key": "ship", "kind": "script", "command": "echo shipped"}],
            "edges": [{"from": "plan", "to": "ship", "condition": "on_success"}]})
        s.add_all([agent, flow])
        await s.flush()
        run = FlowRun(flow_id=flow.id, status="failed", inputs={}, context={})
        chat = ChatSession(agent_id=agent.id, origin="flow")
        s.add_all([run, chat])
        await s.flush()
        node = NodeRun(flow_run_id=run.id, node_key="plan", kind="agent", status="failed")
        ship = NodeRun(flow_run_id=run.id, node_key="ship", kind="script", status="skipped")
        s.add_all([node, ship])
        await s.flush()
        turn = Turn(session_id=chat.id, seq=1, prompt="plan", status="failed",
                    node_run_id=node.id)
        s.add(turn)
        await s.flush()
        node.turn_id, node.session_id = turn.id, chat.id
        await s.commit()
        return run.id, node.id, turn.id


async def _until_closed(factory, run_id):
    for _ in range(100):
        await asyncio.sleep(0.1)
        run = await _get(factory, FlowRun, run_id)
        if run.status not in ("pending", "running"):
            break
    rows = {}
    async with factory() as s:
        for row in (await s.execute(sa.select(NodeRun).where(
                NodeRun.flow_run_id == run_id))).scalars().all():
            rows[row.node_key] = row
    return run, rows


@pytest.fixture()
def supervisor(monkeypatch):
    instance = engine_mod.FlowSupervisor()
    monkeypatch.setattr(engine_mod, "supervisor", instance)
    return instance


def test_retrying_the_failed_step_carries_the_flow_on(db, runner, supervisor, tmp_path):
    async def scenario():
        run_id, node_id, turn_id = await _failed_flow(db, tmp_path)
        await sessions_mod.retry_turn(turn_id)
        node = await _get(db, NodeRun, node_id)
        assert (node.status, node.turn_id) == ("running", turn_id), "same turn, no new one"
        await runner._finalize(turn_id, "succeeded", "", result_text="the plan")
        run, rows = await _until_closed(db, run_id)
        async with db() as s:
            turns = (await s.execute(sa.select(Turn))).scalars().all()
        return run, rows, len(turns)

    run, rows, turns = asyncio.run(scenario())
    assert run.status == "succeeded", run.error
    assert rows["plan"].outputs["text"] == "the plan"
    assert rows["ship"].status == "succeeded"
    assert "shipped" in rows["ship"].outputs["text"]
    assert turns == 1


def test_stopping_the_queued_retry_closes_the_flow_again(db, runner, supervisor, tmp_path):
    async def scenario():
        run_id, _, turn_id = await _failed_flow(db, tmp_path)
        await sessions_mod.retry_turn(turn_id)
        await runner.request_cancel(turn_id)          # no `_finalize` for this one
        run, rows = await _until_closed(db, run_id)
        return run.status, rows["plan"].status

    assert asyncio.run(scenario()) == ("failed", "cancelled")


def test_an_older_attempt_does_not_speak_for_the_node(db, runner, tmp_path):
    async def scenario():
        _, node_id, turn_id = await _failed_flow(db, tmp_path)
        async with db() as s:
            (await s.get(NodeRun, node_id)).turn_id = "a-newer-turn"
            await s.commit()
        await runner._finalize(turn_id, "succeeded", "")
        node = await _get(db, NodeRun, node_id)
        return node.status, node.turn_id

    assert asyncio.run(scenario()) == ("failed", "a-newer-turn")


def test_node_retry_reopens_a_finished_run(db, runner, supervisor, monkeypatch, tmp_path):
    launched = []
    monkeypatch.setattr(supervisor, "launch", launched.append)

    async def scenario():
        run_id, node_id, _ = await _failed_flow(db, tmp_path)
        result = await flows_routes.retry_node(node_id)
        return run_id, result, await _get(db, FlowRun, run_id)

    run_id, result, run = asyncio.run(scenario())
    assert result["rerun"] == ["plan", "ship"]
    assert run.status == "running" and launched == [run_id]


# --- deleting chats -----------------------------------------------------------
def test_bulk_delete_removes_everything_of_the_chats(db, runner, tmp_path):
    async def scenario():
        doomed, turn_id = await _chat(db, tmp_path, status="succeeded",
                                      result_text="needle in the haystack")
        queued, _ = await _chat(db, tmp_path)
        _, kept_turn = await _chat(db, tmp_path, status="succeeded",
                                      result_text="needle kept")
        async with db() as s:
            s.add(RunEvent(turn_id=turn_id, seq=1, type="message", payload={}))
            s.add(Approval(turn_id=turn_id, tool_name="Bash"))
            s.add(Artifact(turn_id=turn_id, kind="attachment", meta={}))
            for ident in (turn_id, kept_turn):
                await index_turn(s, await s.get(Turn, ident))
            await s.commit()
        staged = settings.uploads_dir / doomed / "x-file"
        staged.parent.mkdir(parents=True)
        staged.write_text("x")

        result = await sessions_mod.bulk_delete_sessions(
            BulkDeleteIn(ids=[doomed, queued, doomed, "already-gone"]))

        async with db() as s:
            counts = {model.__name__: len((await s.execute(sa.select(model))).all())
                      for model in (ChatSession, Turn, RunEvent, Approval, Artifact, SearchDoc)}
            indexed = (await s.execute(sa.text("SELECT turn_id FROM search_fts"))).scalars().all()
        return result, counts, indexed, kept_turn, staged.parent.exists(), runner._cancel

    result, counts, indexed, kept_turn, staged_left, cancelled = asyncio.run(scenario())
    assert result == {"ok": True, "deleted": 2}
    assert counts == {"ChatSession": 1, "Turn": 1, "RunEvent": 0, "Approval": 0,
                      "Artifact": 0, "SearchDoc": 1}
    assert indexed == [kept_turn]
    assert not staged_left
    assert len(cancelled) == 1, "the queued turn was stopped before its chat went away"


def test_a_stale_search_entry_does_not_block_indexing(db, runner, tmp_path):
    async def scenario():
        _, turn_id = await _chat(db, tmp_path, status="succeeded", result_text="fresh")
        async with db() as s:
            # what a delete without cleanup used to leave: rowid 1 is free in
            # `search_docs` again, but still taken in the FTS table
            await s.execute(sa.text(
                "INSERT INTO search_fts (rowid, text, turn_id) VALUES (1, 'old', 'gone')"))
            await index_turn(s, await s.get(Turn, turn_id))
            await s.commit()
            rows = (await s.execute(sa.text("SELECT turn_id FROM search_fts"))).scalars().all()
        return rows, turn_id

    rows, turn_id = asyncio.run(scenario())
    assert rows == [turn_id]


def test_deleting_a_missing_chat_is_a_404(db, runner):
    async def scenario():
        with pytest.raises(HTTPException) as exc:
            await sessions_mod.delete_session("nope")
        return exc.value.status_code

    assert asyncio.run(scenario()) == 404
