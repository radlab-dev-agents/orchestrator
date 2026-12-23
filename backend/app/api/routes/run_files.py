"""Uploads of the Run window of a flow or a plan (see services/run_files.py)."""
from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from ...db import session_scope
from ...services import run_files

router = APIRouter()
log = logging.getLogger(__name__)


@router.post("/run-files")
async def upload_run_file(batch: Annotated[str, Form()], file: UploadFile = File(...),
                          path: Annotated[str, Form()] = "",
                          pick: Annotated[str, Form()] = ""):
    """Stage one file (≤ 20 MB). A directory comes file by file, each with `path`
    = its place inside it; `pick` groups the files of one directory."""
    try:
        return await run_files.stage(batch, file, path, pick[:40])
    except run_files.RunFilesError as exc:
        raise HTTPException(400, str(exc)) from None
    except OverflowError as exc:
        raise HTTPException(413, str(exc)) from None
    except OSError:
        log.exception("could not store a run file")
        raise HTTPException(
            500,
            "Could not save uploaded file. Check server storage permissions "
            "and available disk space.",
        ) from None


@router.delete("/run-files/{batch}")
async def discard_run_files(batch: str):
    """Drop the uploads of a Run window that was closed without starting."""
    try:
        run_files.check_batch(batch)
    except run_files.RunFilesError as exc:
        raise HTTPException(400, str(exc)) from None
    async with session_scope() as db:
        if await run_files.in_use(db, batch):
            return {"ok": False, "in_use": True}
    run_files.discard(batch)
    return {"ok": True}
