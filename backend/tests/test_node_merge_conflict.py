"""Node-level merge-conflict API (the resolver view parked on a node).

A parked node carries `outputs["merge_conflict"]` with `base_root` = the run
worktree (hub). These tests build a real open merge conflict in the hub
(divergent agent branch vs. hub change on the same line) and call the route
handlers directly against a temporary SQLite database, the same way
`test_isolation.py` does.
"""
from __future__ import annotations

import asyncio
import dataclasses
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import flows as flows_mod
from app.api.routes.schemas import MergeCompleteIn, MergeResolveFileIn
from app.db import Base
from app.models import Flow, FlowRun, NodeRun
from app.services import worktrees


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    git("init", "-q", cwd=root)
    git("-c", "user.name=t", "-c", "user.email=t@local", "commit",
        "--allow-empty", "-m", "init", cwd=root)
    (root / "app.py").write_text("print('v1')\n", encoding="utf-8")
    git("add", "-A", cwd=root)
    git("-c", "user.name=t", "-c", "user.email=t@local", "commit", "-m", "base", cwd=root)
    monkeypatch.setattr(worktrees, "settings",
                        dataclasses.replace(worktrees.settings, data_dir=tmp_path))
    return root


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(prepare())
    monkeypatch.setattr(flows_mod, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


def _parked(factory, repo, *, pending: bool = False) -> dict:
    """Open a real conflict in the run worktree and park a node on it."""
    async def scenario() -> dict:
        run_wt = await worktrees.create_worktree(str(repo), "run-1", prefix="flow")
        base = await worktrees.resolve_ref(run_wt.path, "HEAD")
        (Path(run_wt.path) / "app.py").write_text("print('run')\n", encoding="utf-8")
        await worktrees.commit_all(run_wt.path, "hub change")
        agent_wt = await worktrees.create_worktree(
            str(repo), "node-1", base_ref=base, prefix="node",
            branch="node/node-1-1",
            dest=worktrees.settings.worktrees_dir / "node-node-1-1")
        (Path(agent_wt.path) / "app.py").write_text("print('agent')\n", encoding="utf-8")
        await worktrees.commit_all(agent_wt.path, "agent change")
        with pytest.raises(worktrees.MergeConflict) as exc:
            await worktrees.merge_into_worktree(
                run_wt.path, agent_wt.branch, "integrate", keep_conflict=True)
        assert exc.value.files == ["app.py"]
        assert await worktrees.merge_in_progress(run_wt.path)

        async with factory() as db:
            flow = Flow(name="colored tags")
            db.add(flow)
            await db.flush()
            run = FlowRun(flow_id=flow.id, context={"base_root": str(repo)})
            db.add(run)
            await db.flush()
            node = NodeRun(
                flow_run_id=run.id, node_key="impl", status="waiting",
                outputs={"merge_conflict": {
                    "agent_path": agent_wt.path,
                    "agent_branch": agent_wt.branch,
                    "base_root": run_wt.path,
                    "files": ["app.py"],
                    "pending_merge": pending,
                    "node_key": "impl",
                }})
            db.add(node)
            await db.commit()
            return {"flow_run_id": run.id, "node_run_id": node.id,
                    "run_wt": run_wt.path, "run_branch": run_wt.branch,
                    "agent_path": agent_wt.path, "agent_branch": agent_wt.branch}

    return asyncio.run(scenario())


def _read_node(factory, node_run_id: str) -> NodeRun:
    async def read():
        async with factory() as db:
            row = await db.get(NodeRun, node_run_id)
            await db.refresh(row)
            return row
    return asyncio.run(read())


def _quiet_side_effects(monkeypatch):
    """complete/abort publish on the bus and retry other parked nodes."""
    published = []
    retried = []

    class FakeBus:
        async def publish(self, channel, payload):
            published.append((channel, payload))

    class FakeSupervisor:
        async def retry_pending_integrations(self, flow_run_id):
            retried.append(flow_run_id)

    monkeypatch.setattr(flows_mod, "bus", FakeBus())
    monkeypatch.setattr(flows_mod, "supervisor", FakeSupervisor())
    return published, retried


def test_get_node_merge_conflict_reports_branch_target_and_files(temp_db, repo):
    parked = _parked(temp_db, repo)

    state = asyncio.run(flows_mod.get_node_merge_conflict(
        parked["flow_run_id"], parked["node_run_id"]))

    assert state["branch"] == "node/node-1-1"
    assert state["target"] == parked["run_branch"]
    assert state["files"] == ["app.py"]
    versions = {v["path"]: v for v in state["versions"]}
    assert versions["app.py"]["base"] == "print('v1')\n"
    assert versions["app.py"]["ours"] == "print('run')\n"
    assert versions["app.py"]["theirs"] == "print('agent')\n"


def test_get_node_merge_conflict_diff(temp_db, repo):
    parked = _parked(temp_db, repo)

    data = asyncio.run(flows_mod.get_node_merge_conflict_file_diff(
        parked["flow_run_id"], parked["node_run_id"], "app.py"))

    assert data["status"] == "conflict"
    assert data["ours"] == "print('run')\n"
    assert data["theirs"] == "print('agent')\n"


def test_get_node_merge_conflict_without_marker_is_404(temp_db, repo):
    async def make() -> tuple[str, str]:
        async with temp_db() as db:
            flow = Flow(name="plain")
            db.add(flow)
            await db.flush()
            run = FlowRun(flow_id=flow.id)
            db.add(run)
            await db.flush()
            node = NodeRun(flow_run_id=run.id, node_key="impl", status="waiting")
            db.add(node)
            await db.commit()
            return run.id, node.id

    flow_run_id, node_run_id = asyncio.run(make())

    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_mod.get_node_merge_conflict(flow_run_id, node_run_id))
    assert exc.value.status_code == 404


