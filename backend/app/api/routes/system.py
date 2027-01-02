"""System endpoints: directory browser, environment info, audit log."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import available_timezones

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException

from ...config import app_version, settings
from ...db import session_scope
from ...engines.local_install import LOCAL_RUNNER_ID, run_local_install_job
from ...engines.registry import (
    INSTALL_TIMEOUT_DEFAULT,
    check_version,
    discover,
    engine_names,
    get_engine,
    install_methods,
    install_recipe,
    installable_names,
    presets,
    resolve_install_spec,
)
from ...models import AppSetting, AuditLog
from ...runners.installs import install_jobs
from ...services import budgets, notifications, notify_rules
from ...services.limits import get_limits, set_limits
from ...services.model_providers import get_default_timeout, set_default_timeout
from ...services.secretbox import preview
from .common import _log, _rows
from .schemas import (
    BudgetsIn,
    EngineInstallIn,
    LimitsIn,
    NotificationsIn,
    NotifyChannelIn,
    OnboardingIn,
    ProviderSettingsIn,
    ThinkingSettingsIn,
)

log = logging.getLogger("syqenza.system")

router = APIRouter()

# Background tasks of local install jobs — referenced so the GC cannot drop one.
_local_install_tasks: set[asyncio.Task] = set()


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


def _notifications_out() -> dict:
    host = urlsplit(settings.base_url).hostname or ""
    # A saved token never goes back to the page, only its last characters.
    return {"channels": [{**{k: v for k, v in c.items() if k != "secret"},
                          "secret_hint": preview(c["secret"]) if c["secret"] else "", "kind": notifications.detect_format(c["url"])
                          if c["format"] == "auto" else c["format"],
                          "last": notifications.status(c["id"])}
                         for c in notifications.channels()],
            "rule": notify_rules.clean(notifications.general_rule()), "base": notify_rules.BASE,
            "link_base": settings.base_url,
            # A link to 127.0.0.1 opens on this computer only, never on a phone.
            "link_local": host in ("localhost", "::1") or host.startswith("127.")}


@router.get("/system/notifications")
async def get_notifications():
    return _notifications_out()


@router.patch("/system/notifications")
async def save_notifications(body: NotificationsIn):
    """The channels and what is told by default. Wins over the address in .env."""
    async with session_scope() as db:
        rule = body.rule.said()
        try:
            channels = [notifications.from_form(c.model_dump()) for c in body.channels]
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        await notifications.save(db, channels, rule)
        # Cleaned against the channels just saved: one removed here leaves the rule too.
        if (kept := notify_rules.clean(rule)) != rule:
            await notifications.save(db, notifications.channels(), kept)
        _log(db, "notifications.changed", "settings", notifications.KEY,
             {"channels": len(body.channels), "on": len(notifications.chosen())})
    return _notifications_out()


@router.post("/system/notifications/test")
async def test_notifications(body: NotifyChannelIn):
    """Sends one message to this channel, saved or not, and says plainly whether it arrived."""
    try:
        channel = notifications.from_form(body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    error = await notifications.deliver(
        channel, "test", "Syqenza can reach you",
        {"message": f"This is a test of «{channel['name']}»."})
    return {"ok": not error, "error": error}


async def _budgets_out(db) -> dict:
    limits = await budgets.get_budgets(db)
    month = await budgets.month_state(db, limits)
    return {"month_usd": limits.month_usd, "run_usd": limits.run_usd,
            "prices": {name: {"in": pair[0], "out": pair[1]}
                       for name, pair in limits.prices.items()},
            "month": month["id"], "month_spent": month["spent"], "month_limit": month["limit"],
            # Engines that report tokens but no cost: a limit needs a price to see them.
            "unpriced_engines": [name for name in engine_names()
                                 if name not in ("demo", "custom", "copilot")
                                 and not get_engine(name).caps.get("cost")]}


@router.get("/system/budgets")
async def get_budgets():
    async with session_scope() as db:
        return await _budgets_out(db)


@router.patch("/system/budgets")
async def save_budgets(body: BudgetsIn):
    """Cost limits and prices. What already runs is not stopped; what waits in the
    queue because of a limit starts as soon as the new one leaves room."""
    values = body.model_dump(exclude_none=True, by_alias=True)
    async with session_scope() as db:
        # A new monthly limit is meant as it stands, without what was added to the old one.
        if values.get("month_usd", 0) != (await budgets.get_budgets(db)).month_usd \
                and "month_usd" in values:
            values["extra"] = {}
        await budgets.set_budgets(db, **values)
        _log(db, "budgets.changed", "settings", budgets.KEY, values)
        return await _budgets_out(db)


THINKING_KEY = "thinking_display"


async def _thinking_max_chars(db):
    """The Settings-wide cap on displayed reasoning text: None (unlimited,
    the default), 0 (hidden) or N (only the newest N characters render)."""
    row = await db.get(AppSetting, THINKING_KEY)
    stored = (row.value or {}) if row else {}
    value = stored.get("max_chars")
    return value if isinstance(value, int) and not isinstance(value, bool) \
        and value >= 0 else None


async def _set_thinking_max_chars(db, value):
    row = await db.get(AppSetting, THINKING_KEY)
    if row is None:
        row = AppSetting(key=THINKING_KEY, value={})
        db.add(row)
    row.value = {**(row.value or {}), "max_chars": value}
    await db.flush()
    return value


@router.patch("/system/thinking-settings")
async def save_thinking_settings(body: ThinkingSettingsIn):
    """How much reasoning text chats display (Settings page): null is
    unlimited, 0 hides thinking entirely, N keeps the newest N characters.
    Display only — the full reasoning is always stored."""
    async with session_scope() as db:
        value = await _set_thinking_max_chars(db, body.max_chars)
        _log(db, "thinking_settings.changed", "settings", THINKING_KEY,
             {"max_chars": value})
    return {"thinking_max_chars": value}


@router.patch("/system/provider-settings")
async def save_provider_settings(body: ProviderSettingsIn):
    """The default request timeout for model providers (Settings page);
    a provider's own timeout_s overrides it."""
    async with session_scope() as db:
        value = await set_default_timeout(db, body.timeout_s)
        _log(db, "provider_settings.changed", "settings", "model_providers",
             {"timeout_s": value})
    return {"timeout_s": value}


