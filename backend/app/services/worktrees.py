"""Isolation of agent work via git worktree.

Why: two agents writing into the same directory is the most common way to destroy
each other's work. Every run gets its own working tree, and afterwards you can see
exactly its diff — to review, merge or discard.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from ..config import settings

log = logging.getLogger("syqenza.worktrees")

_SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")

# Syqenza is the committer of every automated commit; the author is the
# project's git user (see resolve_author). The address never needs to be
# routable — it is only an identifier in history.
SYQENZA_NAME = "Syqenza"
SYQENZA_EMAIL = "syqenza@local"
SYQENZA_IDENTITY = (SYQENZA_NAME, SYQENZA_EMAIL)


class GitError(RuntimeError):
    pass


class MergeConflict(GitError):
    """A merge stopped on conflicts. `files` lists the conflicted paths.

    Raised instead of aborting when the caller keeps the conflict state for
    a human resolver: the repository stays in `MERGE_HEAD` with markers.
    """

    def __init__(self, message: str, files: list[str]):
        super().__init__(message)
        self.files = files


async def _git(*args: str, cwd: str | Path, check: bool = True,
               env: dict[str, str] | None = None) -> tuple[int, str, str]:
    if not Path(cwd).is_dir():
        raise GitError(f"the folder {cwd} is not there any more — was it moved or deleted?")
    proc_env = {**os.environ, **env} if env else None
    proc = await asyncio.create_subprocess_exec(
        "git", *args, cwd=str(cwd), env=proc_env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    code = proc.returncode or 0
    if check and code != 0:
        raise GitError(f"git {' '.join(args)} -> {code}: {err.decode('utf-8', 'replace')[:400]}")
    return code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def resolve_ref(repo: str | Path, ref: str) -> str | None:
    """The commit a ref (branch, tag, SHA) points at, or None when it does not exist."""
    code, out, _ = await _git("rev-parse", "--verify", f"{ref}^{{commit}}",
                              cwd=repo, check=False)
    return out.strip() if code == 0 and out.strip() else None


async def locate(ctx: dict, project_root: str = "") -> tuple[str, str]:
    """Where the repository of a run and its separate copy are now: (repository, copy).

    A run remembers full paths, and folders get moved or renamed. The repository is then
    looked for in the present folder of the project, the copy among the present copies; git
    is told about the new place (`worktree repair`). The copy is "" when it was removed.
    """
    branch, old = ctx.get("worktree_branch") or "", ctx.get("base_root") or ""
    for repo in dict.fromkeys(p for p in (old, project_root) if p):
        if Path(repo).is_dir() and await resolve_ref(repo, f"refs/heads/{branch}"):
            break
    else:
        if not any(Path(p).is_dir() for p in (old, project_root) if p):
            raise GitError(f"the repository of this run was in {old}, which is not there any more. "
                           "If you moved it, set the new folder in the project and try again")
        raise GitError(f"the branch of this run ({branch}) is not in the repository any more")
    recorded = ctx.get("worktree_path") or ""
    if not recorded:
        return repo, ""
    tree = next((str(p) for p in (Path(recorded), settings.worktrees_dir / Path(recorded).name,
                                    settings.data_dir / "worktrees" / Path(recorded).name)
                 if p.is_dir()), "")
    if not tree:
        return repo, ""

    async def works() -> bool:
        # the top must be the copy itself, not a repository that happens to contain it
        code, top, _ = await _git("rev-parse", "--show-toplevel", cwd=tree, check=False)
        return code == 0 and Path(top.strip()).resolve() == Path(tree).resolve()

    if not await works():
        await _git("worktree", "repair", tree, cwd=repo, check=False)
        if not await works():
            raise GitError(f"the separate copy of this run ({tree}) has lost its repository, so what "
                           "was not committed there cannot be read")
    return repo, tree


async def ensure_target_branch(repo: str | Path, target: str,
                               base_ref: str = "HEAD") -> str:
    """Creates `target` from `base_ref` when it does not exist yet; returns its commit.

    Idempotent: an existing branch is left untouched (never moved), so calling
    this on every run prep is safe. The name is validated with git's own
    ref rules and the base must resolve — an unusable name or base raises
    GitError instead of silently forking from somewhere else.
    """
    target = (target or "").strip()
    if not target or target.startswith("-") or "\x00" in target:
        raise GitError(f"invalid branch name: {target!r}")
    code, _, err = await _git("check-ref-format", "--branch", target,
                              cwd=repo, check=False)
    if code != 0:
        raise GitError(f"invalid branch name: {target!r}: "
                       f"{err.strip()[:200]}")
    existing = await resolve_ref(repo, f"refs/heads/{target}")
    if existing:
        return existing
    if not await resolve_ref(repo, base_ref):
        raise GitError(f"no such base ref: {base_ref}")
    code, _, err = await _git("branch", target, base_ref, cwd=repo, check=False)
    if code != 0:
        # Lost a race with another prep creating the same branch — fine, as
        # long as it now exists; anything else is a real failure.
        existing = await resolve_ref(repo, f"refs/heads/{target}")
        if existing:
            return existing
        raise GitError(f"git branch {target} {base_ref} -> {code}: "
                       f"{err.decode('utf-8', 'replace')[:400] if isinstance(err, bytes) else err[:400]}")
    commit = await resolve_ref(repo, f"refs/heads/{target}")
    if not commit:
        raise GitError(f"branch {target} was created but does not resolve")
    return commit


async def is_git_repo(path: str | Path) -> bool:
    p = Path(path)
    if not (p / ".git").exists():
        return False
    code, _, _ = await _git("rev-parse", "--is-inside-work-tree", cwd=p, check=False)
    return code == 0


async def repo_root(path: str | Path) -> str | None:
    code, out, _ = await _git("rev-parse", "--show-toplevel", cwd=path, check=False)
    return out.strip() if code == 0 else None


def _slug(text: str) -> str:
    return _SAFE.sub("-", text)[:48].strip("-") or "run"


@dataclass
class Worktree:
    path: str
    branch: str
    base_ref: str
    repo_root: str


async def create_worktree(repo: str, run_id: str, base_ref: str = "HEAD",
                          prefix: str = "agent", *, branch: str | None = None,
                          dest: str | Path | None = None) -> Worktree:
    """Creates a working tree outside the repo (in `settings.worktrees_dir`), on a separate branch.

    `branch`/`dest` override the defaults derived from `run_id` — needed when
    several worktrees belong to one run (one per agent node), where the slug
    of the run id alone would collide.
    """
    root = await repo_root(repo)
    if not root:
        raise GitError(f"{repo} is not a git repository")
    branch = branch or f"{prefix}/{_slug(run_id)}"
    dest = Path(dest) if dest else settings.worktrees_dir / _slug(run_id)
    if dest.exists():
        # Detach the stale registration first: deleting the directory alone
        # leaves git pointing at a dead path and `worktree add` then fails.
        await _git("worktree", "remove", "--force", str(dest), cwd=root, check=False)
        await _git("worktree", "prune", cwd=root, check=False)
        shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # A leftover branch from a previous attempt blocks `worktree add -b`;
    # drop it so the new tree always starts from `base_ref`.
    if await resolve_ref(root, f"refs/heads/{branch}"):
        await _git("branch", "-D", branch, cwd=root, check=False)

    code, _, err = await _git("worktree", "add", "-b", branch, str(dest), base_ref,
                              cwd=root, check=False)
    if code != 0:
        raise GitError(f"git worktree add: {err.strip()}")
    log.info("worktree %s -> %s (%s)", run_id, dest, branch)
    return Worktree(path=str(dest), branch=branch, base_ref=base_ref, repo_root=root)


async def diff_stat(worktree: str, base_ref: str = "HEAD") -> str:
    _, out, _ = await _git("diff", "--stat", base_ref, cwd=worktree, check=False)
    _, untracked, _ = await _git("status", "--porcelain", cwd=worktree, check=False)
    lines = [out.strip()]
    if untracked.strip():
        lines.append("\nNew/untracked files:\n" + untracked.strip()[:4000])
    return "\n".join(part for part in lines if part).strip()


async def diff_patch(worktree: str, base_ref: str = "HEAD", limit_bytes: int = 2_000_000) -> str:
    """Full patch: tracked changes + the contents of new files."""
    _, tracked, _ = await _git("diff", base_ref, cwd=worktree, check=False)
    _, names, _ = await _git("ls-files", "--others", "--exclude-standard", cwd=worktree,
                             check=False)
    chunks = [tracked]
    for name in [n for n in names.splitlines() if n.strip()][:40]:
        path = Path(worktree) / name
        try:
            if path.stat().st_size > 200_000:
                chunks.append(f"--- new file (large, skipped): {name}\n")
                continue
            body = path.read_text(encoding="utf-8", errors="replace")
            chunks.append(f"--- /dev/null\n+++ b/{name}\n" +
                          "".join(f"+{line}\n" for line in body.splitlines()))
        except OSError:
            continue
    return "".join(chunks)[:limit_bytes]


async def branch_patch(repo: str, base: str, branch: str, limit_bytes: int = 2_000_000) -> str:
    """The changes committed on a branch since `base`; works after its worktree is gone."""
    _, out, _ = await _git("diff", "--no-color", f"{base}..{branch}", "--", cwd=repo, check=False)
    return out if len(out) <= limit_bytes else out[:limit_bytes] + "\n… (cut)"


async def git_config_user(repo: str | Path) -> tuple[str, str]:
    """(user.name, user.email) from the repository's git config, ("", "") when unset."""
    if not repo or not Path(repo).is_dir():
        return "", ""
    _, name, _ = await _git("config", "user.name", cwd=repo, check=False)
    _, email, _ = await _git("config", "user.email", cwd=repo, check=False)
    return name.strip(), email.strip()


