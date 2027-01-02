"""Chat sessions and turns (the queue feeds the runner).

A session belongs to a project (`project_id`) or is a global chat without one —
the browser's project context decides which one a new session becomes (the UI
always sends `project_id` explicitly; API clients may omit it and inherit the
agent's legacy project, or send null for a chat without a project).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
from pathlib import Path
from typing import Annotated
from uuid import uuid4

import sqlalchemy as sa
from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from ...config import settings
from ...db import session_scope
from ...engines.base import THINKING_TICK
from ...flows.engine import RerunError, apply_rerun
from ...models import (
    Agent,
    Approval,
    Artifact,
    ChatBranch,
    ChatSession,
    Flow,
    FlowRun,
    NodeRun,
    PlanRun,
    Project,
    RunEvent,
    Turn,
)
from ...realtime import bus
from ...runner import runner
from ...services import chat_branches as branches
from ...services import chat_flow, chat_worktrees, commit_msg, flow_draft, worktrees
from ...services import tags as tag_svc
from ...services.capabilities import (
    IMAGE_TYPES,
    MAX_ATTACHMENTS,
    MAX_UPLOAD_BYTES,
    MAX_VAR_VALUE,
    MAX_VARS,
    VAR_PATTERN,
    CapabilityError,
    UnboundVarsError,
    attachment_hints,
    is_image_name,
    planned_attachment,
    prepare_prompt,
    remember_upload_dir,
    safe_folder,
    safe_name,
    safe_upload_path,
    takes_files,
    upload_dir_of,
    upload_root,
    validate_image_header,
)
from ...services.marks import archived_run_sessions, only_archived, with_marks
from ...services.run_cleanup import collect_delete_impact, purge_artifacts
from ...services.search import forget_turns
from .common import _log, _rows
from .schemas import (
    BranchIn,
    BulkDeleteIn,
    ChatFlowIn,
    FlowIn,
    ForkSessionIn,
    MergeIn,
    PinIn,
    RegenerateIn,
    SessionIn,
    SessionPatchIn,
    SessionVarsIn,
    TurnIn,
    TurnPatchIn,
)
from .tags import embed_many, embed_tags, filter_by_tags, purge_entity_tags, require_tag_ids, set_entity_tags

router = APIRouter()
log = logging.getLogger("syqenza.sessions")

ACTIVE_TURNS = ("queued", "running", "waiting_approval")


# --------------------------------------------------------------------------- #
#  Sessions and turns
# --------------------------------------------------------------------------- #
@router.get("/sessions")
async def list_sessions(agent_id: str | None = None, limit: int = 100,
                        origin: str = "chat", project_id: str | None = None,
                        tag_ids: list[str] | None = Query(default=None),
                        archived: bool | None = None):
    # A direct coroutine call sees the Query default, not None.
    if not isinstance(tag_ids, list):
        tag_ids = None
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
        if archived is False and origin == "flow":
            # The chats of an archived run leave with it.
            stmt = stmt.where(ChatSession.id.not_in(archived_run_sessions()))
        if tag_ids is not None:
            stmt = await filter_by_tags(db, stmt, "session", tag_ids)
        stmt = only_archived(stmt, "session", archived)
        rows = (await db.execute(stmt)).scalars().all()
        # Which of these chats is mid-turn right now (queued, running or
        # waiting on an approval) — the list breathes on those rows.
        generating = set()
        if rows:
            generating = set((await db.execute(
                sa.select(Turn.session_id).where(
                    Turn.session_id.in_([s.id for s in rows]),
                    Turn.status.in_(("queued", "running", "waiting_approval"))))).scalars().all())
        by_tags = await tag_svc.tags_by_entity(db, "session", [s.id for s in rows])
        result = [{**_rows(s), "generating": s.id in generating,
                   "tags": by_tags.get(s.id, [])} for s in rows]
        tags_by_id = await embed_many(db, "session", [s.id for s in rows])
        result = [{**_rows(s), "generating": s.id in generating,
                   "tags": tags_by_id.get(s.id, [])} for s in rows]
        await with_marks(db, "session", result)
        if origin != "flow" or not rows:
            return result
        # Flow sessions only: enrich from NodeRun.session_id -> FlowRun -> Flow
        # (no migration, no title parsing). A session with no matching NodeRun
        # gets nulls for every new field.
        joined = (await db.execute(
            sa.select(NodeRun, FlowRun, Flow)
            .outerjoin(FlowRun, FlowRun.id == NodeRun.flow_run_id)
            .outerjoin(Flow, Flow.id == FlowRun.flow_id)
            .where(NodeRun.session_id.in_([s.id for s in rows]))
            .order_by(NodeRun.updated_at.desc(), NodeRun.created_at.desc(),
                      NodeRun.id.desc()))).all()
        by_session: dict[str, dict] = {}
        for node_run, flow_run, flow in joined:
            by_session.setdefault(node_run.session_id, {
                "flow_run_id": node_run.flow_run_id,
                "flow_id": flow_run.flow_id if flow_run else None,
                "flow_name": flow.name if flow else None,
                "run_status": flow_run.status if flow_run else None,
                # Effective start: started_at, falling back to created_at.
                "run_started_at": ((flow_run.started_at or flow_run.created_at).isoformat()
                                   if flow_run else None),
                "node_key": node_run.node_key,
                "parent_run_id": flow_run.parent_run_id if flow_run else None,
                "_sort": (flow_run.started_at or flow_run.created_at)
                         if flow_run else None,
            })
        from datetime import UTC as _UTC
        from datetime import datetime as _dt

        _MIN = _dt.min.replace(tzinfo=_UTC)

        def _key(value):
            if value is None:
                return _MIN
            return value if value.tzinfo else value.replace(tzinfo=_UTC)

        # Group by the session's own flow_run_id (child/subflow runs are
        # separate groups; parent_run_id is informational only). Groups are
        # ordered by run_started_at (fallback: the run's created_at), sessions
        # inside a group by updated_at; unmatched sessions go last.
        grouped: dict[str, list[dict]] = {}
        ungrouped: list[dict] = []
        for row, session in zip(result, rows, strict=False):
            extra = by_session.get(session.id)
            if extra is None:
                row.update(flow_run_id=None, flow_id=None, flow_name=None,
                           run_status=None, run_started_at=None, node_key=None,
                           parent_run_id=None)
                ungrouped.append(row)
            else:
                row.update({k: v for k, v in extra.items() if not k.startswith("_")})
                grouped.setdefault(extra["flow_run_id"], []).append((row, session, extra))
        ordered: list[dict] = []
        for group in sorted(
                grouped.values(),
                key=lambda items: (
                    max(_key(i[2]["_sort"]) for i in items),
                    max(_key(i[1].updated_at) for i in items),
                    items[0][2]["flow_run_id"]),
                reverse=True):
            ordered.extend(
                row for row, _, _ in sorted(
                    group, key=lambda i: _key(i[1].updated_at) or _key(i[1].created_at),
                    reverse=True))
        ordered.extend(sorted(ungrouped,
                              key=lambda r: _key(next(s.updated_at for s in rows
                                                      if s.id == r["id"])),
                              reverse=True))
        return ordered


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
        if body.tag_ids is not None:
            await tag_svc.require_tags_exist(db, body.tag_ids)   # 404 before any insert
        isolate = agent.isolate_worktree if body.isolate_worktree is None else body.isolate_worktree
        default_dir = (project.default_cwd or project.root_path) if project else ""
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        session = ChatSession(
            agent_id=agent.id, project_id=project.id if project else None,
            title=body.title, isolate_worktree=isolate,
            working_dir=body.working_dir or default_dir or agent.working_dir or "")
        db.add(session)
        _log(db, "session.created", "session", session.id,
             {"agent": agent.name, "project": project.name if project else None})
        await db.flush()
        if body.tag_ids is not None:
            await tag_svc.set_entity_tags(db, "session", session.id, body.tag_ids)
        db.add(ChatBranch(session_id=session.id, branch_id=branches.MAIN, name="main"))
        await db.flush()
        return await tag_svc.with_tags(db, _rows(session), "session", session.id)
        if body.tag_ids is not None:
            await set_entity_tags(db, "session", session.id, body.tag_ids)
        return await embed_tags(db, _rows(session), "session", session.id)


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
        # `tag_ids` is not a column: a list replaces the assignments, null or
        # omitted leaves them unchanged — handled outside the field loop.
        tag_ids = changes.pop("tag_ids", None)
        if tag_ids is not None:
            await tag_svc.require_tags_exist(db, tag_ids)   # 404 before any mutation
        if not changes and tag_ids is None:
            return await tag_svc.with_tags(db, _rows(session), "session", session.id)
        dump = body.model_dump(exclude_unset=True)
        tag_ids = dump.pop("tag_ids", None)
        if tag_ids is not None:
            await require_tag_ids(db, tag_ids)
        changes = {key: value for key, value in dump.items() if value is not None}
        if not changes and tag_ids is None:
            return await embed_tags(db, _rows(session), "session", session.id)
        for key, value in changes.items():
            setattr(session, key, value)
        if tag_ids is not None:
            await tag_svc.set_entity_tags(db, "session", session.id, tag_ids)
        _log(db, "session.updated", "session", session.id, changes)
        await db.flush()
        return await tag_svc.with_tags(db, _rows(session), "session", session.id)
        if tag_ids is not None:
            await set_entity_tags(db, "session", session.id, tag_ids)
        return await embed_tags(db, _rows(session), "session", session.id)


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
        branch = await branches.get_branch(
            db, session_id, session.active_branch_id or branches.MAIN)
        turns = (await branches.branch_path_turns(db, session_id, branch)
                 if branch is not None else [])
        rows = await _turn_rows(db, turns)
        flows = (await db.execute(
            sa.select(Flow.id, Flow.name).where(Flow.source_session_id == session_id)
            .order_by(Flow.created_at.desc()))).all()
        return {
            "flows": [{"id": id_, "name": name} for id_, name in flows],   # made in this chat
            "session": await embed_tags(db, _rows(session), "session", session.id),
            "agent": _rows(agent) if agent else None,
            "turns": rows,
            "branches": await branches.branch_summaries(db, session),
        }


async def _turn_rows(db, turns: list[Turn]) -> list[dict]:
    """Turn rows with their artifacts (and the queue wait reason) — the shape
    both the session payload and the per-branch turns endpoint return."""
    artifacts = await _artifacts_for(db, [t.id for t in turns])
    rows = []
    for turn in turns:
        item = _rows(turn)
        item["artifacts"] = artifacts.get(turn.id, [])
        if turn.status == "queued":
            item["waiting_for"] = await runner.waiting_reason(db, turn)
        rows.append(item)
    return rows


async def _wait_until_stopped(turn_ids: list[str], timeout: float = 12.0) -> None:
    """Give cancelled turns time to close (the CLI gets SIGINT, then SIGKILL)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while turn_ids and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.25)
        async with session_scope() as db:
            turn_ids = list((await db.execute(sa.select(Turn.id).where(
                Turn.id.in_(turn_ids), Turn.status.in_(ACTIVE_TURNS)))).scalars().all())