ONBOARDING_KEY = "onboarding"


async def _onboarding_completed(db) -> bool:
    """Has the onboarding wizard been finished (or switched off)?
    A fresh database without the row counts as not completed — the wizard
    launches on the first app start."""
    row = await db.get(AppSetting, ONBOARDING_KEY)
    if row is None:
        return False
    return bool((row.value or {}).get("completed"))


async def _set_onboarding_completed(db, value: bool) -> bool:
    row = await db.get(AppSetting, ONBOARDING_KEY)
    if row is None:
        row = AppSetting(key=ONBOARDING_KEY, value={})
        db.add(row)
    row.value = {**(row.value or {}), "completed": value}
    await db.flush()
    return value


@router.get("/system/onboarding")
async def get_onboarding():
    """The wizard's state — the app asks this on boot to decide whether to
    launch the first-run tour."""
    async with session_scope() as db:
        return {"completed": await _onboarding_completed(db)}


@router.patch("/system/onboarding")
async def save_onboarding(body: OnboardingIn):
    """Finish (or switch off) the onboarding wizard from Settings, or re-arm
    it (completed=false) so it launches on the next start."""
    async with session_scope() as db:
        value = await _set_onboarding_completed(db, body.completed)
        _log(db, "onboarding.changed", "settings", ONBOARDING_KEY,
             {"completed": value})
    return {"completed": value}


