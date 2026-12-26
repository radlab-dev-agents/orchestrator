"""Mechanics of the merge conflict resolver, checked on real git repositories.

Covers what the window relies on: every file of the merge is listed with its
status, only conflicted files can be written, paths from the browser cannot
leave the repository, binary and modify/delete conflicts can take a whole
side, and the resolved list survives until the merge ends.
"""
from __future__ import annotations

import asyncio
import dataclasses
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import merge_conflict, worktrees

IDENT = ["-c", "user.name=t", "-c", "user.email=t@local"]


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *IDENT, *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


def commit(repo: Path, message: str) -> None:
    git("add", "-A", cwd=repo)
    git("commit", "-qm", message, cwd=repo)


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    git("init", "-q", cwd=root)
    (root / "app.py").write_text("print('v1')\n", encoding="utf-8")
    (root / "gone.txt").write_text("keep\n", encoding="utf-8")
    (root / "zażółć.md").write_text("base\n", encoding="utf-8")
    (root / "logo.bin").write_bytes(b"\x00\x01base")
    commit(root, "base")
    monkeypatch.setattr(worktrees, "settings",
                        dataclasses.replace(worktrees.settings, data_dir=tmp_path))
    return root


async def open_conflict(repo: Path, label: str, agent, main) -> list[str]:
    """Agent branch and main both change the repo; the merge stops on conflicts."""
    wt = await worktrees.create_worktree(str(repo), label)
    agent(Path(wt.path))
    await worktrees.commit_all(wt.path, f"{label} agent")
    main(repo)
    commit(repo, f"{label} main")
    with pytest.raises(worktrees.MergeConflict) as exc:
        await worktrees.merge_branch(str(repo), wt.branch, "merge", keep_conflict=True)
    return exc.value.files


def both_sides_change_text(wt: Path) -> None:
    (wt / "app.py").write_text("print('agent')\n", encoding="utf-8")
    (wt / "zażółć.md").write_text("agent\n", encoding="utf-8")
    (wt / "notes.txt").write_text("new from agent\n", encoding="utf-8")


def main_changes_text(root: Path) -> None:
    (root / "app.py").write_text("print('main')\n", encoding="utf-8")
    (root / "zażółć.md").write_text("main\n", encoding="utf-8")


def test_state_lists_every_file_with_its_status(repo):
    async def scenario():
        files = await open_conflict(repo, "turn-state", both_sides_change_text,
                                    main_changes_text)
        return files, await merge_conflict.conflict_state(str(repo))

    files, state = asyncio.run(scenario())
    assert sorted(files) == ["app.py", "zażółć.md"]  # non-ASCII names come out verbatim
    by_path = {e["path"]: e for e in state["entries"]}
    assert by_path["app.py"]["status"] == "conflict"
    assert by_path["zażółć.md"]["status"] == "conflict"
    # Changed only by the incoming branch: git merged it on its own.
    assert by_path["notes.txt"]["status"] == "auto"
    assert by_path["notes.txt"]["change"] == "A"
    assert any("turn-state agent" in c["subject"] for c in by_path["app.py"]["commits"])


def test_resolved_status_survives_reopening_the_window(repo):
    async def scenario():
        await open_conflict(repo, "turn-mark", both_sides_change_text, main_changes_text)
        await merge_conflict.write_resolved(str(repo), "app.py", "print('both')\n")
        return await merge_conflict.conflict_state(str(repo))

    state = asyncio.run(scenario())
    by_path = {e["path"]: e for e in state["entries"]}
    assert by_path["app.py"]["status"] == "resolved"
    assert by_path["zażółć.md"]["status"] == "conflict"
    assert state["files"] == ["zażółć.md"]


