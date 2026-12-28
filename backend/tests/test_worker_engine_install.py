"""`engine_install` jobs: gated by --allow-install, run sequentially through `nash`."""
from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

from test_worker_flusher import load_worker


def make_worker(module, allow_install: bool):
    args = SimpleNamespace(path_map=[], name="box", keep_worktrees=False,
                           allow_install=allow_install)
    return module.Worker(ws=None, args=args)


def run(worker, payload):
    asyncio.run(worker.run_job(payload))
    frames = []
    while not worker._outbox.empty():
        frames.append(worker._outbox.get_nowait())
    return frames


def result_of(frames):
    return next(f["payload"] for f in frames if f["type"] == "result")


def progress_events(frames):
    return [e for f in frames if f["type"] == "event" for e in f["payload"]["events"]]


def test_without_the_flag_the_job_is_refused():
    worker_mod = load_worker()
    worker = make_worker(worker_mod, allow_install=False)
    result = result_of(run(worker, {"turn_id": "t-1", "kind": "engine_install",
                                     "engines": [{"name": "claude", "package": "claude-code",
                                                  "manager": "nash"}]}))
    assert result["status"] == "refused"
    assert "restart it with --allow-install" in result["error"]
    assert result["engines_out"] == []


def test_old_args_without_the_key_default_to_off():
    worker_mod = load_worker()
    args = SimpleNamespace(path_map=[], name="box", keep_worktrees=False)   # no allow_install
    assert worker_mod.Worker(ws=None, args=args).allow_install is False


def test_already_installed_engine_is_skipped_without_nash(monkeypatch):
    worker_mod = load_worker()
    monkeypatch.setattr(worker_mod.shutil, "which",
                        lambda name: "/usr/bin/" + name if name == "claude" else None)
    worker = make_worker(worker_mod, allow_install=True)
    frames = run(worker, {"turn_id": "t-2", "kind": "engine_install",
                          "engines": [{"name": "claude", "package": "claude-code",
                                       "manager": "nash", "verify": ["claude", "--version"],
                                       "version": ""}]})
    result = result_of(frames)
    assert result["status"] == "succeeded"
    assert result["engines_out"][0]["skipped"] == "already installed"
    assert [e["phase"] for e in progress_events(frames)] == ["checking", "done"]


def test_non_nash_manager_is_a_per_engine_error(monkeypatch):
    worker_mod = load_worker()
    monkeypatch.setattr(worker_mod.shutil, "which", lambda name: None)
    worker = make_worker(worker_mod, allow_install=True)
    result = result_of(run(worker, {"turn_id": "t-3", "kind": "engine_install",
                                     "engines": [{"name": "gemini", "package": "gemini-cli",
                                                  "manager": "npm", "verify": []}]}))
    assert result["status"] == "failed"
    assert result["engines_out"][0]["error"] == "unsupported install manager"


def test_install_runs_nash_per_engine_with_the_requested_version(monkeypatch, tmp_path):
    worker_mod = load_worker()
    nash = tmp_path / "nash"
    nash.write_text("#!/bin/sh\necho \"nash: $*\"\n")
    nash.chmod(0o755)
    monkeypatch.setattr(worker_mod.shutil, "which", lambda name: None)
    monkeypatch.setenv("PATH", str(tmp_path))

    worker = make_worker(worker_mod, allow_install=True)
    frames = run(worker, {"turn_id": "t-4", "kind": "engine_install",
                          "engines": [
                              {"name": "claude", "package": "claude-code", "manager": "nash",
                               "verify": ["claude", "--version"], "version": "1.2.3"},
                              {"name": "codex", "package": "codex-cli", "manager": "nash",
                               "verify": ["codex", "--version"], "version": ""}]})
    result = result_of(frames)
    assert result["status"] == "succeeded", result["error"]
    assert [e["name"] for e in result["engines_out"]] == ["claude", "codex"]
    # the command is executed as given: package[@version]
    assert "nash install claude-code@1.2.3" in result["text"]
    assert "nash install codex-cli" in result["text"]
    phases = [e["phase"] for e in progress_events(frames) if e["engine"] == "claude"]
    assert phases == ["checking", "installing", "verifying", "done"]


def test_cancel_before_start_yields_cancelled():
    worker_mod = load_worker()
    worker = make_worker(worker_mod, allow_install=True)
    worker.cancelled.add("t-5")
    result = result_of(run(worker, {"turn_id": "t-5", "kind": "engine_install", "engines": []}))
    assert result["status"] == "cancelled"


def test_run_job_dispatches_the_install_kind_to_the_install_path(monkeypatch):
    """`kind: engine_install` goes to run_install_job — not to the script or engine path."""
    worker_mod = load_worker()
    worker = make_worker(worker_mod, allow_install=False)
    calls = []
    monkeypatch.setattr(worker, "run_install_job",
                        lambda payload: calls.append("install") or asyncio.sleep(0))
    monkeypatch.setattr(worker, "run_script_job",
                        lambda payload: calls.append("script") or asyncio.sleep(0))
    asyncio.run(worker.run_job({"turn_id": "t-6", "kind": "engine_install", "engines": []}))
    assert calls == ["install"]


def test_engine_install_jobs_accept_cwd_and_ignore_it(monkeypatch):
    """`cwd`/`project_root` are accepted (machine-wide install) and the path map is not applied."""
    worker_mod = load_worker()
    monkeypatch.setattr(worker_mod.shutil, "which",
                        lambda name: "/usr/bin/" + name if name == "codex" else None)
    worker = make_worker(worker_mod, allow_install=True)
    result = result_of(run(worker, {"turn_id": "t-7", "kind": "engine_install",
                                     "cwd": "/no/such/dir", "project_root": "/no/such/dir",
                                     "engines": [{"name": "codex", "package": "codex-cli",
                                                  "manager": "nash", "verify": []}]}))
    assert result["status"] == "succeeded"
    assert result["engines_out"][0]["skipped"] == "already installed"



def test_cli_exposes_allow_install_off_by_default(monkeypatch):
    """The worker CLI has `--allow-install`, off by default, on when passed —
    parsed by the real `main()` parser (the run loop is stubbed out)."""
    worker_mod = load_worker()
    seen = []

    async def fake_main_async(args):
        seen.append(bool(getattr(args, "allow_install", None)))
        return 0

    monkeypatch.setattr(worker_mod, "main_async", fake_main_async)
    base = ["worker.py", "--url", "http://x", "--id", "r", "--secret", "s"]
    argv = sys.argv
    try:
        sys.argv = base
        assert worker_mod.main() == 0
        sys.argv = base + ["--allow-install"]
        assert worker_mod.main() == 0
    finally:
        sys.argv = argv
    assert seen == [False, True]