@router.get("/system")
async def system_info():
    async with session_scope() as db:
        limits = await get_limits(db)
        provider_timeout_s = await get_default_timeout(db)
        thinking_max_chars = await _thinking_max_chars(db)
    return {
        "app": "Syqenza",
        "provider_timeout_s": provider_timeout_s,
        "thinking_max_chars": thinking_max_chars,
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
        "lan": bool(settings.lan),
        # Shareable from another machine only when SYQENZA_PUBLIC_URL is set
        # in LAN mode; None (not a loopback address) when it is not.
        "share_base_url": settings.share_base_url or None,
    }


@router.get("/system/timezones")
async def list_timezones():
    """IANA zones the trigger form accepts (the app uses the system's tzdata)."""
    return {"timezones": sorted(available_timezones())}


@router.get("/system/engines")
async def system_engines():
    running = install_jobs.progress_for(LOCAL_RUNNER_ID)
    last = install_jobs.last_for(LOCAL_RUNNER_ID)
    return {
        "engines": [s.__dict__ for s in await discover()],
        "install_methods": install_methods(),
        "install_in_progress": (
            {"job_id": running.job_id, "engines": list(running.engines),
             "started_at": running.started_at} if running is not None else None),
        "install_last": last.last_out() if last is not None else None,
        "allow_local_install": settings.allow_local_install,
    }


@router.post("/system/engines/install", status_code=202)
async def install_local_engines(body: EngineInstallIn):
    """Install engine CLIs on the machine running this backend (allowlist only,
    resolved here — the executor runs the resolved command itself, locally)."""
    if not settings.allow_local_install:
        raise HTTPException(
            403, "local engine installation is off — allow it in Settings → Risky options "
                 "(or ALLOW_LOCAL_INSTALL=1 in .env, then restart)")
    requested = [str(name).strip() for name in body.engines]
    unknown = [name for name in dict.fromkeys(requested) if install_recipe(name) is None]
    if unknown:
        raise HTTPException(400, f"unknown engine(s): {', '.join(unknown)} "
                                 f"(installable: {', '.join(installable_names())})")
    if len(set(requested)) != len(requested):
        raise HTTPException(400, f"duplicate engine(s): "
                                 f"{', '.join(n for n in dict.fromkeys(requested) if requested.count(n) > 1)}")
    try:
        version = check_version(body.version or "")
    except ValueError as exc:                          # it goes into a shell line
        raise HTTPException(400, str(exc)) from None
    if install_jobs.progress_for(LOCAL_RUNNER_ID) is not None:
        raise HTTPException(409, "an install job is already running on this machine")
    timeout_s = float(body.timeout_s if body.timeout_s is not None
                      else INSTALL_TIMEOUT_DEFAULT)
    specs = [resolve_install_spec(name, version) for name in requested]
    job = install_jobs.new(LOCAL_RUNNER_ID, requested, version or None, timeout_s,
                           specs=[spec for spec in specs if spec])
    async with session_scope() as db:
        _log(db, "local.engine_install", "system", LOCAL_RUNNER_ID,
             {"job_id": job.job_id, "engines": job.engines, "version": job.version,
              "timeout_s": job.timeout_s,
              "commands": [spec.get("command", "") for spec in job.specs]})
    task = asyncio.get_running_loop().create_task(run_local_install_job(job))
    _local_install_tasks.add(task)
    task.add_done_callback(_local_install_tasks.discard)
    return {"job_id": job.job_id, "runner_id": LOCAL_RUNNER_ID, "status": "dispatched",
            "engines": list(job.engines), "version": job.version,
            "timeout_s": job.timeout_s,
            "specs": [dict(spec) for spec in job.specs]}


@router.get("/system/engines/install/{job_id}")
async def get_local_install_job(job_id: str):
    """Polls a local install job (in-memory; 404 once it is forgotten)."""
    job = install_jobs.get(LOCAL_RUNNER_ID, job_id)
    if job is None:
        raise HTTPException(404, "unknown install job")
    return job.out()


@router.get("/system/audit")
async def system_audit(limit: int = 100):
    async with session_scope() as db:
        rows = (await db.execute(sa.select(AuditLog)
                                 .order_by(AuditLog.id.desc()).limit(limit))).scalars().all()
        return [_rows(r) for r in rows]