async def _turns_impact(db, turns) -> dict:
    """Delete-impact for the given turns, via the shared cleanup helper.

    Adds Artifact file paths (the helper only knows diff patches and logs);
    `purge_artifacts` still refuses anything outside DATA_DIR.
    """
    turns = list(turns)
    other_flows = (await db.execute(sa.select(FlowRun))).scalars().all()
    other_plans = (await db.execute(sa.select(PlanRun))).scalars().all()
    impact = collect_delete_impact(turns=turns, other_flow_runs=other_flows,
                                   other_plan_runs=other_plans)
    if turns:
        arts = (await db.execute(sa.select(Artifact).where(
            Artifact.turn_id.in_([t.id for t in turns])))).scalars().all()
        known = {f["path"] for f in impact["files"]}
        for art in arts:
            if art.path and art.path not in known:
                known.add(art.path)
                impact["files"].append({"path": art.path, "sources": ["artifact"],
                                        "owners": [art.turn_id],
                                        "exists": Path(art.path).is_file()})
        await _spare_shared_copies(db, turns, impact)
    return impact


async def _spare_shared_copies(db, turns, impact: dict) -> None:
    """The turns of a conversation share one copy: it stays while a turn that is not
    being deleted still works there."""
    gone = {t.id for t in turns}
    paths = [entry["path"] for entry in impact["worktrees"]]
    if not paths:
        return
    kept = [row for row in (await db.execute(sa.select(
        Turn.id, Turn.worktree_path, Turn.worktree_branch).where(
        Turn.worktree_path.in_(paths)))).all() if row[0] not in gone]
    for kind, field, used in (("worktree", "path", {row[1] for row in kept}),
                              ("branch", "name", {row[2] for row in kept})):
        for entry in impact["worktrees" if kind == "worktree" else "branches"]:
            if entry[field] in used and not entry["skipped"]:
                entry["skipped"] = True
                impact["skipped"].append({"kind": kind, field: entry[field],
                                          "reason": "used-by-other-turns", "shared_with": []})


