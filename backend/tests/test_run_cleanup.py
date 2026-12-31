"""Tests for the shared run-cleanup helper on a tmp git repo."""
from __future__ import annotations

import asyncio
import dataclasses
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import run_cleanup, worktrees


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
    patched = dataclasses.replace(worktrees.settings, data_dir=tmp_path)
    monkeypatch.setattr(worktrees, "settings", patched)
    monkeypatch.setattr(run_cleanup, "settings", patched)
    return root


def _branch_exists(repo: Path, name: str) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", f"refs/heads/{name}"],
                          cwd=repo, capture_output=True).returncode == 0


def test_impact_collects_context_turns_duel_and_conflict(repo, tmp_path):
    async def scenario():
        run_wt = await worktrees.create_worktree(str(repo), "run-1", prefix="flow")
        node_wt = await worktrees.create_worktree(
            str(repo), "node-1", prefix="node", branch="node/node-1-1",
            dest=worktrees.settings.worktrees_dir / "node-node1-1")
        turn_wt = await worktrees.create_worktree(str(repo), "turn-1")
        patch = worktrees.settings.artifacts_dir / "flow-1.patch"
        patch.parent.mkdir(parents=True, exist_ok=True)
        patch.write_text("patch\n", encoding="utf-8")
        log = worktrees.settings.logs_dir / "turn-1.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("{}\n", encoding="utf-8")
        return run_wt, node_wt, turn_wt, patch, log

    run_wt, node_wt, turn_wt, patch, log = asyncio.run(scenario())
    flow_run = {"id": "fr-1", "status": "succeeded", "context": {
        "worktree_path": run_wt.path, "worktree_branch": run_wt.branch,
        "base_root": str(repo), "diff_patch_path": str(patch),
        "merge_conflict": {"target": "main", "branch": run_wt.branch,
                           "base_root": str(repo), "worktree_path": run_wt.path,
                           "files": ["app.py"]}}}
    node_run = {"id": "nr-1", "outputs": {
        "duel": {"base": "HEAD", "entries": [
            {"path": node_wt.path, "branch": node_wt.branch, "status": "succeeded"}]},
        "merge_conflict": {"agent_path": turn_wt.path,
                           "agent_branch": turn_wt.branch,
                           "base_root": run_wt.path, "files": ["app.py"]}}}
    turn = {"id": "t-1", "worktree_path": turn_wt.path,
            "worktree_branch": turn_wt.branch,
            "diff_patch_path": str(patch), "log_path": str(log),
            "output": {"base_root": str(repo)}}

    impact = run_cleanup.collect_delete_impact(
        flow_run=flow_run, node_runs=[node_run], turns=[turn])
    paths = {w["path"] for w in impact["worktrees"]}
    assert paths == {run_wt.path, node_wt.path, turn_wt.path}
    assert {b["name"] for b in impact["branches"]} == {
        run_wt.branch, node_wt.branch, turn_wt.branch}
    assert all(b["deletable"] for b in impact["branches"])
    assert {f["path"] for f in impact["files"]} == {str(patch), str(log)}
    assert len(impact["merge_conflicts"]) == 2
    assert impact["merge_conflicts"][0]["files"] == ["app.py"]
    assert impact["shared_with"] == [] and impact["skipped"] == []


def test_purge_removes_worktrees_branches_and_files(repo):
    async def scenario():
        run_wt = await worktrees.create_worktree(str(repo), "run-2", prefix="flow")
        (Path(run_wt.path) / "x.txt").write_text("x\n", encoding="utf-8")
        await worktrees.commit_all(run_wt.path, "work")
        patch = worktrees.settings.artifacts_dir / "flow-2.patch"
        patch.parent.mkdir(parents=True, exist_ok=True)
        patch.write_text("patch\n", encoding="utf-8")
        # A human branch must survive: it is not a safe prefix.
        git("checkout", "-q", "-b", "develop", cwd=repo)
        git("checkout", "-q", "-", cwd=repo)
        return run_wt, patch

    run_wt, patch = asyncio.run(scenario())
    flow_run = {"id": "fr-2", "status": "succeeded", "context": {
        "worktree_path": run_wt.path, "worktree_branch": run_wt.branch,
        "base_root": str(repo), "diff_patch_path": str(patch)}}
    impact = run_cleanup.collect_delete_impact(flow_run=flow_run)
    # Inject an unsafe branch to prove purge refuses it.
    impact["branches"].append({"name": "develop", "repo": str(repo),
                               "sources": [], "owners": [], "shared_with": [],
                               "deletable": False, "skipped": False})

    report = asyncio.run(run_cleanup.purge_artifacts(impact))

    assert report["removed_worktrees"] == [run_wt.path]
    assert report["removed_branches"] == [run_wt.branch]
    assert report["removed_files"] == [str(patch)]
    assert not Path(run_wt.path).exists()
    assert not _branch_exists(repo, run_wt.branch)
    assert _branch_exists(repo, "develop")
    assert not patch.exists()
    assert report["errors"] == []


def test_live_other_run_blocks_worktree_and_branch(repo):
    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "shared-1", prefix="flow")
        return wt

    wt = asyncio.run(scenario())
    mine = {"id": "fr-mine", "status": "succeeded", "context": {
        "worktree_path": wt.path, "worktree_branch": wt.branch,
        "base_root": str(repo)}}
    other_live = {"id": "fr-live", "status": "running", "context": {
        "worktree_path": wt.path, "worktree_branch": wt.branch,
        "base_root": str(repo)}}
    impact = run_cleanup.collect_delete_impact(
        flow_run=mine, other_flow_runs=[other_live])
    assert impact["shared_with"] == ["fr-live"]
    assert impact["worktrees"][0]["skipped"] is True
    assert impact["branches"][0]["skipped"] is True
    assert len(impact["skipped"]) == 2

    report = asyncio.run(run_cleanup.purge_artifacts(impact))
    assert Path(wt.path).exists() and _branch_exists(repo, wt.branch)
    assert report["removed_worktrees"] == [] and report["removed_branches"] == []

    # A finished other run does not block.
    other_done = {**other_live, "status": "succeeded"}
    impact2 = run_cleanup.collect_delete_impact(
        flow_run=mine, other_flow_runs=[other_done])
    assert impact2["skipped"] == []


def test_files_outside_data_dir_are_kept(repo, tmp_path):
    outside = tmp_path.parent / "outside-cleanup.patch"
    outside.write_text("keep me\n", encoding="utf-8")
    try:
        impact = run_cleanup.collect_delete_impact(flow_run={
            "id": "fr-3", "context": {"diff_patch_path": str(outside)}})
        assert impact["files"] == []
        assert any("outside DATA_DIR" in w for w in impact["warnings"])
        report = asyncio.run(run_cleanup.purge_artifacts(impact))
        assert outside.exists() and report["removed_files"] == []
    finally:
        outside.unlink(missing_ok=True)


def test_purge_dry_run_changes_nothing(repo):
    async def scenario():
        return await worktrees.create_worktree(str(repo), "dry-1", prefix="plan")

    wt = asyncio.run(scenario())
    impact = run_cleanup.collect_delete_impact(flow_run={
        "id": "fr-4", "context": {"worktree_path": wt.path,
                                  "worktree_branch": wt.branch,
                                  "base_root": str(repo)}})
    report = asyncio.run(run_cleanup.purge_artifacts(impact, dry_run=True))
    assert Path(wt.path).exists() and _branch_exists(repo, wt.branch)
    assert report["removed_worktrees"] == [wt.path]