def test_only_conflicted_files_can_be_written(repo):
    async def scenario():
        await open_conflict(repo, "turn-scope", both_sides_change_text, main_changes_text)
        (repo / "outside.txt").write_text("secret\n", encoding="utf-8")
        errors = []
        for path in ("notes.txt", "gone.txt"):
            try:
                await merge_conflict.write_resolved(str(repo), path, "x\n")
            except worktrees.GitError as exc:
                errors.append(str(exc))
        return errors

    errors = asyncio.run(scenario())
    assert len(errors) == 2
    assert all("not a conflicted file" in e for e in errors)
    assert (repo / "notes.txt").read_text(encoding="utf-8") == "new from agent\n"


@pytest.mark.parametrize("path", ["../outside.txt", "/etc/passwd", ".git/config",
                                  "a/../../outside.txt", "", "  "])
def test_paths_from_the_browser_cannot_leave_the_repository(repo, path):
    async def scenario():
        await open_conflict(repo, "turn-trav", both_sides_change_text, main_changes_text)
        (repo.parent / "outside.txt").write_text("secret\n", encoding="utf-8")
        results = {}
        with pytest.raises(worktrees.GitError):
            await merge_conflict.write_resolved(str(repo), path, "pwned\n")
        results["read"] = await _read_raises(repo, path)
        with pytest.raises(worktrees.GitError):
            await merge_conflict.resolve_side(str(repo), path, "theirs")
        return results

    async def _read_raises(root, p):
        try:
            await merge_conflict.file_versions(str(root), p)
        except worktrees.GitError:
            return True
        return False

    assert asyncio.run(scenario())["read"] is True
    assert (repo.parent / "outside.txt").read_text(encoding="utf-8") == "secret\n"


def test_safe_repo_path_accepts_normal_names(repo):
    assert merge_conflict.safe_repo_path(str(repo), "docs/zażółć.md") == "docs/zażółć.md"
    assert merge_conflict.safe_repo_path(str(repo), "./app.py") == "app.py"


def test_write_refuses_leftover_markers(repo):
    async def scenario():
        await open_conflict(repo, "turn-marks", both_sides_change_text, main_changes_text)
        with pytest.raises(worktrees.GitError, match="conflict markers"):
            await merge_conflict.write_resolved(
                str(repo), "app.py", "<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> run\n")

    asyncio.run(scenario())


def test_binary_conflict_is_flagged_and_takes_a_whole_side(repo):
    def agent(wt: Path):
        (wt / "logo.bin").write_bytes(b"\x00\x01agent")

    def main(root: Path):
        (root / "logo.bin").write_bytes(b"\x00\x01main")

    async def scenario():
        await open_conflict(repo, "turn-bin", agent, main)
        state = await merge_conflict.conflict_state(str(repo))
        remaining = await merge_conflict.resolve_side(str(repo), "logo.bin", "theirs")
        return state, remaining

    state, remaining = asyncio.run(scenario())
    assert state["versions"][0]["binary"] is True
    assert remaining == []
    assert (repo / "logo.bin").read_bytes() == b"\x00\x01agent"


def test_modify_delete_conflict_can_keep_the_deletion(repo):
    def agent(wt: Path):
        (wt / "gone.txt").unlink()

    def main(root: Path):
        (root / "gone.txt").write_text("changed on main\n", encoding="utf-8")

    async def scenario():
        await open_conflict(repo, "turn-del", agent, main)
        state = await merge_conflict.conflict_state(str(repo))
        await merge_conflict.resolve_side(str(repo), "gone.txt", "theirs")
        output = await merge_conflict.complete_merge(str(repo), "delete gone.txt")
        return state, output

    state, output = asyncio.run(scenario())
    version = state["versions"][0]
    assert version["theirs_missing"] is True
    assert version["ours_missing"] is False
    assert output
    assert not (repo / "gone.txt").exists()


