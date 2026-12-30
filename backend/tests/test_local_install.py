"""Local engine installation (docs/local-engine-install-contract.md).

Subprocesses are always mocked — never a real `curl | bash`.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings  # noqa: E402
from app.engines import local_install  # noqa: E402
from app.engines.local_install import LOCAL_RUNNER_ID, run_local_install_job  # noqa: E402
from app.runners.installs import install_jobs  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_install_store():
    saved = dict(install_jobs._jobs)
    yield
    install_jobs._jobs.clear()
    install_jobs._jobs.update(saved)


def set_gate(monkeypatch, value: bool):
    object.__setattr__(settings, "allow_local_install", value)


def _ensure_db_importable() -> None:
    """Importing `app.api.routes` pulls in `app.db`, which creates an engine at
    import time and therefore needs `greenlet` + `aiosqlite`. Some sandboxes
    lack those two packages even though they are declared in
    `backend/requirements.txt`. Insert import-only stubs so the module loads;
    no test here opens a real connection (the POST test stubs `session_scope`
    with an in-memory fake), so the stubs are never exercised."""
    try:
        import greenlet  # noqa: F401
    except ImportError:
        import threading
        import types

        stub = types.ModuleType("greenlet")
        stub.getcurrent = lambda: threading.current_thread()

        class _Greenlet:  # minimal stand-in; never instantiated by these tests
            pass

        stub.greenlet = _Greenlet
        sys.modules["greenlet"] = stub
    try:
        import aiosqlite  # noqa: F401
    except ImportError:
        import types

        stub = types.ModuleType("aiosqlite")

        def _connect(*args, **kwargs):  # pragma: no cover - must not be called
            raise RuntimeError("aiosqlite is stubbed in this test environment")

        stub.connect = _connect

        class _Connection:  # SQLAlchemy probes `hasattr(Connection, "stop")`
            pass

        stub.Connection = _Connection
        # SQLAlchemy's dialect re-exports the sqlite3 error hierarchy + versions
        import sqlite3 as _sqlite3

        for _name in ("DatabaseError", "Error", "IntegrityError", "NotSupportedError",
                      "OperationalError", "ProgrammingError", "sqlite_version",
                      "sqlite_version_info"):
            setattr(stub, _name, getattr(_sqlite3, _name))
        sys.modules["aiosqlite"] = stub


def install_body(engines, **extra):
    _ensure_db_importable()
    from app.api.routes.schemas import EngineInstallIn
    return EngineInstallIn(engines=engines, **extra)


class _FakeDB:
    """In-memory stand-in for an AsyncSession: `_log` only calls `db.add`."""

    def __init__(self) -> None:
        self.added: list = []

    def add(self, obj) -> None:
        self.added.append(obj)


def fake_session_scope(record: list):
    """An async context manager yielding a `_FakeDB`, recording each use."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _scope():
        db = _FakeDB()
        record.append(db)
        yield db

    return _scope


# --- fake subprocesses -------------------------------------------------------
class _FakeStdout:
    def __init__(self, lines):
        self._lines = list(lines)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._lines:
            raise StopAsyncIteration
        return self._lines.pop(0)


class _HangingStdout:
    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(60)
        raise StopAsyncIteration


class FakeShellProc:
    def __init__(self, lines=(), returncode=0, hang=False):
        self.stdout = _HangingStdout() if hang else _FakeStdout(lines)
        self.returncode = returncode
        self.pid = 1 << 30                     # no such process group
        self.killed = False

    async def wait(self):
        return self.returncode


class FakeExecProc:
    def __init__(self, out=b"fake 1.0.0\n", returncode=0):
        self._out, self.returncode, self.pid = out, returncode, 1 << 30

    async def communicate(self):
        return self._out, None


def _make_bin(tmp_path, name):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    binary = bindir / name
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    return bindir


def _patch_spawns(monkeypatch, shell, exec_proc=None):
    async def spawn_shell(command, *, env=None):
        shell.calls.append((command, env))
        return shell.proc_for(command)

    async def spawn_exec(program, *args):
        return exec_proc or FakeExecProc()

    monkeypatch.setattr(local_install, "_spawn_shell", spawn_shell)
    monkeypatch.setattr(local_install, "_spawn_exec", spawn_exec)


class ShellScript:
    """Records shell calls; returns a proc per command from `procs` (by name
    substring) or the default."""
    def __init__(self, default=None, by_name=None):
        self.calls = []
        self.default = default or FakeShellProc([b"installing...\n", b"done\n"])
        self.by_name = by_name or {}

    def proc_for(self, command):
        for key, proc in self.by_name.items():
            if key in command:
                return proc
        return self.default


# --- gate / validation -------------------------------------------------------
def test_gate_flag_parsing():
    import app.config as config_mod
    saved = os.environ.pop("ALLOW_LOCAL_INSTALL", None)
    try:
        for raw, expected in (("1", True), ("true", True), ("yes", True),
                              ("on", True), ("0", False), ("false", False),
                              ("", False), ("nope", False)):
            os.environ["ALLOW_LOCAL_INSTALL"] = raw
            assert config_mod._flag("ALLOW_LOCAL_INSTALL", False) is expected
        os.environ.pop("ALLOW_LOCAL_INSTALL", None)
        assert config_mod._flag("ALLOW_LOCAL_INSTALL", False) is False
    finally:
        if saved is not None:
            os.environ["ALLOW_LOCAL_INSTALL"] = saved


