"""Projects: the unit of work — repositories, paths, and the flows/sessions inside.

A project is the basis of work: flows, runs and plans always belong to one, and
the browser's context switcher (X-Project-Id) says which project the current
view creates things in. Deleting a project is refused while flows or plans
still point at them — those are the work itself, not a setting.
"""
from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query

from ...db import session_scope
from ...models import Agent, Approval, ChatSession, Flow, FlowChain, FlowRun, NodeRun, Project, Turn
from ...services import worktrees
from ...services.marks import only_archived, with_marks
from .common import _log, _rows
from .schemas import ProjectIn, ProjectPatchIn
from .tags import embed_many, embed_tags, filter_by_tags, purge_entity_tags, require_tag_ids, set_entity_tags

router = APIRouter()


async def _counts(project_id: str) -> dict:
    """Counters shown on the project cards and detail page."""
    async with session_scope() as db:
        sessions = (await db.execute(sa.select(sa.func.count()).select_from(ChatSession)
                                     .where(ChatSession.project_id == project_id))).scalar() or 0
        chats = (await db.execute(sa.select(sa.func.count()).select_from(ChatSession)
                                  .where(ChatSession.project_id == project_id,
                                         ChatSession.origin == "chat"))).scalar() or 0
        flow_sessions = (await db.execute(
            sa.select(sa.func.count()).select_from(ChatSession)
            .where(ChatSession.project_id == project_id,
                   ChatSession.origin == "flow"))).scalar() or 0
        flows = (await db.execute(sa.select(sa.func.count()).select_from(Flow)
                                  .where(Flow.project_id == project_id))).scalar() or 0
        plans = (await db.execute(sa.select(sa.func.count()).select_from(FlowChain)
                                  .where(FlowChain.project_id == project_id))).scalar() or 0
        runs = (await db.execute(sa.select(sa.func.count()).select_from(FlowRun)
                                 .where(FlowRun.project_id == project_id))).scalar() or 0
        active_runs = (await db.execute(
            sa.select(sa.func.count()).select_from(FlowRun)
            .where(FlowRun.project_id == project_id,
                   FlowRun.status.in_(("pending", "running", "waiting"))))).scalar() or 0
        waiting_gates = (await db.execute(
            sa.select(sa.func.count()).select_from(NodeRun)
            .join(FlowRun, NodeRun.flow_run_id == FlowRun.id)
            .where(FlowRun.project_id == project_id,
                   FlowRun.status.in_(("pending", "running", "waiting")),
                   NodeRun.status == "waiting"))).scalar() or 0
        pending_tool_approvals = (await db.execute(
            sa.select(sa.func.count(sa.distinct(Approval.id))).select_from(Approval)
            .outerjoin(Turn, Approval.turn_id == Turn.id)
            .outerjoin(ChatSession, Turn.session_id == ChatSession.id)
            .outerjoin(NodeRun, Approval.node_run_id == NodeRun.id)
            .outerjoin(FlowRun, NodeRun.flow_run_id == FlowRun.id)
            .where(Approval.status == "pending",
                   sa.or_(ChatSession.project_id == project_id,
                          FlowRun.project_id == project_id)))).scalar() or 0
        waiting_approvals = waiting_gates + pending_tool_approvals
        agents = (await db.execute(sa.select(sa.func.count()).select_from(Agent)
                                   .where(Agent.project_id == project_id,
                                          Agent.is_archived.is_(False)))).scalar() or 0
        return {"sessions": sessions, "chats": chats, "flow_sessions": flow_sessions,
                "flows": flows, "plans": plans, "runs": runs,
                "active_runs": active_runs, "waiting_approvals": waiting_approvals,
                "agents": agents}


async def _enrich(item: dict) -> dict:
    path = Path(item["root_path"]).expanduser()
    item["is_git"] = await worktrees.is_git_repo(item["root_path"])
    item["exists"] = path.is_dir()
    item["counts"] = await _counts(item["id"])
    # Effective git author: stored override, else the repo's git user.
    det_name, det_email = await worktrees.git_config_user(item["root_path"])
    item["git_detected_name"] = det_name
    item["git_detected_email"] = det_email
    item["git_author_name"] = (item.get("git_user_name") or "").strip() or det_name
    item["git_author_email"] = (item.get("git_user_email") or "").strip() or det_email
    return item


@router.get("/projects/git-identity")
async def git_identity(path: str = ""):
    """What `git config user.*` says for a folder — used to prefill the project form.

    `git config` merges the repo's own `.git/config`, the app user's
    `~/.gitconfig` (or XDG / system config) and `--global` includes; there is
    no requirement for a `.git` folder in HOME. `is_git` and the origins are
    diagnostics so the form can say *why* nothing was detected.
    """
    folder = Path(path).expanduser() if path else None
    if folder is None or not folder.is_dir():
        return {"name": "", "email": "", "exists": False, "is_git": False,
                "name_from": "", "email_from": ""}
    name, email = await worktrees.git_config_user(folder)
    origins = await worktrees.git_config_origins(folder)
    root = await worktrees.repo_root(folder)
    return {"name": name, "email": email, "exists": True, "is_git": bool(root),
            "name_from": origins["name"], "email_from": origins["email"]}


