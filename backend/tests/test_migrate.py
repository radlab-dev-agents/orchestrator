"""Schema migrations: the log table is dialect-aware, plan() is idempotent."""
from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import migrate
from app.db import Base


def _run(scenario):
    return asyncio.run(scenario())


class _RecordingConnection:
    """Just enough of an AsyncConnection for `_ensure_log_table`."""

    def __init__(self, dialect_name: str) -> None:
        self.dialect = SimpleNamespace(name=dialect_name)
        self.statements: list[str] = []

    async def execute(self, statement, *args, **kwargs) -> None:
        self.statements.append(str(statement))


# --- the log-table DDL, per dialect --------------------------------------------
def test_sqlite_gets_autoincrement():
    conn = _RecordingConnection("sqlite")
    asyncio.run(migrate._ensure_log_table(conn))
    assert len(conn.statements) == 1
    assert "INTEGER PRIMARY KEY AUTOINCREMENT" in conn.statements[0]
    assert "BIGSERIAL" not in conn.statements[0]


def test_postgresql_gets_bigserial_and_no_autoincrement():
    conn = _RecordingConnection("postgresql")
    asyncio.run(migrate._ensure_log_table(conn))
    # one statement — the old code ran the SQLite DDL first and crashed on
    # PostgreSQL before the DROP-and-recreate branch ever got a chance to run
    assert len(conn.statements) == 1
    ddl = conn.statements[0]
    assert "BIGSERIAL PRIMARY KEY" in ddl
    assert "TIMESTAMPTZ" in ddl
    assert "AUTOINCREMENT" not in ddl


# --- plan() against a throwaway SQLite database ---------------------------------
@pytest.fixture()
def temp_engine(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'migrate.db'}")
    monkeypatch.setattr(migrate, "engine", engine)
    return engine


async def _tables(engine) -> set[str]:
    async with engine.connect() as conn:
        return set(await conn.run_sync(lambda sc: sa.inspect(sc).get_table_names()))


async def _log_rows(engine, kind: str) -> list[tuple]:
    async with engine.connect() as conn:
        result = await conn.execute(sa.text(
            "SELECT kind, target, statement, checksum FROM schema_migrations "
            "WHERE kind = :kind"), {"kind": kind})
        return list(result.fetchall())


def test_first_run_creates_every_table_and_logs_it(temp_engine):
    async def scenario():
        report = await migrate.plan()
        rows = await _log_rows(temp_engine, "create_table")
        await temp_engine.dispose()
        return report, rows

    report, rows = _run(scenario)
    assert report["dry_run"] is False
    assert len(report["applied"]) == len(Base.metadata.tables)
    assert {target for _, target, _, _ in rows} == set(Base.metadata.tables)


def test_second_run_is_a_noop(temp_engine):
    async def scenario():
        await migrate.plan()
        report = await migrate.plan()
        await temp_engine.dispose()
        return report

    report = _run(scenario)
    assert report["applied"] == []
    assert report["skipped"] == []


def test_dry_run_creates_no_tables(temp_engine):
    async def scenario():
        report = await migrate.plan(dry_run=True)
        tables = await _tables(temp_engine)
        await temp_engine.dispose()
        return report, tables

    report, tables = _run(scenario)
    assert report["dry_run"] is True
    assert report["applied"] == []
    assert len(report["skipped"]) == len(Base.metadata.tables)
    assert "agents" not in tables


def test_a_missing_column_is_added_back_and_logged(temp_engine):
    async def scenario():
        await migrate.plan()
        async with temp_engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE agents DROP COLUMN description"))
        report = await migrate.plan()
        rows = await _log_rows(temp_engine, "add_column")
        await temp_engine.dispose()
        return report, rows

    report, rows = _run(scenario)
    assert len(report["applied"]) == 1
    statement = report["applied"][0]
    assert statement.startswith('ALTER TABLE "agents" ADD COLUMN "description"')
    assert len(rows) == 1
    _kind, target, logged, checksum = rows[0]
    assert target == "agents.description"
    assert logged == statement
    # the checksum is stable (sha256), not the salted per-process hash()
    assert checksum == hashlib.sha256(statement.encode()).hexdigest()[:16]
