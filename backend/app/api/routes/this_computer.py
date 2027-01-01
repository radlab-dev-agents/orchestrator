"""Settings of this computer: Folders, and the risky options behind their lock."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

from ...db import session_scope
from ...services import risky, this_computer
from .common import _log
from .schemas import FoldersIn, RiskyIn, UnlockIn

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


async def _risky_out() -> dict:
    async with session_scope() as db:
        return {**risky.state(), "agents": await risky.agents_let_loose(db)}


@router.get("/system/risky")
async def get_risky():
    """The risky options, and the agents that "No limits" would free."""
    return await _risky_out()


@router.post("/system/risky/code")
async def send_unlock_code():
    """Write a one-time code in the terminal of the server."""
    return {"valid_for": await asyncio.to_thread(risky.send_code)}


@router.post("/system/risky/unlock")
async def unlock_risky(body: UnlockIn):
    try:
        key, seconds = risky.unlock(body.code)
    except risky.Locked as exc:
        raise HTTPException(403, str(exc)) from None
    async with session_scope() as db:
        _log(db, "risky.unlocked", "settings", this_computer.KEY)
    return {"key": key, "valid_for": seconds}


@router.post("/system/risky/lock")
async def lock_risky():
    risky.lock()
    return {"ok": True}


@router.patch("/system/risky")
async def save_risky(body: RiskyIn):
    """Turn an option on (needs the key of an unlock) or off; null goes back to .env."""
    changes = {name: getattr(body, name) for name in this_computer.SWITCHES
               if name in body.model_fields_set}
    try:
        risky.check(changes, body.key)
    except risky.Locked as exc:
        raise HTTPException(403, str(exc)) from None
    async with session_scope() as db:
        stored = await this_computer.store(db, changes)
        _log(db, "risky.changed", "settings", this_computer.KEY, changes)
    this_computer.apply(stored)
    return await _risky_out()