# --------------------------------------------------------------------------- #
#  Projects
# --------------------------------------------------------------------------- #
@router.get("/projects")
async def list_projects(tag_ids: list[str] | None = Query(default=None),
                        archived: bool | None = None):
    if not isinstance(tag_ids, list):
        tag_ids = None
    async with session_scope() as db:
        stmt = sa.select(Project).order_by(Project.created_at)
        if tag_ids is not None:
            stmt = await filter_by_tags(db, stmt, "project", tag_ids)
        stmt = only_archived(stmt, "project", archived)
        rows = (await db.execute(stmt)).scalars().all()
        tags_by_id = await embed_many(db, "project", [p.id for p in rows])
        out = []
        for project in rows:
            item = await _enrich(_rows(project))
            item["tags"] = tags_by_id.get(project.id, [])
            out.append(item)
        return await with_marks(db, "project", out)


@router.get("/projects/{project_id}")
async def get_project(project_id: str):
    async with session_scope() as db:
        project = await db.get(Project, project_id)
        if not project:
            raise HTTPException(404, "project does not exist")
        item = await _enrich(_rows(project))
        return await embed_tags(db, item, "project", project.id)


@router.post("/projects")
async def create_project(body: ProjectIn):
    path = Path(body.root_path).expanduser()
    async with session_scope() as db:
        if body.tag_ids is not None:
            await require_tag_ids(db, body.tag_ids)
        project = Project(
            name=body.name, root_path=str(path), description=body.description,
            website=body.website or "",
            repos=body.repos or [], extra_paths=body.extra_paths or [],
            default_cwd=body.default_cwd or "",
            git_user_name=(body.git_user_name or "").strip(),
            git_user_email=(body.git_user_email or "").strip(),
            commit_template=body.commit_template or "",
        )
        db.add(project)
        _log(db, "project.created", "project", project.id, {"path": str(path)})
        await db.flush()
        if body.tag_ids is not None:
            await set_entity_tags(db, "project", project.id, body.tag_ids)
        item = await embed_tags(db, _rows(project), "project", project.id)
    return await _enrich(item)


@router.patch("/projects/{project_id}")
async def update_project(project_id: str, body: ProjectPatchIn):
    async with session_scope() as db:
        project = await db.get(Project, project_id)
        if not project:
            raise HTTPException(404, "project does not exist")
        raw = body.model_dump(exclude_unset=True)
        tag_ids = raw.pop("tag_ids", None)
        if tag_ids is not None:
            await require_tag_ids(db, tag_ids)
        changes = {key: value for key, value in raw.items() if value is not None}
        if "root_path" in changes:
            changes["root_path"] = str(Path(changes["root_path"]).expanduser())
        for key, value in changes.items():
            setattr(project, key, value)
        if tag_ids is not None:
            await set_entity_tags(db, "project", project.id, tag_ids)
        _log(db, "project.updated", "project", project.id, {"fields": sorted(changes)})
        await db.flush()
        item = await embed_tags(db, _rows(project), "project", project.id)
    return await _enrich(item)


@router.delete("/projects/{project_id}")
async def delete_project(project_id: str, detach_sessions: bool = True):
    """Delete a project. Flows and plans are the work itself — they block the
    delete (409) so nothing disappears silently; chat sessions are detached and
    become global chats (project_id = NULL) unless detach_sessions=false.
    """
    async with session_scope() as db:
        project = await db.get(Project, project_id)
        if not project:
            raise HTTPException(404, "project does not exist")
        flows = (await db.execute(sa.select(Flow.name).where(Flow.project_id == project_id)
                                  .limit(5))).scalars().all()
        plans = (await db.execute(sa.select(FlowChain.name)
                                  .where(FlowChain.project_id == project_id).limit(5))).scalars().all()
        if flows or plans:
            raise HTTPException(409, "this project still holds work — delete or move its "
                               f"flows/plans first ({', '.join(flows + plans)})")
        if detach_sessions:
            await db.execute(sa.update(ChatSession)
                             .where(ChatSession.project_id == project_id)
                             .values(project_id=None))
        else:
            sessions = (await db.execute(sa.select(sa.func.count()).select_from(ChatSession)
                                         .where(ChatSession.project_id == project_id))).scalar() or 0
            if sessions:
                raise HTTPException(409, f"this project still holds {sessions} sessions")
        await purge_entity_tags(db, "project", project_id)
        await db.delete(project)
        _log(db, "project.deleted", "project", project_id)
        return {"ok": True}
