"""Resolving a merge that stopped on conflicts.

A manual merge that conflicts is left in progress (``MERGE_HEAD``) instead of
being aborted: the resolver reads the three versions of each conflicted file
from the index stages, writes the human's choice back, and finishes with a
plain ``git commit`` — the same two-parent merge commit git would have made.

Every path coming from the browser is checked against the repository first:
the resolver may only read and write files that belong to the open merge.
"""
from __future__ import annotations

import contextlib
from pathlib import Path, PurePosixPath

from . import worktrees
from .worktrees import GitError, _git

# Files the human has resolved in this merge, kept under the git directory so
# the list survives closing the window. Cleared when the merge ends.
RESOLVED_MARK = "syqenza-merge-resolved"

# Commits of the incoming branch shown per file (newest first).
COMMITS_PER_FILE = 25


def safe_repo_path(base_root: str, path: str) -> str:
    """A repository-relative path that stays inside `base_root`.

    Rejects absolute paths, `..` segments and anything under `.git`; the
    resolved location must also lie inside the repository.
    """
    raw = (path or "").strip()
    rel = PurePosixPath(raw)
    if not raw or rel.is_absolute() or any(part in ("", "..") for part in rel.parts):
        raise GitError(f"not a repository path: {path!r}")
    if rel.parts and rel.parts[0] == ".git":
        raise GitError(f"not a repository path: {path!r}")
    root = Path(base_root).resolve()
    if not (root / Path(*rel.parts)).resolve().is_relative_to(root):
        raise GitError(f"not a repository path: {path!r}")
    return rel.as_posix()


async def _stage(cwd: str, stage: int, path: str) -> str:
    """One version of a conflicted file: 1 = base, 2 = ours, 3 = theirs."""
    code, out, _ = await _git("show", f":{stage}:{path}", cwd=cwd, check=False)
    return out if code == 0 else ""


async def _present_stages(cwd: str, path: str) -> set[int]:
    """Which index stages exist for a path (a missing side = deleted there)."""
    _, out, _ = await _git("ls-files", "-u", "--", path, cwd=cwd, check=False)
    stages: set[int] = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2].isdigit():
            stages.add(int(parts[2]))
    return stages


def _is_binary(text: str) -> bool:
    return "\x00" in text


async def _stage_size(cwd: str, stage_ref: str, path: str) -> int | None:
    """Byte size of a git object (`:2:path`, `HEAD:path`, …), or None if absent."""
    code, out, _ = await _git("cat-file", "-s", f"{stage_ref}:{path}", cwd=cwd, check=False)
    text = out.strip()
    return int(text) if code == 0 and text.isdigit() else None


async def _rev_text(cwd: str, rev: str, path: str) -> str:
    """File content at `rev:path`, or empty string if missing there."""
    code, out, _ = await _git("show", f"{rev}:{path}", cwd=cwd, check=False)
    return out if code == 0 else ""


