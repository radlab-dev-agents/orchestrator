"""_integrate_agent: commit-before-ancestor, cleanup on success, conflict park."""
from __future__ import annotations

import asyncio
import dataclasses
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.flows.engine import FlowSupervisor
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


async def _agent_worktree(repo, run_wt, name, change, base=None):
    if base is None:
        base = await worktrees.resolve_ref(run_wt, "HEAD")
    wt = await worktrees.create_worktree(
        str(repo), name, base_ref=base, prefix="node",
        branch=f"node/{name}-1",
        dest=worktrees.settings.worktrees_dir / f"node-{name}-1")
    if change:
        (Path(wt.path) / "app.py").write_text(change, encoding="utf-8")
    return wt


def test_integrate_commits_uncommitted_changes_and_removes_worktree(repo):
    async def scenario():
        sup = FlowSupervisor()
        run_wt = await worktrees.create_worktree(str(repo), "run-1", prefix="flow")
        agent = await _agent_worktree(repo, run_wt.path, "node-1", "print('agent')\n")
        # Agent never committed: the old ancestor-first check would skip this.
        status, error, files = await sup._integrate_agent(
            "run-12345678", "impl", agent.path, agent.branch, run_wt.path, str(repo))
        return (status, error, files, Path(agent.path).exists(),
                (Path(run_wt.path) / "app.py").read_text(encoding="utf-8"),
                await worktrees.resolve_ref(str(repo), f"refs/heads/{agent.branch}"))

    status, error, files, wt_exists, content, branch_tip = asyncio.run(scenario())
    assert (status, error, files) == ("ok", "", [])
    assert not wt_exists  # worktree removed on success
    assert content == "print('agent')\n"
    assert branch_tip  # branch kept so a re-follow can verify ancestry


def test_integrate_conflict_keeps_worktree_and_second_node_is_pending(repo):
    async def scenario():
        sup = FlowSupervisor()
        run_wt = await worktrees.create_worktree(str(repo), "run-2", prefix="flow")
        # Agent forks from the base BEFORE the hub change, so merging conflicts.
        base = await worktrees.resolve_ref(run_wt.path, "HEAD")
        (Path(run_wt.path) / "app.py").write_text("print('run')\n", encoding="utf-8")
        await worktrees.commit_all(run_wt.path, "run change")
        first = await _agent_worktree(repo, run_wt.path, "node-2", "print('agent')\n", base=base)
        status, _error, files = await sup._integrate_agent(
            "run-87654321", "impl", first.path, first.branch, run_wt.path, str(repo))
        second = await _agent_worktree(repo, run_wt.path, "node-3", "print('other')\n")
        status2, _error2, _files2 = await sup._integrate_agent(
            "run-87654321", "impl2", second.path, second.branch, run_wt.path, str(repo))
        return (status, files, Path(first.path).exists(),
                await worktrees.merge_in_progress(run_wt.path),
                status2, Path(second.path).exists())

    status, files, first_kept, in_progress, status2, second_kept = asyncio.run(scenario())
    assert status == "conflict" and files == ["app.py"]
    assert first_kept and in_progress
    assert status2 == "pending" and second_kept


def test_integrate_missing_worktree_after_success_is_ok(repo):
    async def scenario():
        sup = FlowSupervisor()
        run_wt = await worktrees.create_worktree(str(repo), "run-3", prefix="flow")
        agent = await _agent_worktree(repo, run_wt.path, "node-4", "print('agent')\n")
        await sup._integrate_agent("run-11111111", "impl", agent.path,
                                   agent.branch, run_wt.path, str(repo))
        # Re-follow after the worktree was removed: ancestor check rescues it.
        return await sup._integrate_agent("run-11111111", "impl", agent.path,
                                          agent.branch, run_wt.path, str(repo))

    assert asyncio.run(scenario()) == ("ok", "", [])


def test_integrate_missing_worktree_not_integrated_is_error(repo):
    async def scenario():
        sup = FlowSupervisor()
        run_wt = await worktrees.create_worktree(str(repo), "run-4", prefix="flow")
        return await sup._integrate_agent(
            "run-22222222", "impl", "/nonexistent/node-wt", "node/ghost-1",
            run_wt.path, str(repo))

    status, error, files = asyncio.run(scenario())
    assert status == "error" and "missing" in error and files == []
