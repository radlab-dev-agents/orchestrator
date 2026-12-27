"""Tests for merging a worktree into the repository (one-click merge)."""
from __future__ import annotations

import asyncio
import dataclasses
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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
    # Settings is frozen — we swap the whole object for a copy with a test directory.
    # worktrees_dir is a property (data_dir / "worktrees"), so data_dir is enough
    monkeypatch.setattr(worktrees, "settings",
                        dataclasses.replace(worktrees.settings, data_dir=tmp_path))
    return root


def test_merge_brings_agent_changes_into_repo(repo, tmp_path, monkeypatch):
    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "turn-1")
        (Path(wt.path) / "new.txt").write_text("agent work result\n", encoding="utf-8")
        commit = await worktrees.commit_all(wt.path, "agent work")
        assert commit, "the changes must be committed on the worktree branch"
        output = await worktrees.merge_branch(str(repo), wt.branch, "merge test")
        return wt, output

    _wt, output = asyncio.run(scenario())
    assert (repo / "new.txt").read_text(encoding="utf-8").startswith("agent work")
    log = subprocess.run(["git", "log", "--oneline"], cwd=repo,
                         capture_output=True, text=True).stdout
    assert "merge test" in log
    assert output  # git said something about the merge (fast-forward/merge)


def test_merge_refuses_dirty_repo(repo, tmp_path, monkeypatch):
    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "turn-2")
        (Path(wt.path) / "a.txt").write_text("x", encoding="utf-8")
        await worktrees.commit_all(wt.path, "change")
        (repo / "dirty.txt").write_text("uncommitted", encoding="utf-8")
        with pytest.raises(worktrees.GitError) as exc:
            await worktrees.merge_branch(str(repo), wt.branch, "merge")
        return str(exc.value)

    message = asyncio.run(scenario())
    assert "uncommitted" in message.lower()


def test_merge_unknown_branch(repo):
    with pytest.raises(worktrees.GitError):
        asyncio.run(worktrees.merge_branch(str(repo), "agent/no-such-branch", "merge"))


def test_commit_all_is_noop_without_changes(repo, tmp_path, monkeypatch):
    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "turn-3")
        return await worktrees.commit_all(wt.path, "empty")

    assert asyncio.run(scenario()) is None


def test_merge_refuses_wrong_target_branch(repo):
    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "turn-target")
        (Path(wt.path) / "t.txt").write_text("x", encoding="utf-8")
        await worktrees.commit_all(wt.path, "change")
        with pytest.raises(worktrees.GitError) as exc:
            await worktrees.merge_branch(str(repo), wt.branch, "merge",
                                         target_branch="develop")
        return str(exc.value)

    assert "not 'develop'" in asyncio.run(scenario())


def test_merge_into_named_target_branch(repo):
    async def scenario():
        git("checkout", "-q", "-b", "develop", cwd=repo)
        wt = await worktrees.create_worktree(str(repo), "turn-develop",
                                             base_ref="develop")
        (Path(wt.path) / "d.txt").write_text("on develop\n", encoding="utf-8")
        await worktrees.commit_all(wt.path, "change")
        await worktrees.merge_branch(str(repo), wt.branch, "merge",
                                     target_branch="develop")
        return await worktrees.resolve_ref(repo, "develop")

    tip = asyncio.run(scenario())
    assert (repo / "d.txt").read_text(encoding="utf-8").startswith("on develop")
    assert tip  # the branch moved to include the merged work


def test_resolve_ref_unknown_branch(repo):
    assert asyncio.run(worktrees.resolve_ref(repo, "no-such-branch")) is None


def test_ensure_target_branch_creates_missing_from_base(repo):
    async def scenario():
        head = await worktrees.resolve_ref(repo, "HEAD")
        commit = await worktrees.ensure_target_branch(repo, "feat/new", base_ref="HEAD")
        wt = await worktrees.create_worktree(str(repo), "ensure-1", prefix="flow",
                                             base_ref="feat/new")
        return head, commit, wt

    head, commit, wt = asyncio.run(scenario())
    assert commit == head
    assert wt.base_ref == "feat/new"
    assert _branch_exists(repo, "feat/new")