def test_get_node_merge_conflict_with_wrong_run_is_404(temp_db, repo):
    parked = _parked(temp_db, repo)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_mod.get_node_merge_conflict(
            "00000000-0000-0000-0000-000000000000", parked["node_run_id"]))
    assert exc.value.status_code == 404


def test_get_node_merge_conflict_unknown_node_is_404(temp_db, repo):
    parked = _parked(temp_db, repo)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_mod.get_node_merge_conflict(
            parked["flow_run_id"], "00000000-0000-0000-0000-000000000000"))
    assert exc.value.status_code == 404


def test_get_node_merge_conflict_pending_merge_is_409(temp_db, repo):
    parked = _parked(temp_db, repo, pending=True)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_mod.get_node_merge_conflict(
            parked["flow_run_id"], parked["node_run_id"]))
    assert exc.value.status_code == 409


def test_resolve_file_then_complete_succeeds_and_removes_worktree(
        temp_db, repo, monkeypatch):
    parked = _parked(temp_db, repo)
    published, retried = _quiet_side_effects(monkeypatch)

    remaining = asyncio.run(flows_mod.resolve_node_merge_conflict_file(
        parked["flow_run_id"], parked["node_run_id"],
        MergeResolveFileIn(path="app.py", content="print('merged')\n")))
    assert remaining == {"remaining": []}

    result = asyncio.run(flows_mod.complete_node_merge_conflict(
        parked["flow_run_id"], parked["node_run_id"],
        MergeCompleteIn(message="resolved by hand")))
    assert result["ok"] is True

    row = _read_node(temp_db, parked["node_run_id"])
    assert row.status == "succeeded"
    assert row.finished_at is not None
    assert "merge_conflict" not in (row.outputs or {})
    assert not Path(parked["agent_path"]).exists()
    assert (Path(parked["run_wt"]) / "app.py").read_text(encoding="utf-8") == \
        "print('merged')\n"
    assert asyncio.run(worktrees.merge_in_progress(parked["run_wt"])) is False
    # The branch stays: a re-follow of this node can still find its commit.
    assert asyncio.run(worktrees.resolve_ref(str(repo), f"refs/heads/{parked['agent_branch']}"))
    assert retried == [parked["flow_run_id"]]
    assert published and published[-1][1]["kind"] == "node.finished"


def test_abort_fails_node_and_cleans_the_merge(temp_db, repo, monkeypatch):
    parked = _parked(temp_db, repo)
    _quiet_side_effects(monkeypatch)

    result = asyncio.run(flows_mod.abort_node_merge_conflict(
        parked["flow_run_id"], parked["node_run_id"]))
    assert result == {"ok": True}

    row = _read_node(temp_db, parked["node_run_id"])
    assert row.status == "failed"
    assert row.error == "merge aborted by user"
    assert "merge_conflict" not in (row.outputs or {})
    assert asyncio.run(worktrees.merge_in_progress(parked["run_wt"])) is False
    assert (Path(parked["run_wt"]) / "app.py").read_text(encoding="utf-8") == \
        "print('run')\n"
