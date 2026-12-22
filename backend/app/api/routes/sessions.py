"""Chat sessions and turns (the queue feeds the runner).

A session belongs to a project (`project_id`) or is a global chat without one —
the browser's project context decides which one a new session becomes (the UI
always sends `project_id` explicitly; API clients may omit it and inherit the
agent's legacy project, or send null for a chat without a project).
"""
from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from fastapi import APIRouter, File, HTTPException, UploadFile

from ...config import settings
from ...db import session_scope
from ...models import Agent, Artifact, ChatSession, Project, RunEvent, Turn
from ...realtime import bus
from ...runner import runner
from ...services import worktrees
from ...services.capabilities import (
    MAX_UPLOAD_BYTES,
    MAX_VAR_VALUE,
    MAX_VARS,
    VAR_PATTERN,
    CapabilityError,
    compute_review,
    extract_keys,
    missing_keys,
    output_instructions,
    render_prompt,
    review_instructions,
    safe_folder,
    upload_root,
)
from .common import _log, _rows
from .schemas import MergeIn, SessionIn, SessionPatchIn, SessionVarsIn, TurnIn, TurnPatchIn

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


async def _artifacts_for(db, turn_ids: list[str]) -> dict[str, list[dict]]:
    """Attachments, verdicts and extracts of the given turns, grouped by turn."""
    if not turn_ids:
        return {}
    rows = (await db.execute(
        sa.select(Artifact).where(Artifact.turn_id.in_(turn_ids))
        .order_by(Artifact.created_at))).scalars().all()
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row.turn_id, []).append(
            {"kind": row.kind, "path": row.path, "meta": row.meta or {}})
    return grouped


@router.get("/sessions/{session_id}")
async def get_session(session_id: str):
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        agent = await db.get(Agent, session.agent_id)
        turns = (await db.execute(sa.select(Turn).where(Turn.session_id == session_id)
                                  .order_by(Turn.seq))).scalars().all()
        artifacts = await _artifacts_for(db, [t.id for t in turns])
        rows = []
        for turn in turns:
            item = _rows(turn)
            item["artifacts"] = artifacts.get(turn.id, [])
            rows.append(item)
        return {
            "session": _rows(session),
            "agent": _rows(agent) if agent else None,
            "turns": rows,
        }


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str):
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        await db.delete(session)
        return {"ok": True}


@router.post("/sessions/{session_id}/uploads")
async def upload_attachment(session_id: str, file: UploadFile = File(...)):
    """Stage one file for an ingest-capable agent (multipart, ≤ 20 MB).

    The bytes wait under `data/uploads/{session_id}/` until the turn is queued;
    `create_turn` links them to the turn and the runner copies them into the
    working directory right before the engine starts.
    """
    async with session_scope() as db:
        if not await db.get(ChatSession, session_id):
            raise HTTPException(404, "session does not exist")
    original = Path(file.filename or "attachment").name       # no paths, ever
    original = re.sub(r"[^\w.\- ]+", "_", original).strip() or "attachment"
    original = original[:120]
    stored = f"{uuid4().hex[:10]}-{original}"
    destination = upload_root() / session_id / stored
    destination.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    with destination.open("wb") as handle:
        while chunk := await file.read(1 << 16):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                handle.close()
                destination.unlink(missing_ok=True)
                raise HTTPException(413, "attachment is larger than 20 MB")
            handle.write(chunk)
    return {"id": stored, "name": original, "size": size}


@router.patch("/sessions/{session_id}/vars")
async def update_session_vars(session_id: str, body: SessionVarsIn):
    """The `[[KEY]]` map of the session — a full replace (the modal owns it)."""
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        cleaned: dict[str, str] = {}
        for key, value in list(body.vars.items())[:MAX_VARS]:
            if not VAR_PATTERN.fullmatch(f"[[{key}]]"):
                raise HTTPException(422, f"invalid variable name: {key!r} — "
                                        "use letters, digits and underscores")
            cleaned[key] = str(value)[:MAX_VAR_VALUE]
        session.vars = cleaned
        _log(db, "session.vars_updated", "session", session_id,
             {"keys": sorted(cleaned)})
        await db.flush()
        return {"vars": session.vars}