async def _sessions_impact(db, session_ids: list[str]) -> dict:
    """Delete-impact for existing sessions (found ids only), per turn."""
    found_set = set((await db.execute(sa.select(ChatSession.id).where(
        ChatSession.id.in_(session_ids)))).scalars().all())
    found = [sid for sid in dict.fromkeys(session_ids) if sid in found_set]
    turns = []
    if found:
        turns = (await db.execute(sa.select(Turn).where(
            Turn.session_id.in_(found)))).scalars().all()
    impact = await _turns_impact(db, turns)
    impact["session_ids"] = found
    impact["turn_ids"] = [t.id for t in turns]
    return impact


@router.get("/sessions/{session_id}/delete-impact")
async def session_delete_impact(session_id: str):
    async with session_scope() as db:
        if not await db.get(ChatSession, session_id):
            raise HTTPException(404, "session does not exist")
        return await _sessions_impact(db, [session_id])


@router.post("/sessions/delete-impact")
async def bulk_delete_impact(body: BulkDeleteIn):
    """Delete-impact for many chats at once. Ids that are already gone are
    skipped, not an error."""
    async with session_scope() as db:
        ids = list(dict.fromkeys(body.ids))
        return await _sessions_impact(db, ids)


async def _delete_sessions_impl(session_ids: list[str], *, purge: bool = False):
    """Deletes chats with everything that hangs off them; returns (count, report).

    Running turns are stopped first — an agent must not keep working for a chat
    that no longer exists. Turns and events follow by foreign key; what has none
    (approvals, artifacts, the search index, staged uploads) is cleared by hand.
    The impact is collected before the rows go; with `purge` the artefacts are
    removed only after the delete commits (see services/run_cleanup.py).
    """
    async with session_scope() as db:
        found = list((await db.execute(sa.select(ChatSession.id).where(
            ChatSession.id.in_(session_ids)))).scalars().all())
        active = list((await db.execute(sa.select(Turn.id).where(
            Turn.session_id.in_(found), Turn.status.in_(ACTIVE_TURNS)))).scalars().all())
    if not found:
        return 0, None
    for turn_id in active:
        with contextlib.suppress(Exception):
            await runner.request_cancel(turn_id)
    await _wait_until_stopped(active)
    impact = None
    async with session_scope() as db:
        if purge:
            impact = await _sessions_impact(db, found)
        turn_ids = list((await db.execute(sa.select(Turn.id).where(
            Turn.session_id.in_(found)))).scalars().all())
        for start in range(0, len(turn_ids), 500):
            chunk = turn_ids[start:start + 500]
            await db.execute(sa.delete(Approval).where(Approval.turn_id.in_(chunk)))
            await db.execute(sa.delete(Artifact).where(Artifact.turn_id.in_(chunk)))
        await forget_turns(db, turn_ids)
        for session_id in found:
            await tag_svc.delete_entity_tags(db, "session", session_id)
            await purge_entity_tags(db, "session", session_id)
        await db.execute(sa.delete(ChatSession).where(ChatSession.id.in_(found)))
        for session_id in found:
            _log(db, "session.deleted", "session", session_id)
    for session_id in found:
        shutil.rmtree(upload_root() / session_id, ignore_errors=True)
    report = await purge_artifacts(impact) if purge and impact is not None else None
    return len(found), report


async def _delete_sessions(session_ids: list[str], *, purge: bool = False) -> int:
    count, _report = await _delete_sessions_impl(session_ids, purge=purge)
    return count


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, purge: bool = False):
    count, report = await _delete_sessions_impl([session_id], purge=purge)
    if not count:
        raise HTTPException(404, "session does not exist")
    result: dict = {"ok": True}
    if purge:
        result["purge"] = report
    return result