async def git_config_origins(repo: str | Path) -> dict[str, str]:
    """Where `user.name` / `user.email` came from (`~/.gitconfig`, `.git/config`, …).

    Diagnostics for the project form: `git config` merges local, global and
    system config, so an identity is not necessarily stored in the repo.
    """
    out: dict[str, str] = {}
    if not repo or not Path(repo).is_dir():
        return {"name": "", "email": ""}
    for key, short in (("user.name", "name"), ("user.email", "email")):
        _, text, _ = await _git("config", "--show-origin", "--get", key,
                                cwd=repo, check=False)
        origin = text.splitlines()[0].split("\t", 1)[0].strip() if text.strip() else ""
        out[short] = origin.removeprefix("file:") if origin.startswith("file:") else origin
    return out


def _project_field(project, key: str) -> str:
    if project is None:
        return ""
    if isinstance(project, dict):
        return str(project.get(key) or "").strip()
    return str(getattr(project, key, "") or "").strip()


async def resolve_author(repo: str | Path, project=None) -> tuple[str, str]:
    """Who is the author of automated commits: the project's override, else the
    repository's git user, else Syqenza itself. The committer is always Syqenza
    (see commit_all), so history shows who wrote the change and who committed it."""
    name = _project_field(project, "git_user_name")
    email = _project_field(project, "git_user_email")
    if name and email:
        return name, email
    cfg_name, cfg_email = await git_config_user(repo)
    # A half-filled override is completed from the repo's config, not thrown away.
    name = name or cfg_name
    email = email or cfg_email
    if name or email:
        return name or SYQENZA_NAME, email or SYQENZA_EMAIL
    return SYQENZA_IDENTITY


