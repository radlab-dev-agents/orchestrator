"""A turn of a chat finds what the agent did a turn earlier, in the same folder."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from app import db as db_mod
from app.api.routes import sessions as sessions_mod
from app.api.routes.schemas import BranchIn, ForkSessionIn, RegenerateIn, SessionIn, TurnIn
from app.models import ChatSession, Turn
from app_harness import app_env_fixture, make_agent, run_app  # noqa: F401
from test_step_handover import project_fixture, sh  # noqa: F401

pytestmark = pytest.mark.usefixtures("project")


async def finished(turn_id: str) -> Turn:
    async with asyncio.timeout(30):
        while True:
            async with db_mod.session_scope() as s:
                turn = await s.get(Turn, turn_id)
                if turn.status in ("succeeded", "failed", "cancelled", "timeout"):
                    return turn
            await asyncio.sleep(0.03)


async def chat(app_env) -> str:
    agent = await make_agent(app_env, "Ann", isolate_worktree=True)
    async with db_mod.session_scope() as s:
        project = (await s.get(sessions_mod.Agent, agent)).project_id
    return (await sessions_mod.create_session(SessionIn(
        agent_id=agent, project_id=project, title="t", isolate_worktree=True)))["id"]


async def say(session_id: str, prompt: str) -> Turn:
    row = await sessions_mod.create_turn(session_id, TurnIn(prompt=prompt))
    return await finished(row["id"])


def read(turn: Turn, name: str) -> str:
    return (Path(turn.worktree_path) / name).read_text()


def test_the_next_turn_goes_on_where_the_last_one_ended(app_env, project, monkeypatch):
    async def scenario(_queue, _supervisor):
        session = await chat(app_env)
        first = await say(session, "DO: echo plan > plan.md")
        second = await say(session, "DO: cat plan.md > seen.txt")
        assert (second.worktree_path, second.worktree_branch) == (
            first.worktree_path, first.worktree_branch)
        assert read(second, "seen.txt") == "plan\n"
        # each turn still shows its own changes only
        assert "plan.md" in first.diff_stat and "seen.txt" not in first.diff_stat
        assert "seen.txt" in second.diff_stat and "plan.md" not in second.diff_stat
        merged = await sessions_mod.merge_turn(second.id)
        assert merged["ok"] and (project / "plan.md").exists() and (project / "seen.txt").exists()
        # all of it is in the project now: the copy takes what came there since
        sh("echo user > user.txt && git add -A && git commit -qm user", project)
        third = await say(session, "DO: cat user.txt plan.md > both.txt")
        assert read(third, "both.txt") == "user\nplan\n"
        assert "both.txt" in third.diff_stat and "user.txt" not in third.diff_stat
    run_app(monkeypatch, scenario)


def test_a_turn_that_failed_passes_its_work_on_too(app_env, monkeypatch):
    async def scenario(queue, _supervisor):
        session = await chat(app_env)
        row = await sessions_mod.create_turn(session, TurnIn(
            prompt="DO: echo half > half.txt; kill -9 $PPID"))
        first = await finished(row["id"])
        assert first.status == "failed"
        assert read(await say(session, "DO: cat half.txt > seen.txt"), "seen.txt") == "half\n"
    run_app(monkeypatch, scenario)


def test_a_branch_of_the_chat_starts_from_the_turn_it_leaves(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        session = await chat(app_env)
        first = await say(session, "DO: echo one > log.txt")
        second = await say(session, "DO: echo two >> log.txt")
        await sessions_mod.create_session_branch(session, BranchIn(from_turn_id=first.id))
        other = await say(session, "DO: echo other >> log.txt")
        assert other.worktree_path != first.worktree_path
        assert read(other, "log.txt") == "one\nother\n"
        assert read(second, "log.txt") == "one\ntwo\n"
        # the same question again: without the first answer to it
        again = await sessions_mod.regenerate_turn(second.id, RegenerateIn(prompt="DO: echo 2 >> log.txt"))
        assert read(await finished(again["turn"]["id"]), "log.txt") == "one\n2\n"
        # from the last turn, whose work nobody has committed yet
        fork = await sessions_mod.fork_session(session, ForkSessionIn(from_turn_id=second.id))
        seed = await finished(fork["turn_id"])
        assert seed.worktree_path != second.worktree_path
        assert read(seed, "log.txt") == "one\ntwo\n"
    run_app(monkeypatch, scenario)


def test_work_that_cannot_be_committed_is_not_lost(app_env, project, monkeypatch):
    async def scenario(_queue, _supervisor):
        session = await chat(app_env)
        first = await say(session, "DO: echo one > log.txt")
        hook = project / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\necho no way >&2\nexit 1\n")
        hook.chmod(0o755)
        fork = await sessions_mod.fork_session(session, ForkSessionIn(from_turn_id=first.id))
        seed = await finished(fork["turn_id"])
        assert seed.status == "failed" and "no way" in seed.error
        # the chat itself just goes on in the folder
        assert read(await say(session, "DO: echo two >> log.txt"), "log.txt") == "one\ntwo\n"
    run_app(monkeypatch, scenario)


def test_deleting_the_last_turn_keeps_the_copy_the_others_use(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        session = await chat(app_env)
        first = await say(session, "DO: echo one > log.txt")
        second = await say(session, "DO: echo two >> log.txt")
        report = (await sessions_mod.delete_turn(second.id, purge=True))["purge"]
        assert not report["removed_worktrees"] and not report["removed_branches"]
        assert read(first, "log.txt") == "one\ntwo\n"
        await sessions_mod.delete_session(session, purge=True)
        assert not Path(first.worktree_path).exists()
    run_app(monkeypatch, scenario)


def test_a_chat_on_the_project_folder_gets_no_copy(app_env, project, monkeypatch):
    async def scenario(_queue, _supervisor):
        session = await chat(app_env)
        async with db_mod.session_scope() as s:
            (await s.get(ChatSession, session)).isolate_worktree = False
        turn = await say(session, "DO: echo two > app.py")
        assert turn.worktree_path is None and (project / "app.py").read_text() == "two\n"
    run_app(monkeypatch, scenario)
