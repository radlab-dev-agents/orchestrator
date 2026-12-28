"""Machine details + remote engine installation (docs/worker-engines-api.md)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import Base  # noqa: E402
from app.models import Runner  # noqa: E402
from app.runners import installs as installs_mod  # noqa: E402
from app.runners.hub import RunnerConn, RunnerHub  # noqa: E402


class FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, message: dict) -> None:
        self.sent.append(message)

    async def close(self, code: int = 1000) -> None:
        return None


def install_body(engines, **extra):
    from app.api.routes.schemas import EngineInstallIn
    return EngineInstallIn(engines=engines, **extra)


async def scenario_db(tmp_path, monkeypatch):
    """A fresh database for the application (like app_harness, minus the queue);
    the module globals are monkeypatched so every other test keeps its own DB."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app import db as db_mod
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'runners.db'}")
    monkeypatch.setattr(db_mod, "engine", engine)
    monkeypatch.setattr(db_mod, "SessionLocal",
                        async_sessionmaker(engine, expire_on_commit=False))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await db_mod.init_db()
    return engine


async def create_runner(name: str = "box") -> str:
    from app.api.routes.runners import create_runner
    from app.db import session_scope

    out = await create_runner(SimpleNamespace(name=name, tag_ids=None))
    async with session_scope() as db:
        await db.execute(sa.update(Runner).where(Runner.id == out["id"])
                         .values(capabilities={"engines": [{"name": "claude"}],
                                               "host": "stored"}))
    return out["id"]


def test_install_recipes_are_the_allowlist():
    from app.engines.registry import install_recipe, installable_names

    assert installable_names() == ["claude", "codex", "copilot", "qwen", "opencode", "gemini"]
    assert install_recipe("demo") is None and install_recipe("custom") is None
    assert install_recipe("nope") is None and install_recipe("") is None
    recipe = install_recipe("claude")
    assert recipe["manager"] == "nash" and recipe["package"] == "claude-code"
    assert recipe["verify"] == ["claude", "--version"]
    recipe["package"] = "tampered"                # copies — the registry stays safe
    assert install_recipe("claude")["package"] == "claude-code"


