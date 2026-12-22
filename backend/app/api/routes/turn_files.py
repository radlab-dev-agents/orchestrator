"""Files named in an answer: which exist, what is in them (see services/turn_files.py)."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ...db import session_scope
from ...models import Turn
from ...services import turn_files

router = APIRouter()


class PathsIn(BaseModel):
    paths: list[str] = Field(max_length=200)


async def _places(turn_id: str) -> turn_files.Places:
    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        if not turn:
            raise HTTPException(404, "turn does not exist")
        return await turn_files.places(db, turn)


@router.post("/turns/{turn_id}/files/resolve")
async def resolve_turn_files(turn_id: str, body: PathsIn):
    """Of the paths an answer mentions, the ones that exist where the turn worked."""
    where = await _places(turn_id)
    return {"found": await asyncio.to_thread(turn_files.resolve_many, where, body.paths)}


@router.get("/turns/{turn_id}/files")
async def view_turn_file(turn_id: str, path: str):
    where = await _places(turn_id)
    try:
        data = await asyncio.to_thread(turn_files.view, where, path)
    except OSError as exc:
        raise HTTPException(400, f"could not read it: {exc.strerror or exc}") from None
    if data is None:
        raise HTTPException(404, "no such file in the directories of this turn")
    return data


@router.get("/turns/{turn_id}/files/raw")
async def download_turn_file(turn_id: str, path: str):
    where = await _places(turn_id)
    hit = turn_files.locate(where, path)
    if hit is None or not hit[0].is_file():
        raise HTTPException(404, "no such file in the directories of this turn")
    real = hit[0]
    # an attachment with an inert type: a HTML file from the workspace must never
    # run as a page of this application
    return FileResponse(
        real, filename=real.name,
        media_type=turn_files.IMAGE_TYPES.get(real.suffix.lower(), "application/octet-stream"),
        headers={"X-Content-Type-Options": "nosniff"})
