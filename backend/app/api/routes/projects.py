"""Projects: the unit of work — repositories, paths, and the flows/sessions inside.

A project is the basis of work: flows, runs and plans always belong to one, and
the browser's context switcher (X-Project-Id) says which project the current
view creates things in. Deleting a project is refused while flows or plans
still point at them — those are the work itself, not a setting.
"""
from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...models import Agent, Approval, ChatSession, Flow, FlowChain, FlowRun, NodeRun, Project, Turn
from ...services import worktrees
from .common import _log, _rows
from .schemas import ProjectIn, ProjectPatchIn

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
    return item


# --------------------------------------------------------------------------- #
#  Projects
# --------------------------------------------------------------------------- #
@router.get("/projects")
async def list_projects():
    async with session_scope() as db:
        rows = (await db.execute(sa.select(Project).order_by(Project.created_at))).scalars().all()
        out = []
        for project in rows:
            out.append(await _enrich(_rows(project)))
        return out


@router.get("/projects/{project_id}")
async def get_project(project_id: str):
    async with session_scope() as db:
        project = await db.get(Project, project_id)
        if not project:
            raise HTTPException(404, "project does not exist")
        return await _enrich(_rows(project))


@router.post("/projects")
async def create_project(body: ProjectIn):
    path = Path(body.root_path).expanduser()
    async with session_scope() as db:
        project = Project(
            name=body.name, root_path=str(path), description=body.description,
            website=body.website or "",
            repos=body.repos or [], extra_paths=body.extra_paths or [],
            default_cwd=body.default_cwd or "",
        )
        db.add(project)
        _log(db, "project.created", "project", project.id, {"path": str(path)})
        await db.flush()
        item = _rows(project)
    return await _enrich(item)


@router.patch("/projects/{project_id}")
async def update_project(project_id: str, body: ProjectPatchIn):
    async with session_scope() as db:
        project = await db.get(Project, project_id)
        if not project:
            raise HTTPException(404, "project does not exist")
        changes = {key: value for key, value in body.model_dump(exclude_unset=True).items()
                   if value is not None}
        if "root_path" in changes:
            changes["root_path"] = str(Path(changes["root_path"]).expanduser())
        for key, value in changes.items():
            setattr(project, key, value)
        _log(db, "project.updated", "project", project.id, {"fields": sorted(changes)})
        await db.flush()
        item = _rows(project)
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
        await db.delete(project)
        _log(db, "project.deleted", "project", project_id)
        return {"ok": True}
