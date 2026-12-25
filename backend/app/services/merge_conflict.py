"""Resolving a merge that stopped on conflicts.

A manual merge that conflicts is left in progress (``MERGE_HEAD``) instead of
being aborted: the resolver reads the three versions of each conflicted file
from the index stages, writes the human's choice back, and finishes with a
plain ``git commit`` — the same two-parent merge commit git would have made.
"""
from __future__ import annotations

import contextlib
from pathlib import Path

from . import worktrees
from .worktrees import GitError, _git


async def _stage(cwd: str, stage: int, path: str) -> str:
    """One version of a conflicted file: 1 = base, 2 = ours, 3 = theirs."""
    code, out, _ = await _git("show", f":{stage}:{path}", cwd=cwd, check=False)
    return out if code == 0 else ""


async def file_versions(base_root: str, path: str) -> dict:
    """Base / ours / theirs plus the current (marker-filled) working copy."""
    current = ""
    try:
        current = (Path(base_root) / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    return {
        "path": path,
        "base": await _stage(base_root, 1, path),
        "ours": await _stage(base_root, 2, path),
        "theirs": await _stage(base_root, 3, path),
        "current": current,
    }


async def conflict_state(base_root: str) -> dict:
    """What is left to resolve in the open merge (empty files = none)."""
    files = await worktrees.conflicted_files(base_root)
    return {"files": files,
            "versions": [await file_versions(base_root, name) for name in files]}


async def write_resolved(base_root: str, path: str, content: str) -> list[str]:
    """Write the chosen content and stage it; returns what is still unresolved."""
    if any(line.startswith("<<<<<<<") or line.startswith(">>>>>>>")
           for line in content.splitlines()):
        raise GitError("the result still contains conflict markers — "
                       "pick a side per hunk first")
    if path in (await worktrees.conflicted_files(base_root)) or \
            (Path(base_root) / path).is_file():
        (Path(base_root) / path).write_text(content, encoding="utf-8")
        await _git("add", "--", path, cwd=base_root, check=False)
    return await worktrees.conflicted_files(base_root)


async def complete_merge(base_root: str, message: str) -> str:
    """Commit the open merge once every conflicted file is staged."""
    remaining = await worktrees.conflicted_files(base_root)
    if remaining:
        raise GitError("unresolved conflicts remain: " + ", ".join(remaining))
    identity = ["-c", "user.name=orchestrator", "-c", "user.email=orchestrator@local"]
    code, out, err = await _git(*identity, "commit", "-m", message,
                                cwd=base_root, check=False)
    if code != 0:
        raise GitError(f"git commit failed: {err.strip()[:600]}")
    return out.strip()


async def abort_merge(base_root: str) -> None:
    with contextlib.suppress(Exception):
        await _git("merge", "--abort", cwd=base_root, check=False)