def test_ensure_target_branch_leaves_existing_branch_untouched(repo):
    async def scenario():
        git("checkout", "-q", "-b", "pinned", cwd=repo)
        tip = await worktrees.resolve_ref(repo, "pinned")
        # Move HEAD elsewhere (a second commit on another branch); ensuring
        # must not move the existing branch to the new base.
        git("checkout", "-q", "-b", "other", cwd=repo)
        (repo / "other.txt").write_text("other\n", encoding="utf-8")
        git("add", "-A", cwd=repo)
        git("-c", "user.name=t", "-c", "user.email=t@local", "commit", "-qm", "other",
            cwd=repo)
        again = await worktrees.ensure_target_branch(repo, "pinned", base_ref="HEAD")
        return tip, again

    tip, again = asyncio.run(scenario())
    assert again == tip
    assert asyncio.run(worktrees.resolve_ref(repo, "pinned")) == tip


def test_ensure_target_branch_rejects_bad_names_and_bases(repo):
    async def scenario():
        for bad in ("bad name", "-leading-dash", "a..b", ""):
            with pytest.raises(worktrees.GitError):
                await worktrees.ensure_target_branch(repo, bad)
        with pytest.raises(worktrees.GitError):
            await worktrees.ensure_target_branch(repo, "feat/x", base_ref="no-such-ref")
        assert not _branch_exists(repo, "feat/x")

    asyncio.run(scenario())


def test_merge_into_worktree_brings_agent_changes_into_run_tree(repo):
    async def scenario():
        run_wt = await worktrees.create_worktree(str(repo), "run-1", prefix="flow")
        base = await worktrees.resolve_ref(run_wt.path, "HEAD")
        agent_wt = await worktrees.create_worktree(
            str(repo), "node-1", base_ref=base, prefix="node",
            branch="node/node-1-1",
            dest=worktrees.settings.worktrees_dir / "node-node1-1")
        (Path(agent_wt.path) / "agent.txt").write_text("agent work\n", encoding="utf-8")
        await worktrees.commit_all(agent_wt.path, "agent work")
        await worktrees.merge_into_worktree(run_wt.path, agent_wt.branch, "integrate")
        return run_wt, agent_wt

    run_wt, _agent_wt = asyncio.run(scenario())
    assert (Path(run_wt.path) / "agent.txt").read_text(encoding="utf-8") == "agent work\n"
    assert (repo / "agent.txt").exists() is False  # only the run's tree got it


def test_merge_into_worktree_conflict_leaves_target_untouched(repo):
    async def scenario():
        run_wt = await worktrees.create_worktree(str(repo), "run-2", prefix="flow")
        base = await worktrees.resolve_ref(run_wt.path, "HEAD")
        # Both sides rewrite the same line of app.py from the same base.
        (Path(run_wt.path) / "app.py").write_text("print('run')\n", encoding="utf-8")
        await worktrees.commit_all(run_wt.path, "run change")
        agent_wt = await worktrees.create_worktree(
            str(repo), "node-2", base_ref=base, prefix="node",
            branch="node/node-2-1",
            dest=worktrees.settings.worktrees_dir / "node-node2-1")
        (Path(agent_wt.path) / "app.py").write_text("print('agent')\n", encoding="utf-8")
        await worktrees.commit_all(agent_wt.path, "agent change")
        with pytest.raises(worktrees.GitError):
            await worktrees.merge_into_worktree(run_wt.path, agent_wt.branch, "integrate")
        return run_wt

    run_wt = asyncio.run(scenario())
    assert (Path(run_wt.path) / "app.py").read_text(encoding="utf-8") == "print('run')\n"
    clean, _ = asyncio.run(worktrees.is_clean(run_wt.path))
    assert clean  # the failed merge was aborted, not left half-applied


def test_branch_is_ancestor_after_integration(repo):
    async def scenario():
        run_wt = await worktrees.create_worktree(str(repo), "run-3", prefix="flow")
        base = await worktrees.resolve_ref(run_wt.path, "HEAD")
        agent_wt = await worktrees.create_worktree(
            str(repo), "node-3", base_ref=base, prefix="node",
            branch="node/node-3-1",
            dest=worktrees.settings.worktrees_dir / "node-node3-1")
        (Path(agent_wt.path) / "x.txt").write_text("x\n", encoding="utf-8")
        await worktrees.commit_all(agent_wt.path, "agent work")
        before = await worktrees.branch_is_ancestor(agent_wt.branch, run_wt.path)
        await worktrees.merge_into_worktree(run_wt.path, agent_wt.branch, "integrate")
        after = await worktrees.branch_is_ancestor(agent_wt.branch, run_wt.path)
        return before, after

    assert asyncio.run(scenario()) == (False, True)