def _identity_env(author: tuple[str, str] | None,
                  committer: tuple[str, str] | None) -> dict[str, str]:
    """GIT_AUTHOR_*/GIT_COMMITTER_* for one commit/merge. Defaults: Syqenza for both."""
    a_name, a_email = author or SYQENZA_IDENTITY
    c_name, c_email = committer or SYQENZA_IDENTITY
    return {
        "GIT_AUTHOR_NAME": a_name, "GIT_AUTHOR_EMAIL": a_email,
        "GIT_COMMITTER_NAME": c_name, "GIT_COMMITTER_EMAIL": c_email,
    }


async def changed_files(worktree: str) -> list[str]:
    """Paths changed in the worktree (tracked + untracked), for commit messages."""
    if not worktree or not Path(worktree).is_absolute() or not Path(worktree).is_dir():
        return []
    _, out, _ = await _git("status", "--porcelain", cwd=worktree, check=False)
    files: list[str] = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if " -> " in path:  # rename: keep the new name
            path = path.split(" -> ", 1)[1].strip()
        path = path.strip('"')
        if path:
            files.append(path)
    return files


async def commit_all(worktree: str, message: str,
                     author: tuple[str, str] | None = None,
                     committer: tuple[str, str] | None = None) -> str | None:
    """Commits the agent's work in the worktree; returns the SHA, or None when nothing changed.

    Raises GitError when git refused (a hook, a lock): callers go on to merge the branch
    and remove the copy, so a commit that did not happen must never look like one.

    `author` defaults to the project's git user (or Syqenza when the repo has
    none); callers that know a project override pass it explicitly. `git log`
    then shows the human as author and Syqenza as committer.
    """
    if not worktree or not Path(worktree).is_absolute():
        # "" would mean the current directory: the repository of this very app.
        raise GitError(f"not a worktree path: {worktree!r}")
    _, status, _ = await _git("status", "--porcelain", cwd=worktree)
    if not status.strip():
        return None
    await _git("add", "-A", cwd=worktree)
    code, _, _ = await _git("diff", "--cached", "--quiet", cwd=worktree, check=False)
    if code == 0 and not await merge_in_progress(worktree):
        return None                    # e.g. only line endings git normalizes anyway
    if author is None:
        author = await resolve_author(worktree)
    code, out, err = await _git("commit", "-m", message, cwd=worktree, check=False,
                                env=_identity_env(author, committer))
    if code != 0:
        detail = "\n".join(part for part in (err.strip(), out.strip()) if part)
        raise GitError(f"git did not commit the work in {worktree}: {detail[-1200:]}")
    _, sha, _ = await _git("rev-parse", "HEAD", cwd=worktree)
    return sha.strip()


