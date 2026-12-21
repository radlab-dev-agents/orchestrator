"""Chat sessions and turns (the queue feeds the runner).

A session belongs to a project (`project_id`) or is a global chat without one —
the browser's project context decides which one a new session becomes (the UI
always sends `project_id` explicitly; API clients may omit it and inherit the
agent's legacy project, or send null for a chat without a project).
"""
from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...config import settings
from ...db import session_scope
from ...models import Agent, ChatSession, Project, RunEvent, Turn
from ...realtime import bus
from ...runner import runner
from ...services import worktrees
from .common import _log, _rows
from .schemas import MergeIn, SessionIn, SessionPatchIn, TurnIn, TurnPatchIn

router = APIRouter()


# --------------------------------------------------------------------------- #
#  Sessions and turns
# --------------------------------------------------------------------------- #
@router.get("/sessions")
async def list_sessions(agent_id: str | None = None, limit: int = 100,
                        origin: str = "chat", project_id: str | None = None):
    """`project_id` — a project id, or the literal `global` for chats without a
    project; absent = every session (the old behaviour)."""
    async with session_scope() as db:
        stmt = sa.select(ChatSession).order_by(ChatSession.updated_at.desc()).limit(limit)
        if origin and origin != "all":
            stmt = stmt.where(ChatSession.origin == origin)
        if agent_id:
            stmt = stmt.where(ChatSession.agent_id == agent_id)
        if project_id == "global":
            stmt = stmt.where(ChatSession.project_id.is_(None))
        elif project_id:
            stmt = stmt.where(ChatSession.project_id == project_id)
        rows = (await db.execute(stmt)).scalars().all()
        return [_rows(s) for s in rows]


@router.post("/sessions")
async def create_session(body: SessionIn):
    """Create a session. The project comes from the body when the key is present
    (an explicit null = a global chat); when the key is omitted the agent's
    legacy project is inherited. In a project the working directory defaults to
    the project's default cwd.
    """
    async with session_scope() as db:
        agent = await db.get(Agent, body.agent_id)
        if not agent:
            raise HTTPException(404, "agent does not exist")
        if "project_id" in body.model_fields_set:
            project_id = body.project_id
        else:
            project_id = agent.project_id        # legacy clients inherit the agent's project
        project = await db.get(Project, project_id) if project_id else None
        if project_id and project is None:
            raise HTTPException(422, "the project does not exist")
        # Scope of the agent: one bound to a project works only inside it —
        # a global chat or another project's session may not pick it up.
        if agent.project_id and (project is None or project.id != agent.project_id):
            raise HTTPException(400, "this agent belongs to another project — "
                                    "use a global agent or the agent's own project")
        isolate = agent.isolate_worktree if body.isolate_worktree is None else body.isolate_worktree
        default_dir = (project.default_cwd or project.root_path) if project else ""
        session = ChatSession(
            agent_id=agent.id, project_id=project.id if project else None,
            title=body.title, isolate_worktree=isolate,
            working_dir=body.working_dir or default_dir or agent.working_dir or "")
        db.add(session)
        _log(db, "session.created", "session", session.id,
             {"agent": agent.name, "project": project.name if project else None})
        await db.flush()
        return _rows(session)


@router.patch("/sessions/{session_id}")
async def update_session(session_id: str, body: SessionPatchIn):
    """Change a chat's settings — including whether it works in a worktree.

    `isolate_worktree` is read when the *next* turn resolves its working directory
    (`Runner._resolve_cwd`), so flipping it on a running session takes effect
    immediately for everything that has not started yet.
    """
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        changes = {key: value for key, value in body.model_dump(exclude_unset=True).items()
                   if value is not None}
        if not changes:
            return _rows(session)
        for key, value in changes.items():
            setattr(session, key, value)
        _log(db, "session.updated", "session", session.id, changes)
        await db.flush()
        return _rows(session)


@router.get("/sessions/{session_id}")
async def get_session(session_id: str):
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        agent = await db.get(Agent, session.agent_id)
        turns = (await db.execute(sa.select(Turn).where(Turn.session_id == session_id)
                                  .order_by(Turn.seq))).scalars().all()
        return {
            "session": _rows(session),
            "agent": _rows(agent) if agent else None,
            "turns": [_rows(t) for t in turns],
        }


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str):
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        await db.delete(session)
        return {"ok": True}


@router.post("/sessions/{session_id}/turns")
async def create_turn(session_id: str, body: TurnIn):
    """Queues a turn. While another turn of the session runs, this one waits:
    the dispatcher defers jobs of a busy session (`_claim_next`), so the queue
    in the UI is the queue in the database — a restart keeps it."""
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        last = (await db.execute(sa.select(Turn.seq).where(Turn.session_id == session_id)
                                 .order_by(Turn.seq.desc()).limit(1))).scalar()
        turn = Turn(session_id=session_id, seq=(last or 0) + 1, prompt=body.prompt,
                    status="queued", working_dir=session.working_dir)
        db.add(turn)
        await db.flush()
        turn_row = _rows(turn)
    await runner.enqueue_turn(turn_row["id"])
    await bus.publish("global", {"kind": "turn.queued", "turn_id": turn_row["id"],
                                 "session_id": session_id})
    return turn_row


