"""Shared maps registry: named logical-name mappings, staged once, reused by key.

A shared map is the single source for file names / artefacts several agents must
agree on (status files, reports…). Drafted flows reference it by key; editing
the map here changes what future applies/agents receive.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException
from starlette.datastructures import UploadFile

from ...db import session_scope
from ...models import Project, SharedMap
from ...services import agent_files
from .common import _log, _rows
from .schemas import SharedMapIn, SharedMapUpdateIn

router = APIRouter()


def _content(entries: dict, content: str = "") -> str:
    return content or "\n".join(f"{k}: {v}" for k, v in sorted(entries.items()))


def _check_duplicates(entries: dict) -> None:
    targets = list((entries or {}).values())
    if len(targets) != len(set(targets)):
        raise HTTPException(400, "map entries must not repeat the same target value")


async def _stage(path: str, content: str) -> dict:
    return await agent_files.stage(
        "att-" + uuid4().hex[:10],
        UploadFile(BytesIO(content.encode()), filename=Path(path).name), path=path)


async def _find_same_scope(db, key: str, project_id: str | None):
    rows = (await db.execute(
        sa.select(SharedMap).where(SharedMap.key == key))).scalars().all()
    return next((r for r in rows if r.project_id == project_id), None)


async def _checked_project(db, project_id: str | None) -> str | None:
    if project_id and await db.get(Project, project_id) is None:
        raise HTTPException(404, "project not found")
    return project_id


@router.get("/shared-maps")
async def list_shared_maps(project_id: str | None = None):
    """Registry rows. No `project_id` = everything; "global" / a project id =
    that scope plus (for a project) the globals, mirroring the draft catalog."""
    async with session_scope() as db:
        rows = (await db.execute(
            sa.select(SharedMap).order_by(SharedMap.key))).scalars().all()
        if project_id == "global":
            rows = [r for r in rows if r.project_id is None]
        elif project_id:
            await _checked_project(db, project_id)
            rows = [r for r in rows if r.project_id in (None, project_id)]
        return [_rows(r) for r in rows]


@router.post("/shared-maps")
async def create_shared_map(body: SharedMapIn):
    async with session_scope() as db:
        project_id = await _checked_project(db, body.project_id)
        if await _find_same_scope(db, body.key, project_id) is not None:
            raise HTTPException(
                409, f"a shared map '{body.key}' already exists in this scope")
        _check_duplicates(body.entries)
        ref = await _stage(body.path, _content(body.entries, body.content))
        row = SharedMap(key=body.key, path=ref["path"], entries=dict(body.entries),
                        file_ref=ref, project_id=project_id)
        db.add(row)
        await db.flush()
        _log(db, "shared_map.created", "shared_map", row.id,
             {"key": row.key, "project": project_id})
        await db.flush()
        return _rows(row)


@router.put("/shared-maps/{map_id}")
async def update_shared_map(map_id: str, body: SharedMapUpdateIn):
    async with session_scope() as db:
        row = await db.get(SharedMap, map_id)
        if row is None:
            raise HTTPException(404, "shared map not found")
        entries = dict(body.entries) if body.entries is not None else dict(row.entries or {})
        if body.path is not None or body.content is not None or body.entries is not None:
            path = body.path or row.path
            ref = await _stage(path, _content(entries, body.content or ""))
            row.path = ref["path"]
            row.file_ref = ref
        _check_duplicates(entries)
        row.entries = entries
        _log(db, "shared_map.updated", "shared_map", row.id, {"key": row.key})
        await db.flush()
        return _rows(row)


@router.delete("/shared-maps/{map_id}")
async def delete_shared_map(map_id: str):
    async with session_scope() as db:
        row = await db.get(SharedMap, map_id)
        if row is None:
            raise HTTPException(404, "shared map not found")
        await db.delete(row)
        _log(db, "shared_map.deleted", "shared_map", map_id, {"key": row.key})
        await db.flush()
        return {"id": map_id, "deleted": True}