@router.post("/sessions/{session_id}/turns")
async def create_turn(session_id: str, body: TurnIn):
    """Queues a turn. While another turn of the session runs, this one waits:
    the dispatcher defers jobs of a busy session (`_claim_next`), so the queue
    in the UI is the queue in the database — a restart keeps it.

    The agent's capabilities are applied here, once, at queue time: `[[KEY]]`
    variables are bound from the session map (a missing key refuses the turn),
    review mode computes the diff and appends its instructions, a structured
    schema rides along on the turn, and staged attachments are validated and
    hinted — the runner delivers the bytes once the workspace exists.
    """
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        agent = await db.get(Agent, session.agent_id) if session.agent_id else None
        caps = (agent.capabilities or {}) if agent is not None else {}
        prompt = body.prompt

        # --- review: the diff is computed now, against the shared directory
        # (a worktree made later for this turn checks out the same commit).
        auto: dict[str, str] = {}
        review_cfg = caps.get("review") or {}
        if review_cfg:
            base_dir = (session.working_dir or
                        (agent.working_dir if agent is not None else "") or "").strip()
            if not base_dir and session.project_id:
                project = await db.get(Project, session.project_id)
                base_dir = project.root_path if project else ""
            try:
                auto = await compute_review(
                    base_dir, str(review_cfg.get("base") or "main"))
            except CapabilityError as exc:
                raise HTTPException(400, f"review mode: {exc}") from None

        # --- input_vars: refuse an unbound [[KEY]] instead of shipping it raw
        referenced = extract_keys(prompt)
        if caps.get("input_vars"):
            missing = missing_keys(prompt, session.vars or {}, auto)
            if missing:
                raise HTTPException(
                    400, "unbound prompt variable(s): "
                    + ", ".join(f"[[{key}]]" for key in missing)
                    + " — set them in the session's variables (the button "
                      "next to the prompt)")
        if referenced or auto:
            prompt = render_prompt(prompt, dict(session.vars or {}, **auto))

        # --- review: the diff rides along even when the prompt never says [[DIFF]]
        if review_cfg:
            if "DIFF" not in referenced:
                prompt += (f'\n\n<diff base="{auto["BASE"]}..HEAD">\n'
                           f"{auto['DIFF']}\n</diff>")
            prompt += review_instructions(auto["BASE"], auto["HEAD"])

        # --- output: the schema rides on the turn (native where supported,
        # an instruction block everywhere else) and fills the session map later.
        schema = (caps.get("output") or {}).get("schema")
        if isinstance(schema, dict):
            prompt += output_instructions(schema)

        # --- ingest: the uploads must exist now; the bytes move at run time.
        hints: list[str] = []
        staged: list[tuple[str, dict]] = []
        if body.attachment_ids:
            if not caps.get("ingest"):
                raise HTTPException(400, "this agent does not accept attachments "
                                        "— enable attachments on the agent "
                                        "definition")
            if agent is not None and agent.runner_id:
                raise HTTPException(400, "attachments are not supported for "
                                        "agents on a remote machine (yet)")
            try:
                folder = safe_folder((caps.get("ingest") or {}).get("folder") or "")
            except CapabilityError as exc:
                raise HTTPException(422, f"invalid attachment folder: {exc}") from None
            for attachment_id in body.attachment_ids:
                if (Path(attachment_id).name != attachment_id
                        or not re.fullmatch(r"[\w.\-]{1,140}", attachment_id)):
                    raise HTTPException(400, f"bad attachment id: {attachment_id}")
                source = upload_root() / session_id / attachment_id
                if not source.is_file():
                    raise HTTPException(400, f"attachment not found: {attachment_id}")
                original = attachment_id.split("-", 1)[-1]
                hints.append(f"[attachment] {folder}/{original}" if folder
                             else f"[attachment] {original}")
                staged.append((attachment_id, {
                    "name": original, "folder": folder,
                    "size": source.stat().st_size}))
        if hints:
            prompt = prompt.rstrip() + "\n\n" + "\n".join(hints)

        last = (await db.execute(sa.select(Turn.seq).where(Turn.session_id == session_id)
                                 .order_by(Turn.seq.desc()).limit(1))).scalar()
        turn = Turn(session_id=session_id, seq=(last or 0) + 1, prompt=prompt,
                    status="queued", working_dir=session.working_dir,
                    output_schema=schema if isinstance(schema, dict) else None)
        db.add(turn)
        await db.flush()
        artifacts = []
        for attachment_id, meta in staged:
            db.add(Artifact(turn_id=turn.id, kind="attachment",
                            path=str(upload_root() / session_id / attachment_id),
                            meta=meta))
            artifacts.append({"kind": "attachment", "path": "", "meta": meta})
        await db.flush()
        turn_row = _rows(turn)
        if artifacts:
            turn_row["artifacts"] = artifacts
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
        item = _rows(turn)
        item["artifacts"] = (await _artifacts_for(db, [turn.id])).get(turn.id, [])
        return item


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