@router.patch("/turns/{turn_id}")
async def patch_turn(turn_id: str, body: TurnPatchIn):
    """Edit the prompt of a turn that has not started yet.

    Only a `queued` turn may change: once the CLI ran, its input is history (and
    part of the engine-side transcript). Editing a running turn is refused so the
    transcript and the process can never disagree.
    """
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        if turn.status != "queued":
            raise HTTPException(409, "only a queued turn can be edited "
                                    "(the turn has already started)")
        turn.prompt = body.prompt
        _log(db, "turn.prompt_edited", "turn", turn_id)
        await db.flush()
        return _rows(turn)


@router.get("/search")
async def search(q: str = "", limit: int = 30, project_id: str | None = None):
    """Full-text search over transcripts (prompt + answer of every turn)."""
    from ...services.search import search_turns
    async with session_scope() as db:
        return await search_turns(db, q, limit=limit, project_id=project_id)


@router.get("/turns/{turn_id}")
async def get_turn(turn_id: str):
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if not turn:
            raise HTTPException(404, "turn does not exist")
        return _rows(turn)


@router.get("/turns/{turn_id}/events")
async def get_events(turn_id: str, since: int = 0, limit: int = 5000):
    async with session_scope() as db:
        rows = (await db.execute(sa.select(RunEvent)
                                 .where(RunEvent.turn_id == turn_id, RunEvent.seq > since)
                                 .order_by(RunEvent.seq).limit(limit))).scalars().all()
        return [_rows(e) for e in rows]


@router.post("/turns/{turn_id}/retry")
async def retry_turn(turn_id: str):
    """Retries a turn (e.g. after the connection to a remote machine dropped)."""
    async with session_scope() as s:
        turn = await s.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        if turn.status in ("queued", "running", "waiting"):
            raise HTTPException(409, "the turn is already running")
        turn.status = "queued"
        turn.error = ""
        turn.started_at = None
        turn.finished_at = None
        _log(s, "turn.retry", "turn", turn_id)
    await runner.enqueue_turn(turn_id)
    return {"ok": True, "turn_id": turn_id}


@router.post("/turns/{turn_id}/merge")
async def merge_turn(turn_id: str, body: MergeIn | None = None):
    """Merges the worktree branch of this turn into the project repository."""
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        branch = turn.worktree_branch
        base_root = (turn.output or {}).get("base_root")
        if not branch or branch == "(detached)":
            raise HTTPException(400, "this turn has no branch to merge "
                                    "(work without isolation, a remote machine, or no worktree was created)")
        if not base_root:
            session = await db.get(ChatSession, turn.session_id)
            project = await db.get(Project, session.project_id) if session and \
                session.project_id else None
            base_root = project.root_path if project else ""
        if not base_root:
            raise HTTPException(400, "cannot tell which repository to merge into")
        payload = body or MergeIn()
        worktree_path = turn.worktree_path
    message = payload.message or f"Orchestrator: changes from turn {turn_id[:8]}"
    committed = None
    if worktree_path and Path(worktree_path).is_dir():
        # The agent usually leaves changes uncommitted — save them on the branch first.
        committed = await worktrees.commit_all(worktree_path, message)
    try:
        output = await worktrees.merge_branch(base_root, branch, message,
                                              squash=payload.squash)
    except worktrees.GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    async with session_scope() as db:
        _log(db, "turn.merged", "turn", turn_id, {"branch": branch, "commit": committed})
    return {"ok": True, "branch": branch, "repo": base_root, "commit": committed,
            "output": output[:2000]}


@router.post("/turns/{turn_id}/cancel")
async def cancel_turn(turn_id: str):
    live = await runner.request_cancel(turn_id)
    return {"ok": True, "signalled_process": live}


@router.get("/turns/{turn_id}/diff")
async def turn_diff(turn_id: str):
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if not turn:
            raise HTTPException(404, "turn does not exist")
        patch = ""
        if turn.diff_patch_path and Path(turn.diff_patch_path).exists():
            patch = Path(turn.diff_patch_path).read_text(encoding="utf-8", errors="replace")
        return {"stat": turn.diff_stat, "patch": patch,
                "worktree": turn.worktree_path, "log": turn.log_path}


@router.get("/turns/{turn_id}/log")
async def turn_log(turn_id: str):
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if not turn:
            raise HTTPException(404, "turn does not exist")

        # The runner only stores log_path on finalization. While a turn is running,
        # its local JSONL log already exists at this deterministic path.
        candidates = ([Path(turn.log_path)] if turn.log_path else [])
        candidates.append(settings.logs_dir / f"{turn_id}.jsonl")
        log_path = next((path for path in candidates if path.is_file()), None)
        if log_path is None:
            raise HTTPException(404, "log is not available yet")
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise HTTPException(500, f"could not read log: {exc}") from exc
        return {"path": str(log_path), "content": text[-200_000:]}