def test_machine_details_live_and_cached(tmp_path, monkeypatch):
    from app.api.routes import runners as routes

    async def run():
        engine = await scenario_db(tmp_path, monkeypatch)
        try:
            runner_id = await create_runner()
            snapshot: dict = {"other": {"capabilities": {}, "busy": 0, "connected_at": "x"}}
            monkeypatch.setattr(routes, "hub", SimpleNamespace(
                snapshot=lambda: snapshot, get=lambda _rid: None))

            detail = await routes.get_runner(runner_id)
            assert detail["engines"] == [{"name": "claude"}], "last stored hello wins"
            assert detail["engines_live"] is False
            assert detail["host"] == "stored"
            assert detail["worker"] == {"connected_at": None, "allow_install": False}
            assert detail["install_in_progress"] is None
            assert detail["agents"] == 0 and detail["commands"] == 0
            assert detail["tags"] == []

            # online: live capabilities win, missing allow_install (old worker) -> false
            snapshot[runner_id] = {"busy": 1, "connected_at": "2026-12-28T10:00:00+00:00",
                                   "capabilities": {"engines": [{"name": "codex"}],
                                                    "host": "live"}}
            live = await routes.get_runner(runner_id)
            assert live["engines"] == [{"name": "codex"}] and live["engines_live"] is True
            assert live["host"] == "live" and live["online"] is True and live["busy"] == 1
            assert live["worker"]["allow_install"] is False

            snapshot[runner_id]["capabilities"]["allow_install"] = True
            assert (await routes.get_runner(runner_id))["worker"]["allow_install"] is True

            with pytest.raises(HTTPException) as exc:
                await routes.get_runner("nope")
            assert exc.value.status_code == 404
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_install_dispatches_a_job_and_polls_it(tmp_path, monkeypatch):
    from app.api.routes import runners as routes
    from app.db import session_scope
    from app.runners.hub import hub

    async def run():
        engine = await scenario_db(tmp_path, monkeypatch)
        try:
            runner_id = await create_runner()
            real_hub = RunnerHub()
            monkeypatch.setattr(hub, "_conns", real_hub._conns)
            socket = FakeWS()
            await real_hub.attach(RunnerConn(runner_id=runner_id, ws=socket,
                                             capabilities={"allow_install": True}))
            published: list[dict] = []

            async def publish(topic, message):
                published.append((topic, message))
            monkeypatch.setattr(routes.bus, "publish", publish)

            accepted = await routes.install_runners_engines(runner_id, install_body(
                ["claude", "codex"], version="1.2.3"))
            assert accepted["status"] == "dispatched" and accepted["runner_id"] == runner_id
            assert accepted["engines"] == ["claude", "codex"]
            assert accepted["version"] == "1.2.3" and accepted["timeout_s"] == 900.0

            # the worker gets the resolved recipes, one entry per engine (WORKER_SPEC §1)
            for _ in range(200):
                if socket.sent:
                    break
                await asyncio.sleep(0.01)
            payload = socket.sent[0]["payload"]
            assert payload["kind"] == "engine_install"
            assert payload["turn_id"] == accepted["job_id"]
            assert payload["timeout_s"] == 900.0
            assert payload["engines"] == [
                {"name": "claude", "manager": "nash", "package": "claude-code",
                 "verify": ["claude", "--version"], "version": "1.2.3"},
                {"name": "codex", "manager": "nash", "package": "codex-cli",
                 "verify": ["codex", "--version"], "version": "1.2.3"}]

            # a second install on the same machine is refused while this one runs
            with pytest.raises(HTTPException) as busy:
                await routes.install_runners_engines(runner_id, install_body(["qwen"]))
            assert busy.value.status_code == 409
            assert "already running" in busy.value.detail
            assert routes.install_jobs.progress_for(runner_id).job_id == accepted["job_id"]

            # progress events land in the record AND on the global bus
            callback = real_hub.get(runner_id).handlers[accepted["job_id"]]
            await callback({"kind": "engine_install_progress", "engine": "claude",
                            "phase": "installing", "message": "nash install claude-code",
                            "at": "2026-12-28T10:00:01+00:00"})
            topic, step = published[-1]
            assert topic == "global"
            assert step["kind"] == "runner.engine_install" and step["status"] == "running"
            assert step["engine"] == "claude" and step["phase"] == "installing"

            real_hub.get(runner_id).inflight[accepted["job_id"]].set_result({
                "kind": "engine_install", "status": "succeeded", "exit_code": 0,
                "engines_out": [{"name": "claude"}]})

            # the dispatch task finalises the job — give the loop a few turns
            for _ in range(200):
                if routes.install_jobs.get(runner_id, accepted["job_id"]).done:
                    break
                await asyncio.sleep(0.01)

            polled = await routes.get_runner_install_job(runner_id, accepted["job_id"])
            assert polled["status"] == "succeeded"
            assert polled["finished_at"] is not None
            assert polled["result"]["engines_out"] == [{"name": "claude"}]
            assert polled["progress"] == [{"engine": "claude", "phase": "installing",
                                           "message": "nash install claude-code",
                                           "at": "2026-12-28T10:00:01+00:00"}]
            assert published[-1][1]["finished"] is True
            assert published[-1][1]["status"] == "succeeded"

            # the machine is free again, and no job is "in progress"
            async with session_scope() as db:
                await db.execute(sa.delete(Runner).where(Runner.id != runner_id))
            detail = await routes.get_runner(runner_id)
            assert detail["install_in_progress"] is None
            with pytest.raises(HTTPException) as gone:
                await routes.get_runner_install_job(runner_id, "no-such-job")
            assert gone.value.status_code == 404
            await real_hub.detach(real_hub.get(runner_id))
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_install_job_store_rules():
    install_store = installs_mod.InstallJobs(ring=3)
    runner_id = "r1"
    first = install_store.new(runner_id, ["claude"], None, 900.0)
    second = install_store.new(runner_id, ["codex"], "2.0", 60.0)
    third = install_store.new(runner_id, ["qwen"], None, 900.0)
    fourth = install_store.new(runner_id, ["gemini"], None, 900.0)

    # the ring keeps only the newest jobs; jobs never leak across machines
    assert install_store.get(runner_id, first.job_id) is None
    assert install_store.get(runner_id, second.job_id) is not None
    assert install_store.get("someone-else", fourth.job_id) is None
    assert install_store.progress_for(runner_id) is second
    assert install_store.progress_for("r2") is None

    install_store.on_progress(third, {"engine": "qwen", "phase": "checking",
                                      "message": "m", "at": "t"})
    assert third.status == "running" and third.progress == [
        {"engine": "qwen", "phase": "checking", "message": "m", "at": "t"}]
    install_store.finish(third, {"status": "refused"}, "refused")
    assert third.out()["status"] == "refused" and third.out()["finished_at"]
    assert install_store.progress_for(runner_id) is second


