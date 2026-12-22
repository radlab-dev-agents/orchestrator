"""The whole application on a throwaway database, for tests that run flows and
chats for real (queue runner, flow supervisor, `demo` engine as a subprocess)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app import runner as runner_mod
from app.api.routes import flows as flows_routes
from app.api.routes import sessions as sessions_routes
from app.config import settings
from app.flows import engine as engine_mod
from app.models import Agent, Flow, FlowRun, Project, Turn


@pytest.fixture(name="app_env")
def app_env_fixture(tmp_path, monkeypatch):
    """A fresh database and data directory for the whole application."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
                                 connect_args={"timeout": 30})

    @sa.event.listens_for(engine.sync_engine, "connect")
    def _wal(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.close()

    monkeypatch.setattr(db_mod, "engine", engine)
    monkeypatch.setattr(db_mod, "SessionLocal",
                        async_sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setenv("DEMO_DELAY", "0.04")
    previous = settings.data_dir
    object.__setattr__(settings, "data_dir", tmp_path / "data")
    for sub in ("", "worktrees", "logs", "artifacts", "uploads"):
        (tmp_path / "data" / sub).mkdir(parents=True, exist_ok=True)
    (tmp_path / "project").mkdir()
    yield tmp_path
    object.__setattr__(settings, "data_dir", previous)


def run_app(monkeypatch, scenario):
    """Run `scenario(runner, supervisor)` with a started queue runner."""
    async def main():
        await db_mod.init_db()
        queue = runner_mod.Runner()
        for module in (runner_mod, flows_routes, sessions_routes):
            monkeypatch.setattr(module, "runner", queue)
        supervisor = engine_mod.FlowSupervisor()
        for module in (engine_mod, flows_routes):     # sub-flows and the routes use it
            monkeypatch.setattr(module, "supervisor", supervisor)
        await queue.start()
        try:
            return await asyncio.wait_for(scenario(queue, supervisor), 90)
        finally:
            await supervisor.stop()
            await queue.stop()
            await db_mod.engine.dispose()

    return asyncio.run(main())


async def make_agent(tmp_path, name: str, **fields) -> str:
    async with db_mod.session_scope() as s:
        project = (await s.execute(sa.select(Project))).scalars().first()
        if project is None:
            project = Project(name="P", root_path=str(tmp_path / "project"))
            s.add(project)
            await s.flush()
        fields.setdefault("isolate_worktree", False)
        agent = Agent(name=name, slug=name.lower(), engine="demo", project_id=project.id,
                      **fields)
        s.add(agent)
        await s.flush()
        return agent.id


async def make_flow(name: str, graph: dict, **fields) -> str:
    async with db_mod.session_scope() as s:
        project = (await s.execute(sa.select(Project))).scalars().first()
        flow = Flow(name=name, project_id=project.id if project else None, graph=graph,
                    **fields)
        s.add(flow)
        await s.flush()
        return flow.id


async def wait_for_runs(run_ids: list[str]) -> dict:
    """Poll until every run ends; also the peaks of running turns and runs."""
    seen = {"turns": 0, "runs": 0, "queued": False, "statuses": []}
    while True:
        async with db_mod.session_scope() as s:
            turns = (await s.execute(sa.select(Turn.status))).scalars().all()
            runs = {r.id: r for r in (await s.execute(sa.select(FlowRun))).scalars().all()}
        seen["turns"] = max(seen["turns"], sum(t == "running" for t in turns))
        top = [r for r in runs.values() if not r.parent_run_id]
        seen["runs"] = max(seen["runs"], sum(r.status == "running" for r in top))
        seen["queued"] = seen["queued"] or "queued" in turns
        seen["statuses"].append(tuple(runs[i].status for i in run_ids))
        if all(runs[i].status in ("succeeded", "failed", "cancelled") for i in run_ids):
            seen["final"] = [runs[i].status for i in run_ids]
            return seen
        await asyncio.sleep(0.05)