def test_merge_with_switch_checks_out_the_target_first(repo):
    async def scenario():
        git("checkout", "-q", "-b", "develop", cwd=repo)
        wt = await worktrees.create_worktree(str(repo), "turn-switch",
                                             base_ref="develop")
        (Path(wt.path) / "sw.txt").write_text("switched\n", encoding="utf-8")
        await worktrees.commit_all(wt.path, "change")
        git("checkout", "-q", "main", cwd=repo) if _branch_exists(repo, "main") \
            else git("checkout", "-q", "-", cwd=repo)
        await worktrees.merge_branch(str(repo), wt.branch, "merge",
                                     target_branch="develop", switch=True)
        return await worktrees.current_branch(repo)

    assert asyncio.run(scenario()) == "develop"
    assert (repo / "sw.txt").read_text(encoding="utf-8").startswith("switched")


def _branch_exists(repo: Path, name: str) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", f"refs/heads/{name}"],
                          cwd=repo, capture_output=True).returncode == 0


def test_merge_with_switch_creates_a_missing_target_branch(repo):
    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "turn-ghost")
        (Path(wt.path) / "g.txt").write_text("g\n", encoding="utf-8")
        await worktrees.commit_all(wt.path, "change")
        await worktrees.merge_branch(str(repo), wt.branch, "merge",
                                     target_branch="feat/f1", switch=True)
        return await worktrees.current_branch(repo)

    assert asyncio.run(scenario()) == "feat/f1"
    assert (repo / "g.txt").read_text(encoding="utf-8").startswith("g")


def test_merge_with_switch_reports_unusable_names_in_polish(repo):
    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "turn-badname")
        (Path(wt.path) / "b.txt").write_text("b\n", encoding="utf-8")
        await worktrees.commit_all(wt.path, "change")
        with pytest.raises(worktrees.GitError) as exc:
            await worktrees.merge_branch(str(repo), wt.branch, "merge",
                                         target_branch="bad name", switch=True)
        return str(exc.value)

    assert "nie można przełączyć na gałąź 'bad name'" in asyncio.run(scenario())


def test_merge_conflict_names_the_conflicted_file(repo):
    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "turn-conflict")
        (Path(wt.path) / "app.py").write_text("print('agent')\n", encoding="utf-8")
        await worktrees.commit_all(wt.path, "agent change")
        (repo / "app.py").write_text("print('main')\n", encoding="utf-8")
        git("add", "-A", cwd=repo)
        git("-c", "user.name=t", "-c", "user.email=t@local", "commit", "-qm", "main change",
            cwd=repo)
        with pytest.raises(worktrees.GitError) as exc:
            await worktrees.merge_branch(str(repo), wt.branch, "merge")
        return str(exc.value)

    message = asyncio.run(scenario())
    assert "Conflicted files:" in message
    assert "app.py" in message


def test_merge_failure_never_returns_an_empty_message(repo):
    async def scenario():
        return await worktrees._merge_failure(str(repo), "", "")

    message = asyncio.run(scenario())
    assert message.startswith("git merge failed (conflicts?)")
    assert len(message) > len("git merge failed (conflicts?)")


def test_keep_conflict_leaves_the_merge_in_progress(repo):
    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "turn-keep")
        (Path(wt.path) / "app.py").write_text("print('agent')\n", encoding="utf-8")
        await worktrees.commit_all(wt.path, "agent change")
        (repo / "app.py").write_text("print('main')\n", encoding="utf-8")
        git("add", "-A", cwd=repo)
        git("-c", "user.name=t", "-c", "user.email=t@local", "commit", "-qm", "main change",
            cwd=repo)
        with pytest.raises(worktrees.MergeConflict) as exc:
            await worktrees.merge_branch(str(repo), wt.branch, "merge",
                                         keep_conflict=True)
        return exc.value.files

    assert asyncio.run(scenario()) == ["app.py"]
    assert (repo / ".git" / "MERGE_HEAD").exists()
    assert "print('agent')" in (repo / "app.py").read_text(encoding="utf-8")