async def keep_on_branch(worktree: str, branch: str) -> None:
    """Make `branch` hold what is checked out in the copy, or raise GitError.

    An agent may switch to a branch of its own in its copy; the merge takes `branch`, so
    commits made elsewhere would be left behind without a word.
    """
    head, tip = await resolve_ref(worktree, "HEAD"), await resolve_ref(worktree, f"refs/heads/{branch}")
    if not head or head == tip:
        return
    if tip:
        code, _, _ = await _git("merge-base", "--is-ancestor", tip, head, cwd=worktree, check=False)
        if code != 0:
            raise GitError(f"the agent left the branch {branch} of its copy for "
                           f"{await current_branch(worktree)}, and both have commits of their own; "
                           f"the work is still in {worktree}")
    await _git("update-ref", f"refs/heads/{branch}", head, cwd=worktree)


async def holds_unmerged_work(repo: str, dest: str | Path, branch: str, base: str) -> bool:
    """Would making a new copy at `dest` on `branch` destroy work that is not in `base`?"""
    if await resolve_ref(repo, f"refs/heads/{branch}"):
        code, _, _ = await _git("merge-base", "--is-ancestor", f"refs/heads/{branch}", base,
                                cwd=repo, check=False)
        if code != 0:
            return True
    return Path(dest).is_dir() and not (await is_clean(str(dest)))[0]


