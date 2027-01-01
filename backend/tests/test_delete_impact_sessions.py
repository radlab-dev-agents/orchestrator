"""Delete-impact and opt-in purge for session / turn deletes."""
from __future__ import annotations

import asyncio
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
from app.api.routes import sessions as sessions_mod
from app.api.routes.schemas import BulkDeleteIn
from app.config import settings
from app.db import Base
from app.models import Agent, Artifact, ChatSession, Turn
from app.services import worktrees


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'di.db'}",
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
    asyncio.run(prepare())

    async def publish(*_args, **_kwargs):
        return None

    monkeypatch.setattr(sessions_mod, "session_scope", scope)
    monkeypatch.setattr(realtime.bus, "publish", publish)
    previous = settings.data_dir
    object.__setattr__(settings, "data_dir", tmp_path / "data")
    for name in ("logs", "artifacts", "uploads", "worktrees"):
        (tmp_path / "data" / name).mkdir(parents=True, exist_ok=True)
    yield factory
    object.__setattr__(settings, "data_dir", previous)
    asyncio.run(engine.dispose())


def make_repo(tmp_path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git("init", "-q", cwd=repo)
    git("-c", "user.name=t", "-c", "user.email=t@local", "commit",
        "--allow-empty", "-m", "init", cwd=repo)
    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("-c", "user.name=t", "-c", "user.email=t@local", "commit", "-m", "base", cwd=repo)
    return repo


async def _chat_with_turn(factory, repo, *, run_id, seq=1, branch_id="main"):
    wt = await worktrees.create_worktree(str(repo), run_id)
    log = settings.logs_dir / f"{run_id}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("{}\n", encoding="utf-8")
    patch = settings.artifacts_dir / f"{run_id}.patch"
    patch.parent.mkdir(parents=True, exist_ok=True)
    patch.write_text("patch\n", encoding="utf-8")
    async with factory() as s:
        agent = Agent(name="A", slug=f"a-{run_id}", engine="demo",
                      working_dir=str(repo), isolate_worktree=True)
        s.add(agent)
        await s.flush()
        chat = ChatSession(agent_id=agent.id, isolate_worktree=True)
        s.add(chat)
        await s.flush()
        turn = Turn(session_id=chat.id, seq=seq, prompt="task", status="succeeded",
                    branch_id=branch_id, worktree_path=wt.path,
                    worktree_branch=wt.branch, log_path=str(log),
                    diff_patch_path=str(patch), output={"base_root": str(repo)})
        s.add(turn)
        await s.flush()
        s.add(Artifact(turn_id=turn.id, kind="extract", path=str(patch), meta={}))
        await s.commit()
        return chat.id, turn.id, wt, log, patch


def _branch_exists(repo, name) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", f"refs/heads/{name}"],
                          cwd=repo, capture_output=True).returncode == 0


def test_session_delete_impact_reports_turn_artefacts(db, tmp_path):
    repo = make_repo(tmp_path)

    async def scenario():
        chat_id, turn_id, wt, log, patch = await _chat_with_turn(db, repo, run_id="imp-1")
        impact = await sessions_mod.session_delete_impact(chat_id)
        return impact, chat_id, turn_id, wt, log, patch

    impact, chat_id, turn_id, wt, log, patch = asyncio.run(scenario())
    assert impact["session_ids"] == [chat_id] and impact["turn_ids"] == [turn_id]
    assert [w["path"] for w in impact["worktrees"]] == [wt.path]
    assert [b["name"] for b in impact["branches"]] == [wt.branch]
    assert impact["branches"][0]["deletable"] is True
    assert {f["path"] for f in impact["files"]} == {str(log), str(patch)}
    assert Path(wt.path).is_dir()  # impact is read-only

    with pytest.raises(HTTPException) as exc:
        asyncio.run(sessions_mod.session_delete_impact("nope"))
    assert exc.value.status_code == 404


def test_bulk_delete_impact_merges_sessions_and_skips_missing(db, tmp_path):
    repo = make_repo(tmp_path)

    async def scenario():
        first = await _chat_with_turn(db, repo, run_id="bulk-1")
        second = await _chat_with_turn(db, repo, run_id="bulk-2")
        return await sessions_mod.bulk_delete_impact(
            BulkDeleteIn(ids=[first[0], second[0], "already-gone"])), first, second

    impact, first, second = asyncio.run(scenario())
    assert impact["session_ids"] == [first[0], second[0]]
    assert {w["path"] for w in impact["worktrees"]} == {first[2].path, second[2].path}
    assert {b["name"] for b in impact["branches"]} == {first[2].branch, second[2].branch}