def test_resolver_versions_write_and_complete(repo):
    from app.services import merge_conflict

    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "turn-resolve")
        (Path(wt.path) / "app.py").write_text("print('agent')\n", encoding="utf-8")
        await worktrees.commit_all(wt.path, "agent change")
        (repo / "app.py").write_text("print('main')\n", encoding="utf-8")
        git("add", "-A", cwd=repo)
        git("-c", "user.name=t", "-c", "user.email=t@local", "commit", "-qm", "main change",
            cwd=repo)
        with pytest.raises(worktrees.MergeConflict):
            await worktrees.merge_branch(str(repo), wt.branch, "merge",
                                         keep_conflict=True)
        versions = await merge_conflict.file_versions(str(repo), "app.py")
        remaining = await merge_conflict.write_resolved(
            str(repo), "app.py", "print('merged')\n")
        output = await merge_conflict.complete_merge(str(repo), "resolved")
        return versions, remaining, output

    versions, remaining, _output = asyncio.run(scenario())
    assert versions["base"] == "print('v1')\n"
    assert versions["ours"] == "print('main')\n"
    assert versions["theirs"] == "print('agent')\n"
    assert remaining == []
    assert (repo / "app.py").read_text(encoding="utf-8") == "print('merged')\n"
    assert not (repo / ".git" / "MERGE_HEAD").exists()


def test_manual_merge_stashes_dirty_tree_and_restores_it(repo):
    async def scenario():
        wt = await worktrees.create_worktree(str(repo), "turn-dirty")
        (Path(wt.path) / "merged.txt").write_text("from run\n", encoding="utf-8")
        await worktrees.commit_all(wt.path, "run work")
        (repo / "local.txt").write_text("my uncommitted work\n", encoding="utf-8")
        (repo / "app.py").write_text("print('edited locally')\n", encoding="utf-8")
        await worktrees.merge_branch(str(repo), wt.branch, "merge",
                                     target_branch="main", switch=True)
        return (repo / "merged.txt").read_text(encoding="utf-8"), \
            (repo / "local.txt").read_text(encoding="utf-8"), \
            (repo / "app.py").read_text(encoding="utf-8")

    merged, local, app = asyncio.run(scenario())
    assert merged == "from run\n"
    assert local == "my uncommitted work\n"
    assert app == "print('edited locally')\n"


def test_merge_into_worktree_keep_conflict_leaves_merge_open(repo):
    async def scenario():
        run_wt = await worktrees.create_worktree(str(repo), "run-kc", prefix="flow")
        base = await worktrees.resolve_ref(run_wt.path, "HEAD")
        (Path(run_wt.path) / "app.py").write_text("print('run')\n", encoding="utf-8")
        await worktrees.commit_all(run_wt.path, "run change")
        agent_wt = await worktrees.create_worktree(
            str(repo), "node-kc", base_ref=base, prefix="node",
            branch="node/node-kc-1",
            dest=worktrees.settings.worktrees_dir / "node-nodekc-1")
        (Path(agent_wt.path) / "app.py").write_text("print('agent')\n", encoding="utf-8")
        await worktrees.commit_all(agent_wt.path, "agent change")
        assert not await worktrees.merge_in_progress(run_wt.path)
        with pytest.raises(worktrees.MergeConflict) as exc:
            await worktrees.merge_into_worktree(run_wt.path, agent_wt.branch,
                                                "integrate", keep_conflict=True)
        in_progress = await worktrees.merge_in_progress(run_wt.path)
        content = (Path(run_wt.path) / "app.py").read_text(encoding="utf-8")
        return exc.value.files, in_progress, content

    files, in_progress, content = asyncio.run(scenario())
    assert files == ["app.py"]
    assert in_progress
    assert "<<<<<<<" in content  # markers left for the human resolver


def test_create_worktree_recreates_stale_dest_and_leftover_branch(repo):
    async def scenario():
        dest = worktrees.settings.worktrees_dir / "node-stale-1"
        first = await worktrees.create_worktree(
            str(repo), "node-stale", prefix="node", branch="node/node-stale-1",
            dest=dest)
        (Path(first.path) / "old.txt").write_text("stale\n", encoding="utf-8")
        await worktrees.commit_all(first.path, "stale work")
        # Same dest + same branch again (e.g. a rerun of the same node/attempt):
        # must come back clean from HEAD, not fail or go detached.
        second = await worktrees.create_worktree(
            str(repo), "node-stale", prefix="node", branch="node/node-stale-1",
            dest=dest)
        return second, (Path(second.path) / "old.txt").exists()

    second, has_stale_file = asyncio.run(scenario())
    assert second.branch == "node/node-stale-1"
    assert not has_stale_file
