"""Conversation branches: regenerate-as-branch, branch switching, turn
deletion, pins, checkpoints, fork-to-new-session and Markdown export.

Route-level tests against a throwaway database with a stub runner (the same
shape as `test_flow_draft.py`): turns stay queued unless a test flips their
status to finished.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import sessions as sessions_mod
from app.api.routes.schemas import BranchIn, ForkSessionIn, PinIn, RegenerateIn, SessionIn, TurnIn
from app.config import settings
from app.db import Base
from app.models import Agent, ChatBranch, ChatSession, Turn
from app.services import capabilities as caps_mod
from app.services.chat_branches import clean_prompt, context_text, engine_can_fork, fork_ref_of


class FakeRunner:
    def __init__(self):
        self.enqueued: list[str] = []

    async def enqueue_turn(self, turn_id: str, priority: int = 100) -> str:
        self.enqueued.append(turn_id)
        return turn_id

    async def waiting_reason(self, db, turn) -> str | None:
        return None


class FakeBus:
    async def publish(self, topic: str, payload: dict) -> None:
        pass


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'branches.db'}")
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

    monkeypatch.setattr(sessions_mod, "session_scope", scope)
    monkeypatch.setattr(caps_mod, "session_scope", scope)
    monkeypatch.setattr(sessions_mod, "runner", FakeRunner())
    monkeypatch.setattr(sessions_mod, "bus", FakeBus())

    previous_data_dir = settings.data_dir
    object.__setattr__(settings, "data_dir", tmp_path / "data")
    (tmp_path / "data" / "uploads").mkdir(parents=True, exist_ok=True)

    yield factory
    object.__setattr__(settings, "data_dir", previous_data_dir)
    asyncio.run(engine.dispose())


async def _agent(factory, engine: str = "demo") -> str:
    async with factory() as s:
        agent = Agent(name="Demo", slug=f"br-{uuid4().hex[:10]}", engine=engine)
        s.add(agent)
        await s.commit()
        return agent.id


async def _chat(factory, agent_id) -> str:
    row = await sessions_mod.create_session(SessionIn(agent_id=agent_id))
    return row["id"]


async def _say(factory, session_id, prompt) -> dict:
    return await sessions_mod.create_turn(session_id, TurnIn(prompt=prompt))


async def _finish(factory, turn_id, result="done", status="succeeded", **kw):
    async with factory() as s:
        turn = await s.get(Turn, turn_id)
        turn.status = status
        turn.result_text = result
        for key, value in kw.items():
            setattr(turn, key, value)
        await s.commit()


async def _turn(factory, turn_id) -> Turn:
    async with factory() as s:
        return await s.get(Turn, turn_id)


async def _path_ids(factory, session_id, branch_id="main") -> list[str]:
    rows = await sessions_mod.session_branch_turns(session_id, branch_id)
    return [r["id"] for r in rows]


# --- chaining and the main branch -------------------------------------------------------- #

def test_turns_chain_on_the_main_branch(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "first")
        t2 = await _say(factory, sid, "second")
        assert t1["branch_id"] == "main" and t1["parent_id"] is None
        assert t2["branch_id"] == "main" and t2["parent_id"] == t1["id"]
        data = await sessions_mod.get_session(sid)
        assert [t["id"] for t in data["turns"]] == [t1["id"], t2["id"]]
        assert data["branches"][0]["id"] == "main"
        assert data["session"]["active_branch_id"] == "main"
    asyncio.run(scenario())


def test_pre_branch_session_gets_its_main_branch_lazily(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "legacy")
        async with factory() as s:      # simulate a session from before branches
            row = await s.get(ChatBranch, (sid, "main"))
            await s.delete(row)
            await s.commit()
        data = await sessions_mod.get_session(sid)
        assert any(b["id"] == "main" for b in data["branches"])
        assert [t["id"] for t in data["turns"]] == [t1["id"]]
    asyncio.run(scenario())


# --- regenerate as a branch ---------------------------------------------------------------- #

def test_regenerate_creates_a_branch_and_keeps_the_original(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "q1")
        await _finish(factory, t1["id"], result="answer one")
        t2 = await _say(factory, sid, "q2")
        await _finish(factory, t2["id"], result="answer two")

        res = await sessions_mod.regenerate_turn(
            t2["id"], RegenerateIn(prompt="q2 edited"))
        new_turn, bid = res["turn"], res["branch_id"]
        assert new_turn["branch_id"] == bid and bid != "main"
        assert new_turn["fork_of_id"] == t2["id"]
        assert new_turn["parent_id"] == t1["id"]
        # seeded with the ancestors' transcript, then the (edited) prompt
        assert "<branch-context>" in new_turn["prompt"]
        assert "answer one" in new_turn["prompt"]
        assert "q2 edited" in new_turn["prompt"]

        async with factory() as s:
            session = await s.get(ChatSession, sid)
            assert session.active_branch_id == bid
        # the visible path is the new branch; main still holds the originals
        data = await sessions_mod.get_session(sid)
        assert [t["id"] for t in data["turns"]] == [t1["id"], new_turn["id"]]
        assert await _path_ids(factory, sid, "main") == [t1["id"], t2["id"]]
        assert len(data["branches"]) == 2
        assert {b["id"] for b in data["branches"] if b["is_active"]} == {bid}
        by_id = {b["id"]: b for b in data["branches"]}
        assert by_id[bid]["first_fork_of_id"] == t2["id"]
        assert by_id["main"]["first_fork_of_id"] is None
        assert by_id[bid]["forked_from_branch_id"] == "main"
        assert by_id[bid]["first_turn_id"] == new_turn["id"]
        assert by_id["main"]["first_turn_id"] == t1["id"]
    asyncio.run(scenario())


def test_regenerating_the_first_turn_needs_no_context_seed(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "only question")
        await _finish(factory, t1["id"], result="only answer")
        res = await sessions_mod.regenerate_turn(t1["id"], RegenerateIn())
        assert res["turn"]["prompt"] == "only question"
        assert res["turn"]["fork_of_id"] == t1["id"]
        assert res["turn"]["parent_id"] is None
    asyncio.run(scenario())


def test_running_turn_cannot_be_regenerated_or_deleted(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "working")     # stays queued
        with pytest.raises(HTTPException) as err:
            await sessions_mod.regenerate_turn(t1["id"], RegenerateIn())
        assert err.value.status_code == 409
        with pytest.raises(HTTPException) as err:
            await sessions_mod.delete_turn(t1["id"])
        assert err.value.status_code == 409
        await _finish(factory, t1["id"])
        res = await sessions_mod.delete_turn(t1["id"])
        assert res["deleted"] == [t1["id"]]
    asyncio.run(scenario())


def test_regenerating_a_seeded_turn_does_not_nest_contexts(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "Hejka")
        await _finish(factory, t1["id"], result="cześć")
        summaries = await sessions_mod.create_session_branch(
            sid, BranchIn(from_turn_id=t1["id"]))
        assert summaries[-1]["is_active"] or any(b["is_active"] for b in summaries)
        seeded = await _say(factory, sid, "Jak się masz?")
        assert seeded["prompt"].count("<branch-context>") == 1
        await _finish(factory, seeded["id"], result="dobrze")
        res = await sessions_mod.regenerate_turn(seeded["id"], RegenerateIn())
        prompt = res["turn"]["prompt"]
        assert prompt.count("<branch-context>") == 1     # the new seed only
        assert prompt.index("<branch-context>") < prompt.index("Jak się masz?")
        assert "cześć" in prompt                          # ancestor's answer seeded
    asyncio.run(scenario())


def test_branch_names_are_unique_within_a_session(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "q1")
        await _finish(factory, t1["id"], result="a1")
        names = []
        for _ in range(2):
            res = await sessions_mod.regenerate_turn(t1["id"], RegenerateIn())
            names.append(res["turn"]["branch_id"])
        summaries = await sessions_mod.list_session_branches(sid)
        by_id = {b["id"]: b for b in summaries}
        assert by_id[names[0]]["name"] == "from #1"
        assert by_id[names[1]]["name"] == "from #1 (2)"
        # a branch-from with a clashing name gets suffixed too
        again = await sessions_mod.create_session_branch(
            sid, BranchIn(from_turn_id=t1["id"], name="from #1"))
        clash = next(b for b in again if b["is_active"])
        assert clash["name"] == "from #1 (3)"
    asyncio.run(scenario())


def test_flow_turns_are_never_branched_or_deleted_here(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "node work")
        await _finish(factory, t1["id"], node_run_id=str(uuid4()))
        for call in (sessions_mod.regenerate_turn(t1["id"], RegenerateIn()),
                     sessions_mod.delete_turn(t1["id"]),
                     sessions_mod.create_session_branch(
                         sid, BranchIn(from_turn_id=t1["id"]))):
            with pytest.raises(HTTPException) as err:
                await call
            assert err.value.status_code == 409
    asyncio.run(scenario())


# --- branch from here + switching ---------------------------------------------------------- #

def test_branch_from_here_continues_with_context_and_switching(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "q1")
        await _finish(factory, t1["id"], result="A1")
        t2 = await _say(factory, sid, "q2")
        await _finish(factory, t2["id"], result="A2")

        summaries = await sessions_mod.create_session_branch(
            sid, BranchIn(from_turn_id=t1["id"], name="alt"))
        bid = next(b["id"] for b in summaries if b["is_active"])
        assert bid != "main"
        assert next(b for b in summaries if b["id"] == bid)["first_fork_of_id"] is None

        t3 = await _say(factory, sid, "continue from q1")
        assert t3["branch_id"] == bid and t3["parent_id"] == t1["id"]
        assert "A1" in t3["prompt"]                     # ancestors seeded
        assert [t["id"] for t in (await sessions_mod.get_session(sid))["turns"]] \
            == [t1["id"], t3["id"]]

        await sessions_mod.activate_session_branch(sid, "main")
        assert [t["id"] for t in (await sessions_mod.get_session(sid))["turns"]] \
            == [t1["id"], t2["id"]]
    asyncio.run(scenario())


# --- deletion -------------------------------------------------------------------------------- #

def test_delete_one_turn_bridges_the_hole_and_cascade_rewinds(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        ids = []
        for i in (1, 2, 3):
            t = await _say(factory, sid, f"q{i}")
            await _finish(factory, t["id"], result=f"a{i}")
            ids.append(t["id"])
        res = await sessions_mod.delete_turn(ids[1])
        assert res["deleted"] == [ids[1]]
        assert await _path_ids(factory, sid) == [ids[0], ids[2]]
        res = await sessions_mod.delete_turn(ids[0], cascade=True)
        assert res["deleted"] == [ids[0], ids[2]]
        assert await _path_ids(factory, sid) == []
    asyncio.run(scenario())


def test_deleting_a_fork_point_keeps_the_branch_alive(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "q1")
        await _finish(factory, t1["id"], result="A1")
        res = await sessions_mod.regenerate_turn(t1["id"], RegenerateIn())
        bid = res["branch_id"]
        await sessions_mod.delete_turn(t1["id"])        # the original goes away
        assert await _path_ids(factory, sid, bid) == [res["turn"]["id"]]
    asyncio.run(scenario())


# --- pins, checkpoints -------------------------------------------------------------------------- #

def test_pin_toggles(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "q")
        row = await sessions_mod.pin_turn(t1["id"], PinIn(pinned=True))
        assert row["pinned"] is True
        row = await sessions_mod.pin_turn(t1["id"], PinIn(pinned=False))
        assert row["pinned"] is False
    asyncio.run(scenario())


def test_checkpoint_turn_and_context_cutoff(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "long task")
        await _finish(factory, t1["id"], result="OLD-CONTEXT-MARKER")
        cp = await sessions_mod.create_checkpoint(sid)
        assert cp["checkpoint"] is True and cp["pinned"] is True
        assert cp["status"] == "queued" and "Summarize" in cp["prompt"]
        await _finish(factory, cp["id"], result="THE-SUMMARY")
        t3 = await _say(factory, sid, "what next")

        path = [await _turn(factory, x) for x in (t1["id"], cp["id"], t3["id"])]
        ctx = context_text(path)
        assert "THE-SUMMARY" in ctx
        assert "OLD-CONTEXT-MARKER" not in ctx
        assert "what next" in ctx
        assert "(checkpoint summary)" in ctx
    asyncio.run(scenario())


def test_clean_prompt_strips_the_draft_catalog():
    assert clean_prompt("hello\n\n<flow-draft>x</flow-draft>") == "hello"
    assert clean_prompt("plain") == "plain"


def test_clean_prompt_strips_nested_branch_contexts():
    nested = ("<branch-context>\n--- turn #2 ---\nuser: Hejka\nagent:\n"
              "--- turn #5 ---\nuser: <branch-context>\n--- turn #2 ---\n"
              "user: Hejka\nagent:\n</branch-context>\nJak się masz?\nagent:\n"
              "</branch-context>\nOK a co tam masz jeszcze?")
    assert clean_prompt(nested) == "OK a co tam masz jeszcze?"
    assert clean_prompt("<branch-context>x</branch-context>\n\nhello") == "hello"


def test_context_text_skips_scaffold_and_empty_answers():
    def t(seq, prompt, result=""):
        return Turn(session_id="s", seq=seq, prompt=prompt, result_text=result,
                    status="succeeded")
    path = [t(1, "<branch-context>only scaffold</branch-context>"),
            t(2, "question", result=""),
            t(3, "next", result="the answer")]
    ctx = context_text(path)
    assert "only scaffold" not in ctx
    assert ctx.count("agent:") == 1 and "the answer" in ctx
    assert "user: question" in ctx


# --- fork into a new session + export ------------------------------------------------------------ #

def test_fork_session_carries_the_context_into_a_new_chat(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "q1")
        await _finish(factory, t1["id"], result="A1")
        t2 = await _say(factory, sid, "q2")
        await _finish(factory, t2["id"], result="A2")

        res = await sessions_mod.fork_session(
            sid, ForkSessionIn(from_turn_id=t2["id"]))
        new_sid = res["session_id"]
        assert new_sid != sid
        async with factory() as s:
            session = await s.get(ChatSession, new_sid)
            assert session.parent_session_id == sid
            seed = await s.get(Turn, res["turn_id"])
            assert seed.seq == 1 and seed.status == "queued"
            assert "A1" in seed.prompt and "A2" in seed.prompt
            assert "<branch-context>" in seed.prompt
        data = await sessions_mod.get_session(new_sid)
        assert [t["id"] for t in data["turns"]] == [res["turn_id"]]
    asyncio.run(scenario())


def test_export_markdown_strips_the_draft_catalog(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))
        t1 = await _say(factory, sid, "hello")
        await _finish(factory, t1["id"], result="the answer",
                      prompt="<branch-context>CTX-SECRET</branch-context>\nhello"
                             "\n\n<flow-draft>CATALOG-SECRET</flow-draft>")
        doc = await sessions_mod.export_session_markdown(sid)
        assert doc["filename"].endswith(".md")
        assert "CATALOG-SECRET" not in doc["content"]
        assert "CTX-SECRET" not in doc["content"]
        assert "<branch-context>" not in doc["content"]
        assert "hello" in doc["content"] and "the answer" in doc["content"]
        assert "## Turn #1" in doc["content"]
    asyncio.run(scenario())


# --- caps["fork"]: the CLI session takes the place of the text seed ----------------------- #

def test_fork_helpers_read_the_engine_caps():
    assert engine_can_fork("claude") and engine_can_fork("codex")
    assert engine_can_fork("opencode")
    assert not engine_can_fork("demo") and not engine_can_fork("no-such-engine")
    assert not engine_can_fork(None)
    assert fork_ref_of(None) is None
    assert fork_ref_of(ChatBranch(session_id="s", branch_id="b",
                                  fork_from_engine_session_id="sess-1")) == "sess-1"
    assert fork_ref_of(ChatBranch(session_id="s", branch_id="b",
                                  fork_from_engine_session_id="sess-1",
                                  engine_session_id="sess-2")) is None


def test_regenerate_forks_the_cli_session_when_the_engine_can(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory, engine="claude"))
        t1 = await _say(factory, sid, "q1")
        await _finish(factory, t1["id"], result="A1")
        t2 = await _say(factory, sid, "q2")
        await _finish(factory, t2["id"], result="A2", engine_session_id="sess-1")

        res = await sessions_mod.regenerate_turn(t2["id"], RegenerateIn(prompt="q2 edited"))
        assert res["turn"]["prompt"] == "q2 edited"      # the CLI already holds the history
        async with factory() as s:
            row = await s.get(ChatBranch, (sid, res["branch_id"]))
            assert row.fork_from_engine_session_id == "sess-1"
            assert row.engine_session_id is None
        data = await sessions_mod.get_session(sid)
        assert next(b for b in data["branches"]
                    if b["id"] == res["branch_id"])["pending_cli_fork"] is True
    asyncio.run(scenario())


def test_an_engine_without_fork_keeps_the_context_seed(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory))     # demo: caps["fork"] = False
        t1 = await _say(factory, sid, "q1")
        await _finish(factory, t1["id"], result="A1")
        t2 = await _say(factory, sid, "q2")
        await _finish(factory, t2["id"], result="A2", engine_session_id="sess-1")

        res = await sessions_mod.regenerate_turn(t2["id"], RegenerateIn(prompt="q2 edited"))
        assert "<branch-context>" in res["turn"]["prompt"] and "A1" in res["turn"]["prompt"]
        async with factory() as s:
            row = await s.get(ChatBranch, (sid, res["branch_id"]))
            assert row.fork_from_engine_session_id is None
        assert not next(b for b in (await sessions_mod.get_session(sid))["branches"]
                        if b["id"] == res["branch_id"])["pending_cli_fork"]
    asyncio.run(scenario())


def test_a_cli_fork_is_armed_only_at_the_leaf_of_its_branch(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory, engine="claude"))
        t1 = await _say(factory, sid, "q1")
        await _finish(factory, t1["id"], result="A1")
        t2 = await _say(factory, sid, "q2")
        await _finish(factory, t2["id"], result="A2", engine_session_id="sess-1")
        t3 = await _say(factory, sid, "q3")
        await _finish(factory, t3["id"], result="A3", engine_session_id="sess-1")

        # Forking the CLI would copy q3 too — use the bounded text seed instead.
        res = await sessions_mod.regenerate_turn(t2["id"], RegenerateIn(prompt="q2 edited"))
        assert "<branch-context>" in res["turn"]["prompt"]
        async with factory() as s:
            assert (await s.get(ChatBranch, (sid, res["branch_id"])))\
                .fork_from_engine_session_id is None
    asyncio.run(scenario())


def test_branch_from_here_arms_the_fork_for_its_first_turn(env):
    factory = env

    async def scenario():
        sid = await _chat(factory, await _agent(factory, engine="claude"))
        t1 = await _say(factory, sid, "q1")
        await _finish(factory, t1["id"], result="A1", engine_session_id="sess-1")
        t2 = await _say(factory, sid, "q2")
        await _finish(factory, t2["id"], result="A2", engine_session_id="sess-1")

        summaries = await sessions_mod.create_session_branch(
            sid, BranchIn(from_turn_id=t2["id"], name="alt"))
        bid = next(b["id"] for b in summaries if b["is_active"])
        assert next(b for b in summaries if b["id"] == bid)["pending_cli_fork"] is True

        t3 = await _say(factory, sid, "continue")
        assert t3["prompt"] == "continue"       # no <branch-context> seed
        async with factory() as s:
            row = await s.get(ChatBranch, (sid, bid))
            assert row.fork_from_engine_session_id == "sess-1"
            assert row.engine_session_id is None
    asyncio.run(scenario())