def _split(out: str) -> list[str]:
    return [name for name in out.split("\0") if name]


async def commits_since(repo: str, base: str, ref: str = "HEAD") -> tuple[list[dict], list[str]]:
    """(commits without merges, oldest first; changed files) of `base..ref`."""
    _, log_out, _ = await _git("log", "--no-merges", "--reverse", "--format=%h%x09%s",
                               f"{base}..{ref}", "--", cwd=repo, check=False)
    _, names, _ = await _git("diff", "--name-only", "--no-renames", "-z", base, ref, "--",
                             cwd=repo, check=False)
    commits = [dict(zip(("sha", "subject"), line.split("\t", 1), strict=False))
               for line in log_out.splitlines() if "\t" in line]
    return commits, _split(names)


MAX_SNAPSHOT = 5000


async def snapshot(path: str) -> dict:
    """What a checkout looks like now, for `changed_since`: its commit and a mark per
    uncommitted file."""
    _, out, _ = await _git("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all",
                           cwd=path)
    files: dict[str, str] = {}
    for entry in _split(out)[:MAX_SNAPSHOT]:
        name = entry[3:]
        try:
            stat = os.lstat(Path(path) / name)
            files[name] = f"{stat.st_size}:{stat.st_mtime_ns}"
        except OSError:
            files[name] = "gone"
    return {"head": await resolve_ref(path, "HEAD") or "", "files": files}


async def changed_since(path: str, before: dict) -> list[str]:
    """Files of a checkout that changed after `before`, committed or not."""
    now = await snapshot(path)
    old, new = before["files"], now["files"]
    changed = {name for name in {*old, *new} if old.get(name) != new.get(name)}
    if before["head"] and now["head"] and before["head"] != now["head"]:
        changed |= set((await commits_since(path, before["head"], now["head"]))[1])
    return sorted(changed)


# Left behind by tools in any project: nobody misses them in the next step.
_NOISE = re.compile(r"(^|/)(__pycache__|node_modules|\.?venv|env|dist|build|target|coverage|htmlcov|"
                    r"\.[\w-]*cache|\.coverage[^/]*|\.idea|\.vscode|\.DS_Store|[^/]+\.egg-info|"
                    r"[^/]+\.py[co]|[^/]+\.log)(/|$)")


def _ignores_itself(folder: Path) -> bool:
    """A folder of files the app copied in (see `capabilities.keep_out_of_git`)."""
    try:
        return (folder / ".gitignore").read_text(encoding="utf-8").strip() == "*"
    except (OSError, UnicodeDecodeError):
        return False


async def ignored_files(worktree: str) -> list[str]:
    """Files in a copy that git ignores, so no commit carries them on (tool caches left out)."""
    _, out, _ = await _git("ls-files", "--others", "--ignored", "--exclude-standard", "--directory",
                           "-z", cwd=worktree, check=False)
    root = Path(worktree)
    found = []
    for name in _split(out):
        path = root / name
        folders = [path, *path.parents][:len(Path(name).parts)]
        if _NOISE.search(name) or any(_ignores_itself(folder) for folder in folders):
            continue
        if path.is_dir() and all(child.is_dir() and _ignores_itself(child) for child in path.iterdir()):
            continue
        found.append(name)
    return sorted(found)


async def remove_worktree(repo: str, path: str) -> None:
    root = await repo_root(repo)
    if root:
        await _git("worktree", "remove", "--force", path, cwd=root, check=False)
        await _git("worktree", "prune", cwd=root, check=False)
    shutil.rmtree(path, ignore_errors=True)


async def branch_is_ancestor(branch: str, worktree: str) -> bool:
    """True when `branch`'s tip is already contained in the worktree's HEAD —
    the idempotency check for integrating an agent's worktree into the run's."""
    code, _, _ = await _git("merge-base", "--is-ancestor", branch, "HEAD",
                            cwd=worktree, check=False)
    return code == 0