@router.post("/sessions/bulk-delete")
async def bulk_delete_sessions(body: BulkDeleteIn):
    """Delete many chats at once (the list's multi-select). Ids that are already
    gone are skipped, not an error. `purge` also removes per-turn artefacts."""
    count, report = await _delete_sessions_impl(
        list(dict.fromkeys(body.ids)), purge=body.purge)
    result: dict = {"ok": True, "deleted": count}
    if body.purge:
        result["purge"] = report
    return result


@router.post("/sessions/{session_id}/uploads")
async def upload_attachment(session_id: str, file: UploadFile = File(...),
                            path: Annotated[str, Form()] = ""):
    """Stage one file for an ingest-capable agent (multipart, ≤ 20 MB).

    The bytes wait under `data/uploads/{session_id}/` until the turn is queued;
    `create_turn` links them to the turn and the runner copies them into the
    working directory right before the engine starts. A directory is uploaded
    file by file, each with `path` = its path inside it ("project/src/app.py").
    """
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        # The staging endpoint itself is gated, not just create_turn: an agent
        # without "Attachments" (capabilities.ingest) must not get files at
        # all, so a direct multipart call cannot stage orphans either.
        agent = await db.get(Agent, session.agent_id) if session.agent_id else None
        if not takes_files(agent):
            raise HTTPException(400, "this agent does not accept attachments "
                                        "— enable attachments on the agent "
                                        "definition")
    original = safe_name(Path(file.filename or "attachment").name)   # no paths, ever
    subdir = ""
    if path:
        try:
            parts = safe_upload_path(path)
        except CapabilityError as exc:
            raise HTTPException(400, str(exc)) from None
        original, subdir = parts[-1], "/".join(parts[:-1])
    stored = f"{uuid4().hex[:10]}-{original}"
    destination = upload_root() / session_id / stored
    destination.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    head = bytearray()
    with destination.open("wb") as handle:
        while chunk := await file.read(1 << 16):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                handle.close()
                destination.unlink(missing_ok=True)
                raise HTTPException(413, "attachment is larger than 20 MB")
            if len(head) < 12:
                head.extend(chunk[:12 - len(head)])
            handle.write(chunk)
    try:
        # A file that claims to be an image must prove it with magic bytes —
        # a screenshot pasted from the clipboard is exactly this case.
        validate_image_header(bytes(head), original, file.content_type or "")
    except CapabilityError as exc:
        destination.unlink(missing_ok=True)
        raise HTTPException(400, str(exc)) from None
    if subdir:
        remember_upload_dir(session_id, stored, subdir)
    return {"id": stored, "name": original, "size": size,
            "path": f"{subdir}/{original}" if subdir else original}