async def file_versions(base_root: str, path: str) -> dict:
    """Base / ours / theirs plus the current (marker-filled) working copy."""
    rel = safe_repo_path(base_root, path)
    current = ""
    try:
        current = (Path(base_root) / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    stages = await _present_stages(base_root, rel)
    base = await _stage(base_root, 1, rel)
    ours = await _stage(base_root, 2, rel)
    theirs = await _stage(base_root, 3, rel)
    binary = any(_is_binary(text) for text in (base, ours, theirs, current))
    result = {
        "path": rel,
        "base": base,
        "ours": ours,
        "theirs": theirs,
        "current": current,
        "binary": binary,
        "ours_missing": 2 not in stages,
        "theirs_missing": 3 not in stages,
    }
    if binary:
        result["base_size"] = await _stage_size(base_root, ":1", rel)
        result["ours_size"] = await _stage_size(base_root, ":2", rel)
        result["theirs_size"] = await _stage_size(base_root, ":3", rel)
    return result


async def file_diff_versions(base_root: str, path: str) -> dict:
    """Read-only versions for any file touched by the open merge (conflict, resolved, or auto)."""
    rel = safe_repo_path(base_root, path)
    conflicts = set(await worktrees.conflicted_files(base_root))
    if rel in conflicts:
        data = await file_versions(base_root, rel)
        data["status"] = "conflict"
        return data
    resolved = await _resolved_paths(base_root)
    incoming = await incoming_changes(base_root)
    if rel not in resolved and rel not in incoming:
        raise GitError(f"{rel} is not part of this merge")
    base_rev = await _merge_base(base_root)
    base = await _rev_text(base_root, base_rev, rel) if base_rev else ""
    ours = await _rev_text(base_root, "HEAD", rel)
    theirs = await _rev_text(base_root, "MERGE_HEAD", rel)
    disk = Path(base_root) / rel
    current = ""
    if disk.is_file():
        try:
            current = disk.read_text(encoding="utf-8", errors="replace")
        except OSError:
            current = ""
    binary = any(_is_binary(text) for text in (base, ours, theirs, current))
    status = "resolved" if rel in resolved else "auto"
    data = {
        "path": rel,
        "status": status,
        "base": base,
        "ours": ours,
        "theirs": theirs,
        "current": current,
        "binary": binary,
        "ours_missing": await _stage_size(base_root, "HEAD", rel) is None,
        "theirs_missing": await _stage_size(base_root, "MERGE_HEAD", rel) is None,
        "current_missing": not disk.is_file(),
    }
    if binary:
        data["base_size"] = await _stage_size(base_root, base_rev, rel) if base_rev else None
        data["ours_size"] = await _stage_size(base_root, "HEAD", rel)
        data["theirs_size"] = await _stage_size(base_root, "MERGE_HEAD", rel)
    return data


async def _resolved_paths(base_root: str) -> set[str]:
    _, out, _ = await _git("rev-parse", "--git-path", RESOLVED_MARK, cwd=base_root, check=False)
    if not out.strip():
        return set()
    mark = Path(base_root) / out.strip()
    try:
        return {line.strip() for line in mark.read_text(encoding="utf-8").splitlines() if line.strip()}
    except OSError:
        return set()


async def _mark_resolved(base_root: str, path: str) -> None:
    _, out, _ = await _git("rev-parse", "--git-path", RESOLVED_MARK, cwd=base_root, check=False)
    mark = Path(base_root) / out.strip()
    paths = await _resolved_paths(base_root)
    paths.add(path)
    mark.write_text("\n".join(sorted(paths)) + "\n", encoding="utf-8")


async def _clear_marks(base_root: str) -> None:
    _, out, _ = await _git("rev-parse", "--git-path", RESOLVED_MARK, cwd=base_root, check=False)
    with contextlib.suppress(OSError):
        (Path(base_root) / out.strip()).unlink()


async def _merge_base(base_root: str) -> str | None:
    code, out, _ = await _git("merge-base", "HEAD", "MERGE_HEAD", cwd=base_root, check=False)
    return out.strip() if code == 0 and out.strip() else None


async def incoming_changes(base_root: str) -> dict[str, str]:
    """Every path the incoming branch changed since the merge base → status letter."""
    base = await _merge_base(base_root)
    if not base:
        return {}
    _, out, _ = await _git("-c", "core.quotepath=off", "diff", "--no-renames",
                           "--name-status", base, "MERGE_HEAD",
                           cwd=base_root, check=False)
    changes: dict[str, str] = {}
    for line in out.splitlines():
        status, _, name = line.partition("\t")
        if name:
            changes[name] = status[:1]
    return changes


async def commits_for(base_root: str, path: str) -> list[dict]:
    """Incoming commits that touched a file, newest first."""
    base = await _merge_base(base_root)
    if not base:
        return []
    _, out, _ = await _git("-c", "core.quotepath=off", "log", "--no-merges",
                           f"-{COMMITS_PER_FILE}", "--date=short",
                           "--format=%h%x09%ad%x09%an%x09%s",
                           f"{base}..MERGE_HEAD", "--", path,
                           cwd=base_root, check=False)
    commits = []
    for line in out.splitlines():
        parts = line.split("\t", 3)
        if len(parts) == 4:
            commits.append({"sha": parts[0], "date": parts[1],
                            "author": parts[2], "subject": parts[3]})
    return commits


async def commit_notes(base_root: str, path: str, side: str) -> str:
    """Messages of the commits one side (`HEAD` or `MERGE_HEAD`) made to a file, newest first."""
    base = await _merge_base(base_root)
    if not base:
        return ""
    _, out, _ = await _git("log", "--no-merges", "-8", "--format=%s%n%b%x1e", f"{base}..{side}",
                           "--", path, cwd=base_root, check=False)
    notes = [" ".join(part.split())[:400] for part in out.split("\x1e")]
    return "\n".join(f"- {note}" for note in notes if note)


async def conflict_state(base_root: str) -> dict:
    """What is left to resolve in the open merge, and the state of every file.

    `files` lists the conflicted paths (empty files = none left). `entries`
    covers every file the merge touches: conflicted, resolved by hand, or
    merged automatically by git.
    """
    conflicts = await worktrees.conflicted_files(base_root)
    resolved = await _resolved_paths(base_root)
    incoming = await incoming_changes(base_root)
    versions = [await file_versions(base_root, name) for name in conflicts]
    by_path = {v["path"]: v for v in versions}

    entries = []
    for name in conflicts:
        v = by_path[name]
        entries.append({
            "path": name, "status": "conflict", "change": incoming.get(name, "M"),
            "binary": v["binary"], "ours_missing": v["ours_missing"],
            "theirs_missing": v["theirs_missing"],
            "commits": await commits_for(base_root, name),
        })
    for name in sorted(resolved - set(conflicts)):
        entries.append({"path": name, "status": "resolved", "change": incoming.get(name, "M"),
                        "binary": False, "ours_missing": False, "theirs_missing": False,
                        "commits": []})
    for name in sorted(set(incoming) - set(conflicts) - resolved):
        entries.append({"path": name, "status": "auto", "change": incoming[name],
                        "binary": False, "ours_missing": False, "theirs_missing": False,
                        "commits": []})
    return {"files": conflicts, "entries": entries, "versions": versions}


async def _ensure_conflicted(base_root: str, path: str) -> str:
    rel = safe_repo_path(base_root, path)
    if rel not in (await worktrees.conflicted_files(base_root)):
        raise GitError(f"{rel} is not a conflicted file of this merge")
    return rel


async def write_resolved(base_root: str, path: str, content: str) -> list[str]:
    """Write the chosen content and stage it; returns what is still unresolved."""
    rel = await _ensure_conflicted(base_root, path)
    if any(line.startswith("<<<<<<<") or line.startswith(">>>>>>>")
           for line in content.splitlines()):
        raise GitError("the result still contains conflict markers — "
                       "pick a side per hunk first")
    (Path(base_root) / rel).write_text(content, encoding="utf-8")
    await _git("add", "--", rel, cwd=base_root, check=False)
    await _mark_resolved(base_root, rel)
    return await worktrees.conflicted_files(base_root)


async def resolve_side(base_root: str, path: str, side: str) -> list[str]:
    """Take one whole side of a file: ours or theirs (also for binaries and
    modify/delete conflicts, where the chosen side may be a deletion)."""
    if side not in ("ours", "theirs"):
        raise GitError("side must be 'ours' or 'theirs'")
    rel = await _ensure_conflicted(base_root, path)
    stage = 2 if side == "ours" else 3
    if stage in await _present_stages(base_root, rel):
        await _git("checkout", f"--{side}", "--", rel, cwd=base_root)
        await _git("add", "--", rel, cwd=base_root)
    else:
        # The chosen side deleted the file: the resolution is the deletion.
        await _git("rm", "-q", "-f", "--", rel, cwd=base_root)
    await _mark_resolved(base_root, rel)
    return await worktrees.conflicted_files(base_root)


async def complete_merge(base_root: str, message: str,
                         author: tuple[str, str] | None = None) -> str:
    """Commit the open merge once every conflicted file is staged.

    The human who resolved it is the author (project override, else the
    repository's git user); Syqenza stays the committer.
    """
    remaining = await worktrees.conflicted_files(base_root)
    if remaining:
        raise GitError("unresolved conflicts remain: " + ", ".join(remaining))
    if author is None:
        author = await worktrees.resolve_author(base_root)
    code, out, err = await _git("commit", "-m", message,
                                cwd=base_root, check=False,
                                env=worktrees._identity_env(author, None))
    if code != 0:
        raise GitError(f"git commit failed: {err.strip()[:600]}")
    await _clear_marks(base_root)
    return out.strip()


async def abort_merge(base_root: str) -> None:
    with contextlib.suppress(Exception):
        await _git("merge", "--abort", cwd=base_root, check=False)
    await _clear_marks(base_root)
