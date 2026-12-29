"""Ready-made flows: the list, a look at a file or a link, adding, and sharing one."""
from __future__ import annotations

import copy

from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...gallery import FLOWS
from ...models import Flow
from ...services import gallery
from .common import _log
from .flows import _checked_project, _insert_flow
from .schemas import FlowIn, GalleryAddIn, GalleryLookIn

router = APIRouter()


@router.get("/gallery")
async def list_gallery():
    return [{"id": raw["id"], "name": raw["name"], "description": raw["description"],
             "needs": raw["needs"], "steps": gallery.inspect(gallery.read(raw))["steps"]}
            for raw in FLOWS]


@router.post("/gallery/look")
async def look(body: GalleryLookIn):
    """What a flow would bring, from the gallery, a link or a file. Nothing is saved."""
    try:
        if body.url:
            document = await gallery.fetch(body.url)
        elif body.id:
            raw = next((f for f in FLOWS if f["id"] == body.id), None)
            if raw is None:
                raise HTTPException(404, "there is no such flow in the gallery")
            document = gallery.read(copy.deepcopy(raw))
        else:
            document = gallery.read(body.document)
    except gallery.GalleryError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"document": document, **gallery.inspect(document)}


@router.post("/gallery/add")
async def add(body: GalleryAddIn):
    """Add exactly the document that was looked at: a link is not read a second time."""
    try:
        document = gallery.read(body.document)
        async with session_scope() as db:
            project_id = await _checked_project(db, body.project_id)

            async def insert(name: str, description: str, graph: dict) -> dict:
                return await _insert_flow(db, FlowIn(
                    name=name, description=description, project_id=project_id, **graph))

            flow = await gallery.add(db, document, name=body.name or document["name"],
                                     project_id=project_id, agents=body.agents,
                                     answers=body.answers, insert=insert)
            _log(db, "gallery.added", "flow", flow["id"], {"name": document["name"]})
            return flow
    except gallery.GalleryError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/flows/{flow_id}/share")
async def share(flow_id: str):
    """The flow as a file for somebody else: no agents, keys, files or projects of yours."""
    async with session_scope() as db:
        flow = await db.get(Flow, flow_id)
        if flow is None:
            raise HTTPException(404, "flow does not exist")
        try:
            return await gallery.share(db, flow)
        except gallery.GalleryError as exc:
            raise HTTPException(409, str(exc)) from None