@router.get("/sessions/{session_id}/uploads/{upload_id}/raw")
async def staged_upload_raw(session_id: str, upload_id: str, download: bool = False):
    """The bytes of one staged (not yet sent) upload — thumbnails for images
    attached to the composer and for queued turns after a reload.

    Images only: this endpoint must never become a general file proxy.
    `upload_id` is the `{uuid10}-{name}` id the upload returned; anything
    path-shaped is refused before it reaches the filesystem.
    """
    if ".." in upload_id or "/" in upload_id or "\\" in upload_id \
            or not re.fullmatch(r"[\w]{10}-[\w.\- ]{1,140}", upload_id):
        raise HTTPException(404, "no such staged upload")
    async with session_scope() as db:
        if not await db.get(ChatSession, session_id):
            raise HTTPException(404, "session does not exist")
    candidate = upload_root() / session_id / upload_id
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        raise HTTPException(404, "no such staged upload") from None
    if resolved.parent != (upload_root() / session_id).resolve() \
            or not resolved.is_file():
        raise HTTPException(404, "no such staged upload")
    media_type = IMAGE_TYPES.get(resolved.suffix.lower())
    if media_type is None:
        raise HTTPException(415, "only images can be previewed this way")
    return FileResponse(resolved, filename=resolved.name, media_type=media_type,
                        headers={"X-Content-Type-Options": "nosniff"},
                        content_disposition_type="attachment" if download else "inline")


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

        # An empty prompt is allowed only with attachments: a pasted
        # screenshot is a complete message on its own, so the server supplies
        # the words and the attachment hints carry the rest.
        if not (body.prompt or "").strip() and not body.attachment_ids:
            raise HTTPException(400, "prompt is required when no attachments "
                                     "are attached")
        effective_prompt = (body.prompt or "").strip() \
            or "Please look at the attached file(s)."
        # --- queue time, one shared path with the flow engine: the review
        # diff (computed against the shared directory — a worktree made later
        # for this turn checks out the same commit), [[KEY]] binding (a missing
        # key refuses the turn), then the diff/instructions/output sections.
        try:
            prepared = await prepare_prompt(db, session, agent, effective_prompt)
        except UnboundVarsError as exc:
            raise HTTPException(
                400, f"{exc} — set them in the session's variables (the "
                      "button next to the prompt)") from None
        except CapabilityError as exc:
            raise HTTPException(400, f"review mode: {exc}") from None
        prompt = prepared.prompt
        schema = prepared.schema

        # Branching: the turn lands on the session's active branch. The FIRST
        # turn of a forked branch starts a fresh engine session, so the
        # ancestors' transcript rides along as context (later turns resume
        # the branch's own CLI session instead).
        branch_id = session.active_branch_id or branches.MAIN
        branch = await branches.get_branch(db, session_id, branch_id)
        # An engine that can fork gets the parent's CLI session instead of a
        # text seed; the runner turns the armed fork into the engine's flag.
        cli_fork = bool(branches.fork_ref_of(branch)
                        and branches.engine_can_fork(agent.engine if agent else None))
        parent_id = None
        if branch is not None:
            parent_turn = await branches.next_parent(db, session_id, branch)
            parent_id = parent_turn.id if parent_turn else None
            if parent_turn is not None and not cli_fork and not await branches.leaf_turn(
                    db, session_id, branch_id):
                prompt = branches.with_context_prefix(
                    prompt, await branches.turn_path(db, parent_turn))

        # --- ingest: the uploads must exist now; the bytes move at run time.
        planned: list[tuple[str, str]] = []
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
            attachment_ids = list(dict.fromkeys(body.attachment_ids))
            if len(attachment_ids) > MAX_ATTACHMENTS:
                raise HTTPException(400, f"at most {MAX_ATTACHMENTS} files per turn "
                                         f"(got {len(attachment_ids)})")
            for attachment_id in attachment_ids:
                if (Path(attachment_id).name != attachment_id
                        or not re.fullmatch(r"[\w.\- ]{1,140}", attachment_id)):
                    raise HTTPException(400, f"bad attachment id: {attachment_id}")
                source = upload_root() / session_id / attachment_id
                if not source.is_file():
                    raise HTTPException(400, f"attachment not found: {attachment_id}")
                original = attachment_id.split("-", 1)[-1]
                subdir = upload_dir_of(session_id, attachment_id)
                planned.append(planned_attachment(folder, subdir, original))
                staged.append((attachment_id, {
                    "name": original, "folder": folder, "subdir": subdir,
                    "size": source.stat().st_size, "is_image": is_image_name(original)}))
        if planned:
            prompt = prompt.rstrip() + "\n\n" + "\n".join(attachment_hints(planned))

        # Draft-flow mode: the builder catalog + contract for the target
        # scope, appended after prepare_prompt (like the attachment hints)
        # so the catalog's braces never reach a template pass.
        if body.flow_builder:
            if body.draft_scope not in ("project", "global"):
                raise HTTPException(400, "draft_scope must be 'project' or 'global'")
            phase = body.draft_phase or "full"
            if phase not in flow_draft.DRAFT_PHASES:
                raise HTTPException(400, "draft_phase must be 'full', 'skeleton' or 'fill'")
            if phase == "fill" and body.draft_skeleton:
                # Phase 2 only fills a skeleton the server has validated.
                skeleton_problems = flow_draft.validate_skeleton(body.draft_skeleton)
                if skeleton_problems:
                    raise HTTPException(400, "; ".join(skeleton_problems))
            # Repair turns with history need only the problems: the model
            # already has the catalog (and the draft) in the conversation,
            # so resending it would just burn context. A repair turn with
            # no history falls back to the full catalog.
            has_history = (await db.execute(
                sa.select(sa.func.count()).select_from(Turn)
                .where(Turn.session_id == session_id))).scalar() > 0
            if body.draft_repair_problems and has_history:
                round_no = max(1, min(3, body.draft_repair_round or 1))
                prompt = prompt.rstrip() + "\n\n" + flow_draft.repair_section(
                    body.draft_repair_problems, round_no=round_no, scope=body.draft_scope,
                    project_id=body.draft_project_id or session.project_id,
                    effort=body.draft_effort, layout=body.draft_repair_layout, phase=phase)
            else:
                try:
                    section = await flow_draft.section_for_session(
                        db, session, body.draft_scope, body.draft_project_id, effort=body.draft_effort,
                        phase=phase,
                        skeleton=body.draft_skeleton if phase == "fill" else None)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from None
                prompt = prompt.rstrip() + "\n\n" + section
                if body.draft_repair_problems:
                    # Repair round: the structured problems from the card go
                    # back as their own section (round clamped to the
                    # 3-round cap).
                    round_no = max(1, min(3, body.draft_repair_round or 1))
                    prompt = prompt.rstrip() + "\n\n" + flow_draft.repair_section(
                        body.draft_repair_problems, round_no=round_no,
                        layout=body.draft_repair_layout, phase=phase)

        last = (await db.execute(sa.select(Turn.seq).where(Turn.session_id == session_id)
                                 .order_by(Turn.seq.desc()).limit(1))).scalar()
        turn = Turn(session_id=session_id, seq=(last or 0) + 1, prompt=prompt,
                    status="queued", working_dir=session.working_dir,
                    output_schema=schema if isinstance(schema, dict) else None,
                    role_prompts=prepared.role,
                    branch_id=branch_id, parent_id=parent_id)
        db.add(turn)
        await db.flush()
        artifacts = []
        for attachment_id, meta in staged:
            db.add(Artifact(turn_id=turn.id, kind="attachment",
                            path=str(upload_root() / session_id / attachment_id),
                            meta=meta))
            artifacts.append({"kind": "attachment",
                              "path": str(upload_root() / session_id / attachment_id),
                              "meta": meta})
        await db.flush()
        turn_row = _rows(turn)
        if artifacts:
            turn_row["artifacts"] = artifacts
    await runner.enqueue_turn(turn_row["id"])
    await bus.publish("global", {"kind": "turn.queued", "turn_id": turn_row["id"],
                                 "session_id": session_id})
    return turn_row



# --- conversation branches ----------------------------------------------------- #

CHECKPOINT_PROMPT = (
    "Summarize this conversation so far as a checkpoint another session could "
    "continue from. Cover: the goal, decisions made and why, files and artefacts "
    "produced or changed, anything still in progress, and open questions / next "
    "steps. Be concrete (names, paths, values); leave out what a continuation "
    "would not need. Write only the summary."
)


@router.get("/sessions/{session_id}/branches")
async def list_session_branches(session_id: str):
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        return await branches.branch_summaries(db, session)


