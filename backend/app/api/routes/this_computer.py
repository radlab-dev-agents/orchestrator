"""Settings → Folders: where agents work and where their copies go, on this computer."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...services import this_computer
from .common import _log
from .schemas import FoldersIn

router = APIRouter()


@router.get("/system/folders")
async def get_folders():
    return this_computer.folders()


@router.patch("/system/folders")
async def save_folders(body: FoldersIn):
    """Both at once or one of them; an empty value goes back to .env. New runs and turns
    use it at once, copies made before stay where they are."""
    changes: dict = {}
    try:
        if "global_workdir" in body.model_fields_set:
            raw = (body.global_workdir or "").strip()
            changes["global_workdir"] = (
                await asyncio.to_thread(this_computer.check_workdir, raw) if raw else None)
        if "worktrees_dir" in body.model_fields_set:
            raw = (body.worktrees_dir or "").strip()
            root = await asyncio.to_thread(this_computer.check_worktrees, raw) if raw else None
            changes["worktrees_root"] = root
            changes[this_computer.OLD_WORKTREES] = this_computer.earlier_worktrees(root)
    except this_computer.BadFolder as exc:
        raise HTTPException(422, str(exc)) from None
    async with session_scope() as db:
        stored = await this_computer.store(db, changes)
        _log(db, "folders.changed", "settings", this_computer.KEY,
             {k: v for k, v in changes.items() if k != this_computer.OLD_WORKTREES})
    this_computer.apply(stored)
    return this_computer.folders()
