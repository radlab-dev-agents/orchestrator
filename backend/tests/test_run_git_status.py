"""Run git status — the automatic `git_status` of a flow run's worktree.

`not-merged` by default (runs without a worktree, in-flight runs, nothing to
merge); `ready-to-merge` once a succeeded run's worktree still holds an
unmerged diff; `merged` / `merge-conflict` from the merge endpoints and the
engine's auto-merge. Never set by hand. Route coroutines and `FlowSupervisor`
are called directly, with the same `session_scope` fixture shape as
test_run_mark_status.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import flows as flows_routes
from app.api.routes.schemas import RunGitStatusIn
from app.db import Base
from app.flows import engine as engine_mod
from app.models import Flow, FlowRun
from app.services import worktrees


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'git.db'}")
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
    monkeypatch.setattr(flows_routes, "session_scope", scope)
    monkeypatch.setattr(engine_mod, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


async def _seed_run(factory, context=None, git_status=None, status="succeeded"):
    async with factory() as session:
        flow = Flow(name="Demo", graph={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()
        run = FlowRun(flow_id=flow.id, status=status, context=context or {})
        if git_status is not None:
            run.git_status = git_status
        session.add(run)
        await session.flush()
        run_id = run.id
        await session.commit()
        return run_id


async def _stored(factory, run_id):
    async with factory() as session:
        run = await session.get(FlowRun, run_id)
        return run.git_status, dict(run.context or {})


def _mergeable_context():
    # No worktree_path: merge_flow_run skips commit_all and only calls
    # merge_branch (faked in the tests).
    return {"worktree_branch": "orch/run-1", "base_root": "/repo"}


# --------------------------------------------------------------------------- #
#  Default and legacy values
# --------------------------------------------------------------------------- #
def test_new_run_defaults_to_not_merged(db):
    run_id = asyncio.run(_seed_run(db))

    rows = asyncio.run(flows_routes.list_flow_runs(flow_id=None, limit=10))
    assert [r["id"] for r in rows] == [run_id]
    assert rows[0]["git_status"] == "not-merged"


def test_legacy_runs_without_git_status_read_as_not_merged(db):
    async def scenario():
        async with db() as session:
            flow = Flow(name="Old", graph={"nodes": [], "edges": []})
            session.add(flow)
            await session.flush()
            legacy = FlowRun(flow_id=flow.id, status="succeeded", git_status=None)
            weird = FlowRun(flow_id=flow.id, status="succeeded", git_status="weird")
            session.add_all([legacy, weird])
            await session.commit()
    asyncio.run(scenario())

    rows = asyncio.run(flows_routes.list_flow_runs(flow_id=None, limit=10))
    assert len(rows) == 2
    assert all(r["git_status"] == "not-merged" for r in rows)


# --------------------------------------------------------------------------- #
#  Manual git-status change (the tag menu in the list / run detail)
# --------------------------------------------------------------------------- #
def test_git_status_can_be_set_by_hand(db):
    run_id = asyncio.run(_seed_run(db))

    row = asyncio.run(flows_routes.set_run_git_status(
        run_id, RunGitStatusIn(git_status="ready-to-merge")))
    assert row["git_status"] == "ready-to-merge"

    # Stored, not view state: a fresh read sees it.
    rows = asyncio.run(flows_routes.list_flow_runs(flow_id=None, limit=10))
    assert rows[0]["git_status"] == "ready-to-merge"


def test_unknown_git_status_is_rejected(db):
    run_id = asyncio.run(_seed_run(db, git_status="merged"))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_routes.set_run_git_status(
            run_id, RunGitStatusIn(git_status="bogus")))
    assert exc.value.status_code == 400

    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_routes.set_run_git_status("missing", RunGitStatusIn(git_status="merged")))
    assert exc.value.status_code == 404

    git_status, _ = asyncio.run(_stored(db, run_id))
    assert git_status == "merged"     # the rejected writes changed nothing


# --------------------------------------------------------------------------- #
#  Manual merge
# --------------------------------------------------------------------------- #
def test_manual_merge_marks_the_run_merged(db, monkeypatch):
    run_id = asyncio.run(_seed_run(db, context=_mergeable_context()))

    async def fake_merge_branch(*args, **kwargs):
        return "merged ok"
    monkeypatch.setattr(flows_routes.worktrees, "merge_branch", fake_merge_branch)
    monkeypatch.setattr(flows_routes.worktrees, "locate",
                        lambda ctx, root="": asyncio.sleep(0, result=("/repo", "")))
    monkeypatch.setattr(flows_routes.helper, "get_settings",
                        lambda db: asyncio.sleep(0, result={}))

    result = asyncio.run(flows_routes.merge_flow_run(run_id, None))
    assert result["ok"] is True
    git_status, context = asyncio.run(_stored(db, run_id))
    assert git_status == "merged"
    assert context["merged"] is True


def test_manual_merge_conflict_marks_the_run(db, monkeypatch):
    run_id = asyncio.run(_seed_run(db, context=_mergeable_context()))

    async def fake_merge_branch(*args, **kwargs):
        raise worktrees.MergeConflict("conflicts", ["a.txt"])
    monkeypatch.setattr(flows_routes.worktrees, "merge_branch", fake_merge_branch)
    monkeypatch.setattr(flows_routes.worktrees, "locate",
                        lambda ctx, root="": asyncio.sleep(0, result=("/repo", "")))
    monkeypatch.setattr(flows_routes.helper, "get_settings",
                        lambda db: asyncio.sleep(0, result={}))

    result = asyncio.run(flows_routes.merge_flow_run(run_id, None))
    assert result["conflict"] is True
    git_status, _ = asyncio.run(_stored(db, run_id))
    assert git_status == "merge-conflict"


def test_resolving_a_conflict_marks_the_run_merged(db, monkeypatch):
    context = {**_mergeable_context(), "merge_conflict": {
        "target": "main", "branch": "orch/run-1", "base_root": "/repo",
        "worktree_path": None, "files": ["a.txt"]}}
    run_id = asyncio.run(_seed_run(db, context=context, git_status="merge-conflict"))

    async def fake_complete(base_root, message):
        return "resolved"
    monkeypatch.setattr(flows_routes.merge_conflict, "complete_merge", fake_complete)

    result = asyncio.run(flows_routes.complete_merge_conflict(run_id, None))
    assert result["ok"] is True
    git_status, _ = asyncio.run(_stored(db, run_id))
    assert git_status == "merged"


def test_aborting_a_conflict_returns_to_ready_to_merge(db, monkeypatch):
    context = {**_mergeable_context(), "merge_conflict": {
        "target": "main", "branch": "orch/run-1", "base_root": "/repo",
        "worktree_path": None, "files": ["a.txt"]}}
    run_id = asyncio.run(_seed_run(db, context=context, git_status="merge-conflict"))

    async def fake_abort(base_root):
        return None
    monkeypatch.setattr(flows_routes.merge_conflict, "abort_merge", fake_abort)

    result = asyncio.run(flows_routes.abort_merge_conflict(run_id))
    assert result["ok"] is True
    git_status, _ = asyncio.run(_stored(db, run_id))
    assert git_status == "ready-to-merge"


# --------------------------------------------------------------------------- #
#  Auto-merge (the engine)
# --------------------------------------------------------------------------- #
def test_auto_merge_marks_the_run_merged(db, monkeypatch, tmp_path):
    context = {"worktree_path": str(tmp_path), "worktree_branch": "orch/run-1",
               "base_root": "/repo", "target_branch": "main", "base_commit": "abc"}
    run_id = asyncio.run(_seed_run(db, context=context, git_status="ready-to-merge"))

    async def fake_resolve_ref(repo, ref):
        return "abc"                       # target tip unmoved since the fork
    async def fake_merge_branch(*args, **kwargs):
        return "merged ok"
    async def fake_commit_all(*args, **kwargs):
        return "abc"                       # `tmp_path` is no repository
    monkeypatch.setattr(engine_mod.worktrees, "commit_all", fake_commit_all)
    monkeypatch.setattr(engine_mod.worktrees, "resolve_ref", fake_resolve_ref)
    monkeypatch.setattr(engine_mod.worktrees, "merge_branch", fake_merge_branch)

    asyncio.run(engine_mod.FlowSupervisor()._auto_merge(run_id, context))
    git_status, stored = asyncio.run(_stored(db, run_id))
    assert git_status == "merged"
    assert stored["merged"] is True


def test_auto_merge_refusal_keeps_the_run_ready_to_merge(db, monkeypatch, tmp_path):
    context = {"worktree_path": str(tmp_path), "worktree_branch": "orch/run-1",
               "base_root": "/repo", "target_branch": "main", "base_commit": "abc"}
    run_id = asyncio.run(_seed_run(db, context=context, git_status="ready-to-merge"))

    async def fake_resolve_ref(repo, ref):
        return "moved"                     # target tip moved since the fork
    monkeypatch.setattr(engine_mod.worktrees, "resolve_ref", fake_resolve_ref)

    asyncio.run(engine_mod.FlowSupervisor()._auto_merge(run_id, context))
    git_status, stored = asyncio.run(_stored(db, run_id))
    assert git_status == "ready-to-merge"
    assert "moved" in stored["merge_error"]