def test_delete_session_without_purge_keeps_artefacts(db, tmp_path):
    repo = make_repo(tmp_path)

    async def scenario():
        chat_id, _tid, wt, log, patch = await _chat_with_turn(db, repo, run_id="keep-1")
        result = await sessions_mod.delete_session(chat_id)
        return result, wt, log, patch

    result, wt, log, patch = asyncio.run(scenario())
    assert result == {"ok": True}
    assert Path(wt.path).is_dir() and _branch_exists(repo, wt.branch)
    assert log.exists() and patch.exists()


def test_delete_session_with_purge_removes_artefacts(db, tmp_path):
    repo = make_repo(tmp_path)

    async def scenario():
        chat_id, _tid, wt, log, patch = await _chat_with_turn(db, repo, run_id="purge-1")
        result = await sessions_mod.delete_session(chat_id, purge=True)
        return result, wt, log, patch

    result, wt, log, patch = asyncio.run(scenario())
    assert result["ok"] is True
    assert result["purge"]["removed_worktrees"] == [wt.path]
    assert result["purge"]["removed_branches"] == [wt.branch]
    assert set(result["purge"]["removed_files"]) == {str(log), str(patch)}
    assert not Path(wt.path).exists() and not _branch_exists(repo, wt.branch)
    assert not log.exists() and not patch.exists()


def test_bulk_delete_purge_flag_and_delete_sessions_helper(db, tmp_path):
    repo = make_repo(tmp_path)

    async def scenario():
        kept = await _chat_with_turn(db, repo, run_id="bulk-keep")
        purged = await _chat_with_turn(db, repo, run_id="bulk-purge")
        result = await sessions_mod.bulk_delete_sessions(
            BulkDeleteIn(ids=[purged[0]], purge=True))
        count = await sessions_mod._delete_sessions([kept[0]], purge=True)
        return result, count, purged, kept

    result, count, purged, kept = asyncio.run(scenario())
    assert result["deleted"] == 1 and count == 1
    assert not Path(purged[2].path).exists() and not purged[3].exists()
    assert not Path(kept[2].path).exists() and not kept[3].exists()


def test_delete_turn_purge_and_cascade(db, tmp_path):
    repo = make_repo(tmp_path)

    async def scenario():
        chat_id, first_id, wt, log, patch = await _chat_with_turn(
            db, repo, run_id="turn-1")
        async with db() as s:
            s.add(Turn(session_id=chat_id, seq=2, prompt="later", status="succeeded",
                       branch_id="main"))
            await s.commit()
            second_id = (await s.execute(
                sa.select(Turn.id).where(Turn.seq == 2))).scalar_one()
        # No purge first: the artefact survives a plain turn delete.
        result = await sessions_mod.delete_turn(second_id)
        return result, first_id, wt, log, patch

    result, first_id, wt, log, patch = asyncio.run(scenario())
    assert result == {"deleted": [result["deleted"][0]]}
    assert Path(wt.path).is_dir()

    async def purge_scenario():
        return await sessions_mod.delete_turn(first_id, purge=True)

    result = asyncio.run(purge_scenario())
    assert result["deleted"] == [first_id]
    assert result["purge"]["removed_worktrees"] == [wt.path]
    assert result["purge"]["removed_branches"] == [wt.branch]
    assert not Path(wt.path).exists() and not log.exists() and not patch.exists()


def test_delete_turn_cascade_purge_removes_later_turns(db, tmp_path):
    repo = make_repo(tmp_path)

    async def scenario():
        chat_id, first_id, wt, log, _patch = await _chat_with_turn(
            db, repo, run_id="casc-1")
        async with db() as s:
            s.add(Turn(session_id=chat_id, seq=2, prompt="later", status="succeeded",
                       branch_id="main"))
            await s.commit()
        result = await sessions_mod.delete_turn(first_id, cascade=True, purge=True)
        async with db() as s:
            remaining = list((await s.execute(sa.select(Turn))).scalars().all())
        return result, remaining, wt, log

    result, remaining, wt, log = asyncio.run(scenario())
    assert len(result["deleted"]) == 2 and remaining == []
    assert not Path(wt.path).exists() and not log.exists()