@router.post("/sessions/{session_id}/branches")
async def create_session_branch(session_id: str, body: BranchIn):
    """Start an empty branch right after a turn ("continue from here") and
    make it active: the next message continues that line of conversation."""
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        turn = await db.get(Turn, body.from_turn_id)
        if turn is None or turn.session_id != session_id:
            raise HTTPException(404, "turn does not exist")
        if turn.node_run_id:
            raise HTTPException(409, "only chat turns can be forked")
        agent = await db.get(Agent, session.agent_id) if session.agent_id else None
        fork_ref = await branches.forkable_session(db, session, agent, turn)
        branch_id = str(uuid4())
        db.add(ChatBranch(
            session_id=session_id, branch_id=branch_id,
            name=await branches.unique_branch_name(
                db, session_id, body.name.strip() or f"from #{turn.seq}"),
            forked_from_turn_id=turn.id,
            fork_from_engine_session_id=fork_ref))
        session.active_branch_id = branch_id
        _log(db, "branch.created", "session", session_id,
             {"branch": branch_id, "from_turn": turn.id, "cli_fork": bool(fork_ref)})
        await db.flush()
        return await branches.branch_summaries(db, session)


@router.post("/sessions/{session_id}/branches/{branch_id}/activate")
async def activate_session_branch(session_id: str, branch_id: str):
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        if await branches.get_branch(db, session_id, branch_id) is None:
            raise HTTPException(404, "branch does not exist")
        session.active_branch_id = branch_id
        await db.flush()
        return await branches.branch_summaries(db, session)


@router.get("/sessions/{session_id}/turns")
async def session_branch_turns(session_id: str, branch_id: str = "main"):
    """The turns along one branch's path (the compare view reads two)."""
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        branch = await branches.get_branch(db, session_id, branch_id)
        if branch is None:
            raise HTTPException(404, "branch does not exist")
        path = await branches.branch_path_turns(db, session_id, branch)
        return await _turn_rows(db, path)


@router.post("/turns/{turn_id}/regenerate")
async def regenerate_turn(turn_id: str, body: RegenerateIn):
    """Re-run a finished chat turn's prompt on a NEW branch: the previous
    answer stays untouched on its branch, and the session switches to the
    new one. (A failed turn's plain Retry — reset in place — stays as is.)"""
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        if turn.node_run_id:
            raise HTTPException(409, "flow turns regenerate via a node rerun")
        if turn.status in ACTIVE_TURNS or turn.status == "waiting":
            raise HTTPException(409, "the turn has not finished yet")
        session = await db.get(ChatSession, turn.session_id)
        agent = await db.get(Agent, session.agent_id) if session.agent_id else None
        ancestors = (await branches.turn_path(db, turn))[:-1]
        if body.prompt and body.prompt.strip():
            try:
                prepared = await prepare_prompt(db, session, agent, body.prompt)
            except UnboundVarsError as exc:
                raise HTTPException(400, f"{exc} — set them in the session's "
                                         "variables (the button next to the prompt)") from None
            except CapabilityError as exc:
                raise HTTPException(400, f"review mode: {exc}") from None
            prompt, role = prepared.prompt, prepared.role
            if body.flow_builder:
                if body.draft_scope not in ("project", "global"):
                    raise HTTPException(400, "draft_scope must be 'project' or 'global'")
                try:
                    section = await flow_draft.section_for_session(
                        db, session, body.draft_scope, body.draft_project_id, effort=body.draft_effort,
                        phase=body.draft_phase or "full",
                        skeleton=body.draft_skeleton if body.draft_phase == "fill" else None)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from None
                prompt = prompt.rstrip() + "\n\n" + section
        else:
            prompt, role = branches.strip_branch_context(turn.prompt), turn.role_prompts
        fork_ref = await branches.forkable_session(db, session, agent, turn)
        if not fork_ref:
            prompt = branches.with_context_prefix(prompt, ancestors)

        branch_id = str(uuid4())
        db.add(ChatBranch(session_id=session.id, branch_id=branch_id,
                          name=await branches.unique_branch_name(
                              db, session.id, f"from #{turn.seq}"),
                          forked_from_turn_id=turn.id,
                          fork_from_engine_session_id=fork_ref))
        last = (await db.execute(sa.select(Turn.seq)
                                 .where(Turn.session_id == session.id)
                                 .order_by(Turn.seq.desc()).limit(1))).scalar()
        new_turn = Turn(
            session_id=session.id, seq=(last or 0) + 1, prompt=prompt,
            status="queued", working_dir=session.working_dir,
            output_schema=turn.output_schema, role_prompts=role,
            branch_id=branch_id,
            parent_id=ancestors[-1].id if ancestors else None,
            fork_of_id=turn.id)
        db.add(new_turn)
        await db.flush()
        # Attachments the original turn staged travel with the regeneration.
        arts = (await db.execute(sa.select(Artifact).where(
            Artifact.turn_id == turn.id, Artifact.kind == "attachment"))).scalars().all()
        for art in arts:
            db.add(Artifact(turn_id=new_turn.id, kind=art.kind, path=art.path,
                            meta=art.meta))
        session.active_branch_id = branch_id
        _log(db, "turn.regenerated", "turn", new_turn.id,
             {"from_turn": turn.id, "branch": branch_id, "cli_fork": bool(fork_ref)})
        await db.flush()
        row = _rows(new_turn)
        session_id = session.id
    await runner.enqueue_turn(row["id"])
    await bus.publish("global", {"kind": "turn.queued", "turn_id": row["id"],
                                  "session_id": session_id})
    return {"branch_id": branch_id, "turn": row}