async def merge_in_progress(path: str) -> bool:
    """True while a merge is open in `path` (MERGE_HEAD present)."""
    code, out, _ = await _git("rev-parse", "--git-path", "MERGE_HEAD",
                              cwd=path, check=False)
    if code != 0 or not out.strip():
        return False
    candidate = Path(out.strip())
    if not candidate.is_absolute():
        candidate = Path(path) / candidate
    return candidate.exists()


async def conflicted_files(cwd: str) -> list[str]:
    """Paths with unresolved merge conflicts (empty when no merge is open)."""
    # quotepath=off: non-ASCII names (ł, ż, ó…) come out verbatim, not as
    # octal escapes that would never match the file on disk.
    _, names, _ = await _git("-c", "core.quotepath=off", "diff", "--name-only",
                             "--diff-filter=U", cwd=cwd, check=False)
    return [name for name in names.splitlines() if name.strip()]


async def _merge_failure(cwd: str, out: str, err: str) -> str:
    """A merge failure worth showing: git prints the conflict report on
    stdout, not stderr, so reading stderr alone leaves an empty message.
    Collect the conflicted files before the caller aborts the merge."""
    lines = ["git merge failed (conflicts?)"]
    files = await conflicted_files(cwd)
    if files:
        lines.append("Conflicted files:\n" + "\n".join(files))
    detail = "\n".join(part for part in (out.strip(), err.strip()) if part)
    if detail:
        lines.append(detail[-1200:])
    if not files and not detail:
        # Never show a bare header: fall back to the working-tree state, and
        # say so explicitly when git gave us nothing at all.
        _, status, _ = await _git("status", "--short", cwd=cwd, check=False)
        if status.strip():
            lines.append("Working tree:\n" + status.strip()[:1200])
        else:
            lines.append("(git reported no conflicts and no output)")
    return "\n".join(lines)


async def merge_into_worktree(target_worktree: str, branch: str, message: str,
                              keep_conflict: bool = False,
                              author: tuple[str, str] | None = None,
                              committer: tuple[str, str] | None = None) -> str:
    """Merges `branch` into another worktree (e.g. an agent's worktree into the
    run's). The target must be clean; on conflict the merge is aborted and a
    GitError is raised, leaving the target untouched. With `keep_conflict`
    the merge is left open (MERGE_HEAD + markers) and MergeConflict is
    raised instead, so a human resolver can finish it."""
    clean, dirty = await is_clean(target_worktree)
    if not clean:
        raise GitError(f"the target worktree has uncommitted changes:\n{dirty[:400]}")
    code, _, err = await _git("rev-parse", "--verify", branch,
                              cwd=target_worktree, check=False)
    if code != 0:
        raise GitError(f"no branch {branch} in the repository: {err.strip()}")
    if author is None:
        author = await resolve_author(target_worktree)
    code, out, err = await _git("merge", "--no-ff", "-m", message, branch,
                                cwd=target_worktree, check=False,
                                env=_identity_env(author, committer))
    if code != 0:
        files = await conflicted_files(target_worktree)
        if keep_conflict and files:
            raise MergeConflict(await _merge_failure(target_worktree, out, err), files)
        message = await _merge_failure(target_worktree, out, err)
        with contextlib.suppress(Exception):
            await _git("merge", "--abort", cwd=target_worktree, check=False)
        raise GitError(message)
    return out.strip()


async def is_clean(path: str) -> tuple[bool, str]:
    """Is the working tree clean (no uncommitted changes)?"""
    code, out, _ = await _git("status", "--porcelain", cwd=path, check=False)
    return code == 0 and not out.strip(), out.strip()


async def current_branch(path: str) -> str:
    _, out, _ = await _git("rev-parse", "--abbrev-ref", "HEAD", cwd=path, check=False)
    return out.strip()


