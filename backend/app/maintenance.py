"""Housekeeping: retention of turn events and orphaned jobs."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import sqlalchemy as sa

from .config import settings
from .db import session_scope
from .models import Job, RunEvent, utcnow
from .services import agent_files, capabilities, run_files

log = logging.getLogger("orchestrator.maintenance")


async def purge_once() -> dict:
    """Deletes events older than EVENT_RETENTION_DAYS and finished jobs after 7 days."""
    if settings.event_retention_days <= 0:
        return {"events": 0, "jobs": 0, "skipped": True}
    cutoff = utcnow() - timedelta(days=settings.event_retention_days)
    jobs_cutoff = utcnow() - timedelta(days=7)
    async with session_scope() as db:
        events = await db.execute(
            sa.delete(RunEvent).where(RunEvent.ts < cutoff))
        jobs = await db.execute(
            sa.delete(Job).where(Job.state == "done", Job.created_at < jobs_cutoff))
        removed = {"events": events.rowcount or 0, "jobs": jobs.rowcount or 0}
    if removed["events"] or removed["jobs"]:
        log.info("retention: removed %s events and %s jobs", removed["events"], removed["jobs"])
    return removed


async def retention_loop(interval_s: float = 3600) -> None:
    await asyncio.sleep(60)          # never delay application startup
    while True:
        try:
            await purge_once()
            async with session_scope() as db:
                await run_files.purge_abandoned(db)
                await agent_files.purge_unused(db)
            await capabilities.purge_orphan_uploads()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — housekeeping must not break the app
            log.warning("retention failed: %s", exc)
        await asyncio.sleep(interval_s)
