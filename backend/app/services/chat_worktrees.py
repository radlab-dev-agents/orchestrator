"""One separate copy for a whole conversation, so a turn finds what the last one did.

Every turn used to start in a new copy of the project's HEAD: what the agent wrote a
moment ago was in another folder, and the paths it remembered led to the old one.

* The next turn of a conversation stays in the folder and on the branch of the turn before
  it. That turn's work is committed first, so each turn still shows its own changes.
* A conversation that branches off gets a copy of its own, which begins with the files as
  they were after the turn it branches from.
* Once everything is merged into the project, the copy moves on to the project's HEAD.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from ..models import Agent, ChatSession, Project, Turn
from . import chat_branches, commit_msg, worktrees

log = logging.getLogger("syqenza.chat_worktrees")

_BUSY = ("queued", "running", "waiting_approval", "waiting")


class WorkNotSaved(worktrees.GitError):
    """The turn must not start: it would begin without the work before it."""


@dataclass
class Copy:
    path: str
    branch: str
    repo_root: str
    moved_from: str = ""        # the folder that earlier messages talk about


async def commit_text(db, turn: Turn, repo: str) -> tuple[str, tuple[str, str]]:
    """(message, author) of the commit with a chat turn's work."""
    session = await db.get(ChatSession, turn.session_id)
    project = await db.get(Project, session.project_id) if session and session.project_id else None
    agent = await db.get(Agent, session.agent_id) if session and session.agent_id else None
    return await commit_msg.build_worktree_commit(
        db, repo=repo, project=project, worktree=turn.worktree_path or "",
        flow_name="chat", node_label="chat turn", node_key=f"turn-{turn.id[:8]}",
        agent_name=agent.name if agent else "", summary=turn.result_text or "",
        run_id=turn.id, prompt=turn.prompt or "")


async def _last_with_copy(db, turn: Turn) -> Turn | None:
    """The nearest earlier turn of this conversation that had a copy of its own."""
    origin = (turn.output or {}).get("forked_from_turn")
    current, seen = turn, {turn.id}
    while True:
        parent = await chat_branches.parent_of(db, current)
        if parent is None and current is turn and origin:
            parent = await db.get(Turn, origin)          # a chat forked from another chat
        if parent is None or parent.id in seen:
            return None
        if parent.worktree_path and parent.worktree_branch not in (None, "", "(detached)"):
            return parent
        seen.add(parent.id)
        current = parent


async def _inside(commit: str, ref: str, repo: str) -> bool:
    code, _, _ = await worktrees._git("merge-base", "--is-ancestor", commit, ref, cwd=repo, check=False)
    return code == 0


async def _save(scope, previous: Turn, root: str) -> str:
    """Commit what the previous turn left in its copy; the commit its work ends at."""
    path, branch = previous.worktree_path, previous.worktree_branch
    if files := await worktrees.conflicted_files(path):
        raise worktrees.GitError("a merge with conflicts is open there: " + ", ".join(files[:10]))
    async with scope() as db:
        message, author = await commit_text(db, previous, root)
    await worktrees.commit_all(path, message, author=author)
    await worktrees.keep_on_branch(path, branch)
    head = await worktrees.resolve_ref(path, "HEAD") or ""
    async with scope() as db:
        row = await db.get(Turn, previous.id)
        if row is not None and not (row.output or {}).get("commit"):
            row.output = {**(row.output or {}), "commit": head}
    return head


async def continue_from(scope, turn_id: str, folder: str) -> Copy | None:
    """The copy this chat turn goes on in; None when there is nothing to go on from."""
    async with scope() as db:
        turn = await db.get(Turn, turn_id)
        previous = await _last_with_copy(db, turn) if turn else None
        if previous is None:
            return None
        same = (previous.session_id, previous.branch_id) == (turn.session_id, turn.branch_id)
    root = await worktrees.repo_root(folder)
    recorded = (previous.output or {}).get("base_root")
    if not root or (recorded and Path(recorded).resolve() != Path(root).resolve()):
        return None                                     # the chat moved to another project
    path, branch = previous.worktree_path, previous.worktree_branch
    commit = (previous.output or {}).get("commit") or ""
    top = await worktrees.repo_root(path) if Path(path).is_dir() else None
    live = bool(top) and Path(top).resolve() == Path(path).resolve()
    saved = False
    if live and previous.status not in _BUSY and (same or not commit):
        try:
            head = await _save(scope, previous, root)
            commit, saved = commit or head, True
        except worktrees.GitError as exc:
            if not same:
                raise WorkNotSaved("the work of the turn this conversation branches from could not be "
                                   f"saved, so it would be missing here: {exc}") from exc
            log.warning("turn %s: going on with uncommitted work in %s: %s", turn_id, path, exc)
    if same and live:
        project_head = await worktrees.resolve_ref(root, "HEAD")
        if saved and project_head and await _inside("HEAD", project_head, path):
            await worktrees._git("merge", "--ff-only", project_head, cwd=path, check=False)
        return Copy(path, branch, root)
    begin = (commit and await worktrees.resolve_ref(root, commit)) \
        or await worktrees.resolve_ref(root, f"refs/heads/{branch}")
    if not begin:
        return None                                     # its branch was deleted
    made = await worktrees.create_worktree(
        folder, turn_id, base_ref="HEAD" if await _inside(begin, "HEAD", root) else begin)
    return Copy(made.path, made.branch, made.repo_root, path)


def moved_note(path: str, moved_from: str) -> str:
    return (f"[Your working directory is now {path}. It holds the work of this conversation so far; "
            f"earlier messages may name it as {moved_from} — do not use that folder.]")