async def merge_branch(repo: str, branch: str, message: str,
                       squash: bool = False,
                       target_branch: str | None = None,
                       switch: bool = False,
                       keep_conflict: bool = False,
                       author: tuple[str, str] | None = None,
                       committer: tuple[str, str] | None = None) -> str:
    """Merges the worktree branch into the base repository (fast, with safeguards).

    With `target_branch` the merge must land on that branch: merging into
    whatever happens to be checked out would put the run's changes on the
    wrong branch. By default that means refusing when the repository is
    elsewhere; with `switch` (a human clicked merge and named the target)
    the repository is checked out on the target first, and any uncommitted
    work is stashed aside and put back afterwards instead of blocking.
    """
    root = await repo_root(repo)
    if not root:
        raise GitError(f"{repo} is not a git repository")
    clean, dirty = await is_clean(root)
    stashed = False
    if not clean:
        if not switch:
            raise GitError("The repository has uncommitted changes — save them first "
                           f"or stash them (`git stash`).\n{dirty[:400]}")
        # A human clicked merge with a dirty tree: set the uncommitted work
        # aside, merge on a clean tree, and put it back afterwards. The
        # stash entry survives a failed pop, so nothing is ever lost.
        code, _, err = await _git("stash", "push", "-u",
                                  "-m", "syqenza: uncommitted changes before merge",
                                  cwd=root, check=False)
        if code != 0:
            raise GitError("The repository has uncommitted changes and they "
                           f"could not be stashed: {err.strip()[:300]}")
        stashed = True
    if target_branch:
        current = await current_branch(root)
        if current != target_branch:
            if not switch:
                raise GitError(f"the repository is on '{current}', not '{target_branch}' "
                               f"— switch branches first")
            # A target that does not exist yet is created from the current
            # HEAD — a new feature branch is the common case, not an error.
            exists = (await _git("rev-parse", "--verify", f"refs/heads/{target_branch}",
                                 cwd=root, check=False))[0] == 0
            if exists:
                code, _, err = await _git("checkout", target_branch, cwd=root, check=False)
            else:
                code, _, err = await _git("checkout", "-b", target_branch,
                                          cwd=root, check=False)
            if code != 0:
                raise GitError(f"nie można przełączyć na gałąź '{target_branch}': "
                               f"{err.strip()[:300]}")
    code, out, err = await _git("rev-parse", "--verify", branch, cwd=root, check=False)
    if code != 0:
        raise GitError(f"no branch {branch} in the repository: {err.strip()}")
    if author is None:
        author = await resolve_author(root)
    env = _identity_env(author, committer)
    if squash:
        code, out, err = await _git("merge", "--squash", branch,
                                    cwd=root, check=False, env=env)
        if code == 0:
            # --squash creates no commit — we make one ourselves so the change is visible in history
            await _git("commit", "-m", message, cwd=root, check=False, env=env)
    else:
        code, out, err = await _git("merge", "--no-ff", "-m", message, branch,
                                    cwd=root, check=False, env=env)
    if code != 0:
        files = await conflicted_files(root)
        if keep_conflict and files:
            # Leave the merge in progress for the resolver: markers stay in
            # the working tree and `MERGE_HEAD` names the incoming branch.
            # The stashed work stays in the stash until the conflict is done.
            note = ("\nUncommitted changes were stashed as "
                    "'syqenza: uncommitted changes before merge' — pop them "
                    "after resolving the merge.") if stashed else ""
            raise MergeConflict(await _merge_failure(root, out, err) + note, files)
        message = await _merge_failure(root, out, err)
        with contextlib.suppress(Exception):
            await _git("merge", "--abort", cwd=root, check=False)
        if stashed:
            await _git("stash", "pop", cwd=root, check=False)
        raise GitError(message)
    if stashed:
        code, _, err = await _git("stash", "pop", cwd=root, check=False)
        if code != 0:
            return (out.strip()
                    + "\nUncommitted changes are still in the stash "
                      "('syqenza: uncommitted changes before merge') — "
                      "the pop conflicted; resolve it by hand.")
    return out.strip()
