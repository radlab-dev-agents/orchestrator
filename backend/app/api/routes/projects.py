"""Projects: registered repositories the agents work in."""
from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...models import Project
from ...services import worktrees
from .common import _log, _rows
from .schemas import ProjectIn

router = APIRouter()


# --------------------------------------------------------------------------- #
#  Projects
# --------------------------------------------------------------------------- #
@router.get("/projects")
async def list_projects():
    async with session_scope() as db:
        rows = (await db.execute(sa.select(Project).order_by(Project.created_at))).scalars().all()
        out = []
        for project in rows:
            item = _rows(project)
            item["is_git"] = await worktrees.is_git_repo(project.root_path)
            item["exists"] = Path(project.root_path).is_dir()
            out.append(item)
        return out


@router.post("/projects")
async def create_project(body: ProjectIn):
    path = Path(body.root_path).expanduser()
    async with session_scope() as db:
        project = Project(name=body.name, root_path=str(path.resolve()),
                          description=body.description)
        db.add(project)
        _log(db, "project.created", "project", project.id, {"path": str(path)})
        await db.flush()
        item = _rows(project)
    item["is_git"] = await worktrees.is_git_repo(item["root_path"])
    item["exists"] = Path(item["root_path"]).is_dir()
    return item


@router.delete("/projects/{project_id}")
async def delete_project(project_id: str):
    async with session_scope() as db:
        project = await db.get(Project, project_id)
        if not project:
            raise HTTPException(404, "project does not exist")
        await db.delete(project)
        return {"ok": True}