def test_gate_off_is_403_and_engines_report_the_flag(monkeypatch):
    _ensure_db_importable()
    from app.api.routes import system as routes
    set_gate(monkeypatch, False)

    async def run():
        with pytest.raises(HTTPException) as exc:
            await routes.install_local_engines(install_body(["claude"]))
        assert exc.value.status_code == 403
        assert "ALLOW_LOCAL_INSTALL=1" in exc.value.detail
        assert "restart" in exc.value.detail

        out = await routes.system_engines()
        assert out["allow_local_install"] is False
        assert "engines" in out
        for key in ("install_methods", "install_in_progress", "install_last"):
            assert key in out
        assert out["install_in_progress"] is None and out["install_last"] is None
        assert out["install_methods"]["claude"]["command"] == (
            "curl -fsSL https://claude.ai/install.sh | bash")
        assert out["install_methods"]["claude"]["pinnable"] is True
        # the window shows what will really run once a version is typed
        assert out["install_methods"]["claude"]["command_version"].endswith("-- {version}")

    asyncio.run(run())


def test_validation_order_and_codes(monkeypatch):
    _ensure_db_importable()
    from app.api.routes import system as routes
    set_gate(monkeypatch, True)

    async def run():
        with pytest.raises(HTTPException) as unknown:
            await routes.install_local_engines(install_body(["claude", "nope"]))
        assert unknown.value.status_code == 400 and "nope" in unknown.value.detail
        assert "installable" in unknown.value.detail

        with pytest.raises(HTTPException) as dupe:
            await routes.install_local_engines(install_body(["claude", "claude"]))
        assert dupe.value.status_code == 400 and "duplicate" in dupe.value.detail

        with pytest.raises(HTTPException) as bad_version:
            await routes.install_local_engines(
                install_body(["claude"], version="1.2.3; rm -rf /"))
        assert bad_version.value.status_code == 400
        assert "bare release token" in bad_version.value.detail

        # a running local job blocks a second one (409)
        job = install_jobs.new(LOCAL_RUNNER_ID, ["claude"], None, 900.0)
        with pytest.raises(HTTPException) as busy:
            await routes.install_local_engines(install_body(["qwen"]))
        assert busy.value.status_code == 409 and "already running" in busy.value.detail
        install_jobs._jobs.pop(job.job_id, None)

    asyncio.run(run())


def test_timeout_s_out_of_range_is_422():
    with pytest.raises(ValidationError):
        install_body(["claude"], timeout_s=30)
    with pytest.raises(ValidationError):
        install_body(["claude"], timeout_s=3601)
    assert install_body(["claude"], timeout_s=60).timeout_s == 60


# --- endpoints ----------------------------------------------------------------
def test_post_returns_202_and_poll_reports_completion(tmp_path, monkeypatch):
    _ensure_db_importable()
    from app.api.routes import system as routes
    from app.engines.registry import resolve_install_spec
    set_gate(monkeypatch, True)
    audit_dbs: list = []
    monkeypatch.setattr(routes, "session_scope", fake_session_scope(audit_dbs))
    bindir = _make_bin(tmp_path, "claude")
    monkeypatch.setattr(local_install.shutil, "which", lambda _name: None)
    shell = ShellScript()
    _patch_spawns(monkeypatch, shell)
    published = []

    async def publish(topic, message):
        published.append((topic, message))
    monkeypatch.setattr(local_install.bus, "publish", publish)
    async def run():
        if True:
            # run the executor against the planted dir by patching the spec
            orig = routes.resolve_install_spec

            def _resolve_with_planted_dirs(name, version=""):
                resolved = orig(name, version)
                if resolved and name == "claude":
                    resolved["dirs"] = [str(bindir)]
                return resolved

            monkeypatch.setattr(routes, "resolve_install_spec",
                                _resolve_with_planted_dirs)
            accepted = await routes.install_local_engines(
                install_body(["claude"], version="1.2.3"))
            # the dispatch wrote an audit entry
            assert audit_dbs and audit_dbs[0].added
            assert audit_dbs[0].added[0].action == "local.engine_install"
            assert accepted["status"] == "dispatched"
            assert accepted["runner_id"] == "local"
            assert accepted["version"] == "1.2.3" and accepted["timeout_s"] == 900.0
            assert accepted["specs"][0]["command"].endswith("bash -s -- 1.2.3")

            for _ in range(300):
                job = install_jobs.get("local", accepted["job_id"])
                if job.done:
                    break
                await asyncio.sleep(0.01)
            assert shell.calls, "executor ran"
            assert shell.calls[0][0].endswith("bash -s -- 1.2.3")
            polled = await routes.get_local_install_job(accepted["job_id"])
            assert polled["status"] == "succeeded"
            assert polled["finished_at"] is not None
            assert polled["result"]["engines_out"][0]["status"] == "succeeded"
            assert polled["result"]["engines_out"][0]["version_installed"] == "fake 1.0.0"
            assert str(bindir) in os.environ["PATH"].split(os.pathsep)
            phases = [step["phase"] for step in polled["progress"]]
            assert phases[:2] == ["checking", "installing"]
            assert "output" in phases and "verifying" in phases and "done" in phases

            kinds = {(topic, msg["kind"]) for topic, msg in published}
            assert ("global", "local.engine_install") in kinds
            terminal = published[-1][1]
            assert terminal["finished"] is True and terminal["status"] == "succeeded"
            assert terminal["runner_id"] == "local" and terminal["error"] == ""

            last = await routes.system_engines()
            assert last["install_last"]["job_id"] == accepted["job_id"]
            assert last["install_in_progress"] is None

    asyncio.run(run())