@router.delete("/turns/{turn_id}")
async def delete_turn(turn_id: str, cascade: bool = False, purge: bool = False):
    """Remove a chat turn from the transcript. `cascade` takes every later
    turn on the same branch with it ("rewind to here"); forks of the deleted
    turns keep their own copies and survive. Running turns must be stopped
    first; flow turns are never deletable from here. `purge` also removes the
    deleted turns' worktrees, branches, logs and artifacts, after the rows
    are gone."""
    impact = None
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        if turn.node_run_id:
            raise HTTPException(409, "flow turns cannot be deleted here")
        targets = [turn]
        if cascade:
            later = (await db.execute(
                sa.select(Turn).where(Turn.session_id == turn.session_id,
                                      Turn.branch_id == turn.branch_id,
                                      Turn.seq > turn.seq)
                .order_by(Turn.seq))).scalars().all()
            targets += later
        if any(t.status in ACTIVE_TURNS or t.status == "waiting" for t in targets):
            raise HTTPException(409, "stop the running turn first")
        if purge:
            impact = await _turns_impact(db, targets)
        ids = [t.id for t in targets]
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            await db.execute(sa.delete(Approval).where(Approval.turn_id.in_(chunk)))
            await db.execute(sa.delete(Artifact).where(Artifact.turn_id.in_(chunk)))
            await db.execute(sa.delete(RunEvent).where(RunEvent.turn_id.in_(chunk)))
            await forget_turns(db, chunk)
        await db.execute(sa.delete(Turn).where(Turn.id.in_(ids)))
        _log(db, "turn.deleted", "turn", turn_id,
             {"count": len(ids), "cascade": cascade, "purge": purge})
    result: dict = {"deleted": ids}
    if purge:
        result["purge"] = await purge_artifacts(impact)
    return result


@router.post("/turns/{turn_id}/pin")
async def pin_turn(turn_id: str, body: PinIn):
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        turn.pinned = body.pinned
        await db.flush()
        return _rows(turn)


@router.post("/sessions/{session_id}/checkpoint")
async def create_checkpoint(session_id: str):
    """Queue a summarize-me turn on the active branch (pinned, marked as a
    checkpoint): future forks seed their context from it instead of carrying
    the whole transcript."""
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        branch_id = session.active_branch_id or branches.MAIN
        branch = await branches.get_branch(db, session_id, branch_id)
        parent = await branches.next_parent(db, session_id, branch) if branch else None
        prompt = CHECKPOINT_PROMPT
        if parent is not None and not await branches.leaf_turn(db, session_id, branch_id):
            prompt = branches.with_context_prefix(
                prompt, await branches.turn_path(db, parent))
        last = (await db.execute(sa.select(Turn.seq)
                                 .where(Turn.session_id == session_id)
                                 .order_by(Turn.seq.desc()).limit(1))).scalar()
        turn = Turn(session_id=session_id, seq=(last or 0) + 1, prompt=prompt,
                    status="queued", working_dir=session.working_dir,
                    branch_id=branch_id,
                    parent_id=parent.id if parent else None,
                    pinned=True, checkpoint=True)
        db.add(turn)
        _log(db, "turn.checkpoint", "turn", turn.id, {"branch": branch_id})
        await db.flush()
        row = _rows(turn)
    await runner.enqueue_turn(row["id"])
    await bus.publish("global", {"kind": "turn.queued", "turn_id": row["id"],
                                  "session_id": session_id})
    return row


@router.post("/sessions/{session_id}/fork")
async def fork_session(session_id: str, body: ForkSessionIn):
    """Continue from a turn in a brand-new session: the new chat inherits the
    agent, project, working directory and variables, and its first (queued)
    turn is seeded with the context up to the fork point."""
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        turn = await db.get(Turn, body.from_turn_id)
        if turn is None or turn.session_id != session_id:
            raise HTTPException(404, "turn does not exist")
        if turn.node_run_id:
            raise HTTPException(409, "only chat turns can be forked into a session")
        path = await branches.turn_path(db, turn)
        new_session = ChatSession(
            agent_id=session.agent_id, project_id=session.project_id,
            title=(f"{session.title} (fork)")[:200], origin="chat",
            isolate_worktree=session.isolate_worktree,
            working_dir=session.working_dir, vars=dict(session.vars or {}),
            parent_session_id=session.id)
        db.add(new_session)
        await db.flush()
        db.add(ChatBranch(session_id=new_session.id, branch_id=branches.MAIN,
                          name="main"))
        seed_prompt = branches.with_context_prefix(
            "This chat continues an earlier conversation, forked at the point "
            "above. Acknowledge briefly what we were doing and where it stopped, "
            "then wait for my next message. Do not redo finished work and do not "
            "ask clarifying questions.", path)
        seed = Turn(session_id=new_session.id, seq=1, prompt=seed_prompt,
                    status="queued", working_dir=new_session.working_dir,
                    output={"forked_from_session": session.id,
                            "forked_from_turn": turn.id})
        db.add(seed)
        _log(db, "session.forked", "session", new_session.id,
             {"from_session": session.id, "from_turn": turn.id})
        await db.flush()
        new_id, seed_id = new_session.id, seed.id
    await runner.enqueue_turn(seed_id)
    await bus.publish("global", {"kind": "turn.queued", "turn_id": seed_id,
                                  "session_id": new_id})
    return {"session_id": new_id, "turn_id": seed_id}


@router.get("/sessions/{session_id}/flow")
async def propose_flow(session_id: str):
    """What a flow made from this chat would have: a step per message, the checks it ran."""
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        return await chat_flow.propose(db, session)


