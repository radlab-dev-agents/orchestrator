"""Uploads of files attached to agents and flow steps (see services/agent_files.py)."""
from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from ...services import agent_files

router = APIRouter()
log = logging.getLogger(__name__)


@router.post("/agent-files")
async def upload_agent_file(batch: Annotated[str, Form()], file: UploadFile = File(...),
                            path: Annotated[str, Form()] = ""):
    """Store one file (≤ 20 MB) and answer its reference. A folder comes file by
    file, each with `path` = its place inside it; one pick shares a `batch`."""
    try:
        return await agent_files.stage(batch, file, path)
    except agent_files.AgentFilesError as exc:
        raise HTTPException(400, str(exc)) from None
    except OverflowError as exc:
        raise HTTPException(413, str(exc)) from None
    except OSError:
        log.exception("could not store an attached agent file")
        raise HTTPException(
            500,
            "Could not save uploaded file. Check server storage permissions "
            "and available disk space.",
        ) from None
