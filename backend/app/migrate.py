"""Lightweight schema migrator — `create_all` plus missing columns.

We do not use Alembic (a deliberate decision: fewer moving parts), but `create_all`
only creates *new tables* and will not add a column to an existing one. This module:

  1. adds missing tables (create_all),
  2. adds missing columns via `ALTER TABLE … ADD COLUMN` (dialect-aware:
     SQLite / PostgreSQL) and logs every change in the `schema_migrations` table,
  3. never drops or retypes existing columns — that is done deliberately,
     by hand, after review.

Usage:
    ./migrate.sh            # apply
    ./migrate.sh --dry-run  # only show what would be done
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from . import models  # noqa: F401  (registers the tables in the metadata)
from .config import settings
from .db import Base, engine

log = logging.getLogger("orchestrator.migrate")

_LOG_TABLE = "schema_migrations"


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _default_sql(dialect_name: str, default) -> str | None:
    if default is None or not getattr(default, "is_scalar", False):
        return None
    value = default.arg
    if callable(value):
        return None
    if isinstance(value, bool):
        if dialect_name == "postgresql":
            return "DEFAULT TRUE" if value else "DEFAULT FALSE"
        return "DEFAULT 1" if value else "DEFAULT 0"
    if isinstance(value, (int, float)):
        return f"DEFAULT {value}"
    if isinstance(value, str):
        return "DEFAULT '" + value.replace("'", "''") + "'"
    return None


def _column_ddl(dialect, column: sa.Column) -> str:
    parts = [_quote(column.name), column.type.compile(dialect=dialect)]
    default = _default_sql(dialect.name, column.default)
    if default:
        parts.append(default)
    return " ".join(parts)


async def _existing_tables(conn: AsyncConnection) -> set[str]:
    return set(await conn.run_sync(lambda sc: sa.inspect(sc).get_table_names()))


async def _existing_columns(conn: AsyncConnection, table: str) -> dict[str, dict]:
    rows = await conn.run_sync(lambda sc: sa.inspect(sc).get_columns(table))
    return {row["name"]: row for row in rows}


def _log_table_ddl(dialect_name: str) -> str:
    """The migration-log table, per dialect.

    SQLite: `INTEGER PRIMARY KEY AUTOINCREMENT` (the rowid alias). PostgreSQL:
    a `BIGSERIAL` sequence and `TIMESTAMPTZ` — `AUTOINCREMENT` is SQLite-only
    syntax, and creating the table with it used to crash the whole migration
    on PostgreSQL (`syntax error at or near "AUTOINCREMENT"`) before the
    PostgreSQL branch ever got a chance to run.
    """
    if dialect_name == "postgresql":
        return (
            f"CREATE TABLE IF NOT EXISTS {_LOG_TABLE} ("
            "id BIGSERIAL PRIMARY KEY, "
            "applied_at TIMESTAMPTZ, "
            "kind VARCHAR(24), "
            "target VARCHAR(200), "
            "statement TEXT, "
            "checksum VARCHAR(64))"
        )
    return (
        f"CREATE TABLE IF NOT EXISTS {_LOG_TABLE} ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "applied_at TIMESTAMP, "
        "kind VARCHAR(24), "
        "target VARCHAR(200), "
        "statement TEXT, "
        "checksum VARCHAR(64))"
    )


async def _ensure_log_table(conn: AsyncConnection) -> None:
    await conn.execute(sa.text(_log_table_ddl(conn.dialect.name)))


async def _log(conn: AsyncConnection, kind: str, target: str, statement: str) -> None:
    await conn.execute(sa.text(
        f"INSERT INTO {_LOG_TABLE} (applied_at, kind, target, statement, checksum) "
        "VALUES (:ts, :kind, :target, :stmt, :sum)"),
        {"ts": datetime.now(UTC), "kind": kind, "target": target,
         "stmt": statement,
         "sum": hashlib.sha256(statement.encode()).hexdigest()[:16]})


async def plan(dry_run: bool = False) -> dict:
    """Returns and (optionally) applies the missing pieces of the schema."""
    applied: list[str] = []
    skipped: list[str] = []

    async with engine.begin() as conn:
        before = await _existing_tables(conn)
        pending_tables = [t for t in Base.metadata.tables if t not in before]
        await _ensure_log_table(conn)
        if dry_run:
            skipped.extend(f"CREATE TABLE {t}" for t in pending_tables)
        else:
            await conn.run_sync(Base.metadata.create_all)
            for table in pending_tables:
                statement = f"CREATE TABLE {table}"
                await _log(conn, "create_table", table, statement)
                applied.append(statement)

        for table_name, table in Base.metadata.tables.items():
            if dry_run and table_name in pending_tables:
                continue
            existing = await _existing_columns(conn, table_name)
            for column in table.columns:
                if column.name in existing:
                    continue
                ddl = _column_ddl(conn.dialect, column)
                statement = f"ALTER TABLE {_quote(table_name)} ADD COLUMN {ddl}"
                if dry_run:
                    skipped.append(statement)
                    continue
                try:
                    await conn.execute(sa.text(statement))
                    await _log(conn, "add_column", f"{table_name}.{column.name}", statement)
                    applied.append(statement)
                except sa.exc.DBAPIError as exc:  # e.g. NOT NULL without a default
                    log.error("could not add %s.%s: %s", table_name, column.name, exc)
                    skipped.append(statement + "  -- SKIPPED (error)")

    return {
        "applied": applied,
        "skipped": skipped,
        "database": settings.database_url.split("?")[0],
        "dry_run": dry_run,
    }


def _print_report(report: dict) -> None:
    print(f"Database: {report['database']}")
    if report["dry_run"]:
        print("Mode: --dry-run (nothing was changed)\n")
    if report["applied"]:
        print("Applied:")
        for item in report["applied"]:
            print(f"  + {item}")
    if report["skipped"]:
        print("Pending (not applied):")
        for item in report["skipped"]:
            print(f"  ~ {item}")
    if not report["applied"] and not report["skipped"]:
        print("Schema is up to date — nothing to do.")


async def _run(dry_run: bool) -> int:
    report = await plan(dry_run=dry_run)
    _print_report(report)
    await engine.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Orchestrator schema migrations")
    parser.add_argument("--dry-run", action="store_true", help="show the plan without changes")
    parser.add_argument("--json", action="store_true", help="report as JSON")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.json:
        report = asyncio.run(plan(dry_run=args.dry_run))
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    return asyncio.run(_run(args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