@router.post("/sessions/{session_id}/flow")
async def make_flow_of_chat(session_id: str, body: ChatFlowIn):
    from .flows import _insert_flow

    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        agent = await db.get(Agent, session.agent_id)
        if agent is None:
            raise HTTPException(409, "the agent of this chat was deleted")
        graph = chat_flow.build([s.model_dump() for s in body.steps], agent.id,
                                check=body.check, ask_task=body.ask_task)
        return await _insert_flow(db, FlowIn(
            name=body.name, description=f"Made from the chat “{session.title or 'Chat'}”.",
            project_id=session.project_id or agent.project_id, **graph),
            source_session_id=session.id)


@router.get("/sessions/{session_id}/export")
async def export_session_markdown(session_id: str):
    """The active branch's transcript as a Markdown document (downloaded by
    the chat's Export button). Draft catalogs are stripped from prompts."""
    async with session_scope() as db:
        session = await db.get(ChatSession, session_id)
        if not session:
            raise HTTPException(404, "session does not exist")
        agent = await db.get(Agent, session.agent_id)
        project = await db.get(Project, session.project_id) if session.project_id else None
        branch = await branches.get_branch(
            db, session_id, session.active_branch_id or branches.MAIN)
        path = (await branches.branch_path_turns(db, session_id, branch)
                if branch is not None else [])
        from datetime import UTC, datetime
        lines = [
            f"# {session.title or 'Chat'}",
            "",
            f"- Session: `{session.id}`",
            f"- Agent: {agent.name if agent else '?'}"
            f" ({agent.engine if agent else ''})",
            f"- Project: {project.name if project else 'global'}",
            f"- Branch: {branch.name if branch else 'main'}"
            f" ({len(path)} turn(s) on this path)",
            f"- Exported: {datetime.now(UTC).isoformat()}",
            "",
        ]
        for turn in path:
            when = (turn.started_at or turn.created_at)
            stamp = when.strftime("%Y-%m-%d %H:%M") if when else "?"
            marks = (" · checkpoint" if turn.checkpoint else "") + \
                    (" · pinned" if turn.pinned else "")
            lines += [
                f"## Turn #{turn.seq} — {turn.status} · {stamp}{marks}",
                "",
                "### Prompt",
                "",
                branches.clean_prompt(turn.prompt or "").strip(),
                "",
                "### Reply",
                "",
                (turn.result_text or "").strip() or "_(no reply)_",
                "",
            ]
            if turn.error:
                lines += ["### Error", "", turn.error.strip(), ""]
        return {
            "filename": f"chat-{session.id[:8]}-{branch.branch_id[:8] if branch else 'main'}.md",
            "content_type": "text/markdown; charset=utf-8",
            "content": "\n".join(lines),
        }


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
                                 .where(RunEvent.turn_id == turn_id, RunEvent.seq > since,
                                        RunEvent.raw_type != THINKING_TICK)
                                 .order_by(RunEvent.seq).limit(limit))).scalars().all()
        return [_rows(e) for e in rows]


@router.post("/turns/{turn_id}/retry")
async def retry_turn(turn_id: str):
    """Queues a finished turn again as a clean new attempt: same prompt, same chat.

    Everything the previous attempt left on the turn is cleared, its events too —
    the new run numbers events from 1 again, and the old ones hid its output.
    (The raw log file keeps both attempts.) When the turn is the failed step of
    a flow run, that run reopens and carries on from it.
    """
    async with session_scope() as s:
        turn = await s.get(Turn, turn_id)
        if turn is None:
            raise HTTPException(404, "turn does not exist")
        if turn.status in (*ACTIVE_TURNS, "waiting") or runner.is_busy(turn_id):
            raise HTTPException(409, "the turn is already running")
        failed = turn.status != "succeeded"
        await s.execute(sa.delete(RunEvent).where(RunEvent.turn_id == turn_id))
        await s.execute(sa.delete(Approval).where(Approval.turn_id == turn_id))
        await s.execute(sa.delete(Artifact).where(
            Artifact.turn_id == turn_id,
            Artifact.kind.in_(("review_verdict", "extract"))))
        turn.status = "queued"
        turn.error = ""
        turn.result_text = ""
        turn.started_at = turn.finished_at = None
        turn.exit_code = None
        turn.tokens_in = turn.tokens_out = 0
        turn.cost_usd = 0.0
        turn.diff_stat = ""
        turn.diff_patch_path = turn.log_path = None
        base_root = (turn.output or {}).get("base_root")
        turn.output = {"base_root": base_root} if base_root else {}
        node = await s.get(NodeRun, turn.node_run_id) if turn.node_run_id else None
        flow_node = ((node.flow_run_id, node.node_key)
                     if node is not None and node.turn_id == turn_id and failed else None)
        _log(s, "turn.retry", "turn", turn_id)
    runner.clear_cancel(turn_id)
    if flow_node:
        try:
            await apply_rerun(*flow_node, retry_turn_id=turn_id)
        except RerunError as exc:          # the node left the graph: a plain retry
            log.warning("retry of turn %s does not reopen its flow run: %s", turn_id, exc)
        except Exception:                  # the turn is reset: queue it anyway
            log.exception("retry of turn %s could not reopen its flow run", turn_id)
    await runner.enqueue_turn(turn_id, priority=50 if flow_node else 100)
    await bus.publish(f"turn:{turn_id}", {"kind": "status", "turn_id": turn_id,
                                          "status": "queued"})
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
        step_message, author = await chat_worktrees.commit_text(db, turn, base_root)
        merge_text = payload.message.strip() or commit_msg.merge_message(
            branch=branch, run_id=turn_id, target="main")
    committed = None
    try:
        if worktree_path and Path(worktree_path).is_dir():
            # The agent usually leaves changes uncommitted — save them on the branch first.
            committed = await worktrees.commit_all(worktree_path, step_message, author=author)
        output = await worktrees.merge_branch(base_root, branch, merge_text,
                                              squash=payload.squash, author=author)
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
