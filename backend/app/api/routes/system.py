"""System endpoints: directory browser, environment info, audit log."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...config import app_version, settings
from ...db import session_scope
from ...engines.registry import discover, engine_names, presets
from ...models import AuditLog
from ...services.limits import get_limits, set_limits
from ...services.model_providers import get_default_timeout, set_default_timeout
from .common import _log, _rows
from .schemas import LimitsIn, ProviderSettingsIn

router = APIRouter()


# --------------------------------------------------------------------------- #
#  System
# --------------------------------------------------------------------------- #
@router.get("/fs/browse")
async def browse_dirs(path: str = "", show_hidden: bool = False):
    """Directory browser for picking an agent working directory.

    Returns directories (not files) sorted alphabetically, with a flag telling whether
    they are a git repository — then worktree isolation simply works.
    """
    home = Path.home()
    raw = (path or "").strip()
    target = Path(raw).expanduser() if raw else home
    if not target.is_absolute():
        target = (home / target)
    try:
        target = target.resolve()
    except OSError as exc:
        raise HTTPException(400, f"invalid path: {exc}") from exc
    if not target.exists():
        raise HTTPException(404, f"directory does not exist: {target}")
    if not target.is_dir():
        raise HTTPException(400, f"this is not a directory: {target}")

    entries = []
    try:
        for child in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if child.name.startswith(".") and not show_hidden:
                continue
            if not child.is_dir() or (child.is_symlink() and not child.exists()):
                continue
            if child.name == "node_modules":     # noise, never a working directory
                continue
            entries.append({"name": child.name, "path": str(child),
                            "is_git": (child / ".git").exists()})
    except PermissionError as exc:
        raise HTTPException(403, f"no access to {target}") from exc

    parent = str(target.parent) if target.parent != target else None
    return {
        "path": str(target),
        "parent": parent,
        "home": str(home),
        "shortcuts": [
            {"label": "Home directory", "path": str(home)},
            {"label": "Application repository", "path": str(Path(__file__).resolve().parents[4])},
            {"label": "Data directory", "path": str(settings.data_dir)},
        ],
        "is_git": (target / ".git").exists(),
        "writable": _is_writable(target),
        "entries": entries,
    }


def _is_writable(path: Path) -> bool:
    import os
    return os.access(path, os.W_OK)


@router.patch("/system/limits")
async def save_limits(body: LimitsIn):
    """How many agents and flow runs may work at once. Applies from the next free
    place on: nothing already running is stopped."""
    values = body.model_dump(exclude_none=True)
    async with session_scope() as db:
        limits = await set_limits(db, **values)
        _log(db, "limits.changed", "settings", "concurrency", values)
    return asdict(limits)


@router.patch("/system/provider-settings")
async def save_provider_settings(body: ProviderSettingsIn):
    """The default request timeout for model providers (Settings page);
    a provider's own timeout_s overrides it."""
    async with session_scope() as db:
        value = await set_default_timeout(db, body.timeout_s)
        _log(db, "provider_settings.changed", "settings", "model_providers",
             {"timeout_s": value})
    return {"timeout_s": value}


@router.get("/system")
async def system_info():
    async with session_scope() as db:
        limits = await get_limits(db)
        provider_timeout_s = await get_default_timeout(db)
    return {
        "app": "Agent Orchestrator",
        "provider_timeout_s": provider_timeout_s,
        "version": app_version(),
        "database": settings.database_url.split("@")[-1],
        "is_sqlite": settings.is_sqlite,
        "data_dir": str(settings.data_dir),
        "global_workdir": settings.global_workdir or None,
        "max_concurrent_turns": limits.max_agents,
        "limits": asdict(limits),
        "allow_yolo": settings.allow_yolo,
        "engines": engine_names(),
        "presets": presets(),
        "auth_required": bool(settings.auth_token),
    }


@router.get("/system/engines")
async def system_engines():
    return {"engines": [s.__dict__ for s in await discover()]}


@router.get("/system/audit")
async def system_audit(limit: int = 100):
    async with session_scope() as db:
        rows = (await db.execute(sa.select(AuditLog)
                                 .order_by(AuditLog.id.desc()).limit(limit))).scalars().all()
        return [_rows(r) for r in rows]