def test_modify_delete_conflict_can_keep_the_modification(repo):
    def agent(wt: Path):
        (wt / "gone.txt").write_text("changed on run\n", encoding="utf-8")

    def main(root: Path):
        (root / "gone.txt").unlink()

    async def scenario():
        await open_conflict(repo, "turn-keep-mod", agent, main)
        state = await merge_conflict.conflict_state(str(repo))
        await merge_conflict.resolve_side(str(repo), "gone.txt", "theirs")
        await merge_conflict.complete_merge(str(repo), "keep the modification")
        return state

    state = asyncio.run(scenario())
    assert state["versions"][0]["ours_missing"] is True
    assert (repo / "gone.txt").read_text(encoding="utf-8") == "changed on run\n"


def test_complete_uses_the_message_and_clears_the_resolved_list(repo):
    async def scenario():
        await open_conflict(repo, "turn-msg", both_sides_change_text, main_changes_text)
        await merge_conflict.write_resolved(str(repo), "app.py", "print('a')\n")
        await merge_conflict.resolve_side(str(repo), "zażółć.md", "ours")
        await merge_conflict.complete_merge(str(repo), "Połącz zmiany agenta")

    asyncio.run(scenario())
    assert git("log", "-1", "--format=%s", cwd=repo).strip() == "Połącz zmiany agenta"
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    assert not (repo / ".git" / merge_conflict.RESOLVED_MARK).exists()


def test_abort_clears_the_resolved_list(repo):
    async def scenario():
        await open_conflict(repo, "turn-abort", both_sides_change_text, main_changes_text)
        await merge_conflict.write_resolved(str(repo), "app.py", "print('a')\n")
        await merge_conflict.abort_merge(str(repo))

    asyncio.run(scenario())
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    assert not (repo / ".git" / merge_conflict.RESOLVED_MARK).exists()
    assert (repo / "app.py").read_text(encoding="utf-8") == "print('main')\n"


def test_complete_refuses_while_files_remain(repo):
    async def scenario():
        await open_conflict(repo, "turn-left", both_sides_change_text, main_changes_text)
        await merge_conflict.write_resolved(str(repo), "app.py", "print('a')\n")
        with pytest.raises(worktrees.GitError, match="unresolved conflicts remain"):
            await merge_conflict.complete_merge(str(repo), "too early")

    asyncio.run(scenario())


def test_file_diff_versions_reads_auto_and_resolved_and_rejects_outside(repo):
    async def scenario():
        await open_conflict(repo, "turn-diff", both_sides_change_text, main_changes_text)
        await merge_conflict.write_resolved(str(repo), "app.py", "print('both')\n")
        auto_diff = await merge_conflict.file_diff_versions(str(repo), "notes.txt")
        res_diff = await merge_conflict.file_diff_versions(str(repo), "app.py")
        outside_err = None
        try:
            await merge_conflict.file_diff_versions(str(repo), "gone.txt")
        except worktrees.GitError as exc:
            outside_err = str(exc)
        return auto_diff, res_diff, outside_err

    auto_diff, res_diff, outside_err = asyncio.run(scenario())
    assert auto_diff["status"] == "auto"
    assert auto_diff["ours_missing"] is True
    assert auto_diff["current"] == "new from agent\n"
    assert res_diff["status"] == "resolved"
    assert res_diff["base"] == "print('v1')\n"
    assert res_diff["current"] == "print('both')\n"
    assert outside_err and "not part of this merge" in outside_err


def test_binary_conflict_includes_stage_sizes(repo):
    def agent(wt: Path):
        (wt / "logo.bin").write_bytes(b"\x00" * 120)

    def main(root: Path):
        (root / "logo.bin").write_bytes(b"\x00" * 80)

    async def scenario():
        await open_conflict(repo, "turn-binsize", agent, main)
        return await merge_conflict.conflict_state(str(repo))

    state = asyncio.run(scenario())
    ver = state["versions"][0]
    assert ver["binary"] is True
    assert ver["ours_size"] == 80
    assert ver["theirs_size"] == 120
    assert ver["base_size"] == len(b"\x00\x01base")