def test_install_validation_and_conflicts(tmp_path, monkeypatch):
    from app.api.routes import runners as routes

    class OfflineHub:
        def get(self, runner_id):
            return None

    async def run():
        engine = await scenario_db(tmp_path, monkeypatch)
        try:
            runner_id = await create_runner()
            monkeypatch.setattr(routes, "hub", OfflineHub())

            with pytest.raises(HTTPException) as missing:      # 404 comes first
                await routes.install_runners_engines("nope", install_body(["claude"]))
            assert missing.value.status_code == 404

            with pytest.raises(HTTPException) as unknown:      # 400 even when offline
                await routes.install_runners_engines(runner_id, install_body(["claude", "npm"]))
            assert unknown.value.status_code == 400
            assert "npm" in unknown.value.detail

            with pytest.raises(HTTPException) as dupe:         # duplicates rejected
                await routes.install_runners_engines(runner_id, install_body(["claude", "claude"]))
            assert dupe.value.status_code == 400
            assert "duplicate" in dupe.value.detail

            with pytest.raises(HTTPException) as offline:
                await routes.install_runners_engines(runner_id, install_body(["claude"]))
            assert offline.value.status_code == 409
            assert "offline" in offline.value.detail

            # online, but one job is already in flight
            monkeypatch.setattr(routes, "hub", SimpleNamespace(get=lambda _rid: object()))
            job = routes.install_jobs.new(runner_id, ["claude"], None, 900.0)
            with pytest.raises(HTTPException) as busy:
                await routes.install_runners_engines(runner_id, install_body(["qwen"]))
            assert busy.value.status_code == 409
            assert "already running" in busy.value.detail
            install_store_jobs = routes.install_jobs
            install_store_jobs._jobs.pop(job.job_id, None)
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_details_and_install_routes_are_registered():
    from app.api.routes.runners import router

    paths = {(method, route.path) for route in router.routes
             for method in getattr(route, "methods", set())}
    assert ("GET", "/runners/{runner_id}") in paths
    assert ("POST", "/runners/{runner_id}/engines/install") in paths
    assert ("GET", "/runners/{runner_id}/engines/install/{job_id}") in paths

def test_machine_details_report_a_running_install_and_the_allowlist(tmp_path, monkeypatch):
    """GET detail shows `install_in_progress` + `worker.allow_install`; POST rejects
    an engine outside the allowlist (400), including `demo`/`custom` (even offline)."""
    from app.api.routes import runners as routes
    from app.api.routes.schemas import EngineInstallIn

    class OfflineHub:
        def snapshot(self):
            return {}

        def get(self, runner_id):
            return None

    async def run():
        engine = await scenario_db(tmp_path, monkeypatch)
        try:
            runner_id = await create_runner()
            monkeypatch.setattr(routes, "hub", OfflineHub())

            job = routes.install_jobs.new(runner_id, ["claude"], None, 900.0)
            detail = await routes.get_runner(runner_id)
            assert detail["install_in_progress"] == {
                "job_id": job.job_id, "engines": ["claude"], "started_at": job.started_at}
            assert detail["engines_live"] is False

            with pytest.raises(HTTPException) as demo:
                await routes.install_runners_engines(runner_id, EngineInstallIn(engines=["demo"]))
            assert demo.value.status_code == 400 and "demo" in demo.value.detail

            with pytest.raises(HTTPException) as custom:
                await routes.install_runners_engines(runner_id, EngineInstallIn(engines=["custom"]))
            assert custom.value.status_code == 400 and "custom" in custom.value.detail

            with pytest.raises(HTTPException) as offline:
                await routes.install_runners_engines(runner_id, EngineInstallIn(engines=["claude"]))
            assert offline.value.status_code == 409
            assert "offline" in offline.value.detail

            routes.install_jobs._jobs.pop(job.job_id, None)
        finally:
            await engine.dispose()

    asyncio.run(run())