def test_poll_unknown_and_other_runner_are_404(monkeypatch):
    _ensure_db_importable()
    from app.api.routes import system as routes

    async def run():
        with pytest.raises(HTTPException) as exc:
            await routes.get_local_install_job("no-such-job")
        assert exc.value.status_code == 404
        assert exc.value.detail == "unknown install job"

        job = install_jobs.new("some-machine", ["claude"], None, 900.0)
        with pytest.raises(HTTPException) as exc2:
            await routes.get_local_install_job(job.job_id)
        assert exc2.value.status_code == 404
        install_jobs._jobs.pop(job.job_id, None)

    asyncio.run(run())


# --- executor ------------------------------------------------------------------
def _run_job(specs, timeout_s=900.0, version=None):
    job = install_jobs.new(LOCAL_RUNNER_ID, [s["name"] for s in specs],
                           version, timeout_s, specs=specs)
    asyncio.run(run_local_install_job(job))
    return job


def test_executor_failure_does_not_abort_the_batch(tmp_path, monkeypatch):
    from app.engines.registry import resolve_install_spec
    monkeypatch.setattr(local_install.shutil, "which", lambda _name: None)
    shell = ShellScript(by_name={
        "claude.ai": FakeShellProc([b"boom\n"], returncode=1),
        "chatgpt.com": FakeShellProc([b"ok\n"], returncode=0),
    })
    _patch_spawns(monkeypatch, shell)
    bindir = _make_bin(tmp_path, "codex")
    spec_ok = resolve_install_spec("codex")
    spec_ok["dirs"] = [str(bindir)]
    job = _run_job([resolve_install_spec("claude"), spec_ok])
    assert job.status == "partial"
    assert job.result["engines_out"][0]["status"] == "failed"
    assert "exit code 1" in job.result["engines_out"][0]["error"]
    assert job.result["engines_out"][1]["status"] == "succeeded"
    assert "claude" in job.error()


def test_executor_timeout_kills_the_job(tmp_path, monkeypatch):
    """A hanging installer is cut at the deadline and the job ends as
    `timeout` instead of leaving the process running."""
    from app.engines.registry import resolve_install_spec
    monkeypatch.setattr(local_install.shutil, "which", lambda _name: None)
    shell = ShellScript(default=FakeShellProc(hang=True))
    _patch_spawns(monkeypatch, shell)
    job = _run_job([resolve_install_spec("claude")], timeout_s=0.1)
    assert job.status == "timeout"
    assert "timeout exceeded" in job.error()
    assert len(shell.calls) == 1                        # installer was started, then cut


def test_verify_failure_marks_engine_failed(tmp_path, monkeypatch):
    from app.engines.registry import resolve_install_spec
    monkeypatch.setattr(local_install.shutil, "which", lambda _name: None)
    shell = ShellScript()
    _patch_spawns(monkeypatch, shell, exec_proc=FakeExecProc(returncode=1))
    bindir = _make_bin(tmp_path, "claude")
    spec = resolve_install_spec("claude")
    spec["dirs"] = [str(bindir)]
    job = _run_job([spec])
    assert job.status == "failed"
    assert job.result["engines_out"][0]["status"] == "failed"
    assert "verification failed" in job.result["engines_out"][0]["error"]


def test_locate_adds_binary_dir_to_path(tmp_path, monkeypatch):
    bindir = _make_bin(tmp_path, "qwen")
    monkeypatch.setattr(local_install.shutil, "which", lambda _name: None)
    monkeypatch.setenv("PATH", "/usr/bin")
    path, added = local_install._install_locate("qwen", [str(bindir)])
    assert path == str(bindir / "qwen") and added == str(bindir)
    assert os.environ["PATH"].split(os.pathsep)[0] == str(bindir)


def test_routes_registered():
    _ensure_db_importable()
    from app.api.routes.system import router
    paths = {(method, route.path) for route in router.routes
             for method in getattr(route, "methods", set())}
    assert ("POST", "/system/engines/install") in paths
    assert ("GET", "/system/engines/install/{job_id}") in paths
    assert ("GET", "/system/engines") in paths
