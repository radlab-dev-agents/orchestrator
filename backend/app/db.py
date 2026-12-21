"""Database layer.

A single SQLAlchemy model covers SQLite (dev, the default) and PostgreSQL (production).
Switching = changing DATABASE_URL. There is not a single dialect-specific query here:
everything goes through the ORM, and the types (UUID as String(36), JSON with a JSONB
variant, timestamps as TIMESTAMPTZ) are portable.
"""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import settings

log = logging.getLogger("orchestrator.db")


class Base(DeclarativeBase):
    pass


def _make_engine() -> AsyncEngine:
    url = settings.database_url
    kwargs: dict = {"echo": False, "future": True}
    if settings.is_sqlite:
        kwargs["connect_args"] = {"timeout": 30}
    else:
        # PostgreSQL: pooled with recycling, since connections may die behind firewalls/NAT
        kwargs["pool_size"] = 10
        kwargs["max_overflow"] = 20
        kwargs["pool_recycle"] = 1800
        kwargs["pool_pre_ping"] = True
    return create_async_engine(url, **kwargs)


engine: AsyncEngine = _make_engine()

SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


if settings.is_sqlite:
    @sa.event.listens_for(engine.sync_engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - dialect dependent
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")       # concurrent reads while writing
        cur.execute("PRAGMA synchronous=NORMAL")     # durability/performance trade-off
        cur.execute("PRAGMA busy_timeout=10000")     # 10 s instead of an instant "database is locked"
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Session with automatic commit/rollback — used by background jobs."""
    async with SessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency."""
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    from . import models  # noqa: F401  (registers the mappings)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if settings.is_sqlite:
            # FTS5 companion for search_docs (services/search.py). The ORM never
            # sees this table — it is written and queried through raw SQL.
            await conn.exec_driver_sql(
                "CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5("
                "text, turn_id UNINDEXED, tokenize='unicode61')")
    log.info("database ready: %s", settings.database_url.split("@")[-1])


async def dispose_db() -> None:
    await engine.dispose()
