"""`engine_install` jobs: gated by --allow-install, they run the vendor's own
installer script (`curl -fsSL … | sh`), stream its output back and report the
reason when it fails.

The server resolves the recipe and sends the finished command; this side only
executes what it is given — so the tests drive the worker with the payload the
server really sends.
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

from test_worker_flusher import load_worker


def make_worker(module, allow_install: bool):
    """`main()`'s namespace, trimmed to what the install path touches."""
    args = SimpleNamespace(path_map=[], name="box", keep_worktrees=False,
                           allow_install=allow_install, scope=[], max_concurrency=1)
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


def spec(name="claude", command="", version="", verify=None, dirs=None, method="script",
         env=None):
    """One `engines[]` entry, exactly as the server resolves it."""
    return {"name": name, "method": method, "command": command, "version": version,
            "verify": verify if verify is not None else [name, "--version"],
            "dirs": dirs or [], "env": env or {}, "source": "https://example.invalid/i"}


def executable(path, body: str):
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_without_the_flag_the_job_is_refused():
    worker_mod = load_worker()
    worker = make_worker(worker_mod, allow_install=False)
    result = result_of(run(worker, {"turn_id": "t-1", "kind": "engine_install",
                                    "engines": [spec(command="true")]}))
    assert result["status"] == "refused"
    assert "restart it with --allow-install" in result["error"]
    assert result["engines_out"] == []


def test_old_args_without_the_key_default_to_off():
    worker_mod = load_worker()
    args = SimpleNamespace(path_map=[], name="box", keep_worktrees=False)   # no allow_install
    assert worker_mod.Worker(ws=None, args=args).allow_install is False


def test_already_installed_engine_is_skipped_without_the_installer(monkeypatch):
    worker_mod = load_worker()
    monkeypatch.setattr(worker_mod.shutil, "which",
                        lambda name: "/usr/bin/" + name if name == "claude" else None)
    worker = make_worker(worker_mod, allow_install=True)
    frames = run(worker, {"turn_id": "t-2", "kind": "engine_install",
                          "engines": [spec(command="should-never-run")],
                          "timeout_s": 60})
    result = result_of(frames)
    assert result["status"] == "succeeded"
    assert result["engines_out"][0]["skipped"] == "already installed"
    assert [e["phase"] for e in progress_events(frames)] == ["checking", "done"]


def test_unknown_method_is_a_per_engine_error(monkeypatch):
    worker_mod = load_worker()
    monkeypatch.setattr(worker_mod.shutil, "which", lambda name: None)
    worker = make_worker(worker_mod, allow_install=True)
    result = result_of(run(worker, {"turn_id": "t-3", "kind": "engine_install",
                                    "engines": [spec(name="gemini", method="brew",
                                                     command="brew install gemini-cli")],
                                    "timeout_s": 60}))
    assert result["status"] == "failed"
    assert result["engines_out"][0]["error"] == "unsupported install method"


def test_the_resolved_command_runs_and_its_output_is_streamed(monkeypatch, tmp_path):
    worker_mod = load_worker()
    installer = executable(tmp_path / "install-codex.sh",
                           "echo 'downloading codex 0.40.0'\necho 'extracting'\necho 'installed'\n")
    monkeypatch.setattr(worker_mod.shutil, "which", lambda name: None)
    worker = make_worker(worker_mod, allow_install=True)
    command = f"sh {installer}"
    frames = run(worker, {"turn_id": "t-4", "kind": "engine_install",
                          "engines": [spec(name="codex", command=command, version="0.40.0")],
                          "timeout_s": 60})
    result = result_of(frames)
    assert result["status"] == "succeeded", result["error"]
    entry = result["engines_out"][0]
    assert entry["command"] == command
    assert entry["version_requested"] == "0.40.0"
    assert entry["exit_code"] == 0
    # every line the installer printed is in the tail, and streamed live
    assert "extracting" in entry["output_tail"]
    streamed = [e["message"] for e in progress_events(frames) if e["phase"] == "output"]
    assert streamed == ["downloading codex 0.40.0", "extracting", "installed"]
    assert [e["phase"] for e in progress_events(frames)] == [
        "checking", "installing", "output", "output", "output", "verifying", "done"]
    assert command in result["text"]


def test_a_failing_installer_reports_the_last_line_as_the_reason(monkeypatch, tmp_path):
    worker_mod = load_worker()
    installer = executable(tmp_path / "install-fail.sh",
                           "echo 'starting'\necho 'Error: no such release' >&2\nexit 1\n")
    monkeypatch.setattr(worker_mod.shutil, "which", lambda name: None)
    worker = make_worker(worker_mod, allow_install=True)
    frames = run(worker, {"turn_id": "t-5", "kind": "engine_install",
                          "engines": [spec(name="qwen", command=f"sh {installer}")],
                          "timeout_s": 60})
    result = result_of(frames)
    assert result["status"] == "failed"
    entry = result["engines_out"][0]
    assert entry["exit_code"] == 1
    assert "exit code 1" in entry["error"]
    assert "no such release" in entry["error"]          # the reason, not just the code
    assert result["error"].startswith("qwen: exit code 1")
    assert [e["phase"] for e in progress_events(frames)][-1] == "error"


def test_colour_codes_are_stripped_from_streamed_lines(monkeypatch, tmp_path):
    worker_mod = load_worker()
    installer = executable(tmp_path / "install-colour.sh",
                           "printf '\\033[0;32mgreen\\033[0m and \\033[1;31mred\\033[0m\\n'\n")
    monkeypatch.setattr(worker_mod.shutil, "which", lambda name: None)
    worker = make_worker(worker_mod, allow_install=True)
    frames = run(worker, {"turn_id": "t-6", "kind": "engine_install",
                          "engines": [spec(name="opencode", command=f"sh {installer}")],
                          "timeout_s": 60})
    streamed = [e["message"] for e in progress_events(frames) if e["phase"] == "output"]
    assert streamed == ["green and red"]


def test_a_cli_outside_the_worker_path_is_found_and_added(monkeypatch, tmp_path):
    worker_mod = load_worker()
    bin_dir = tmp_path / "home" / ".opencode" / "bin"
    bin_dir.mkdir(parents=True)
    executable(bin_dir / "opencode", "echo 'opencode 1.2.3'\n")
    installer = executable(tmp_path / "install-ok.sh", "echo 'done'\n")
    monkeypatch.setattr(worker_mod.shutil, "which", lambda name: None)
    original = os.environ.get("PATH", "")
    try:
        worker = make_worker(worker_mod, allow_install=True)
        result = result_of(run(worker, {"turn_id": "t-7", "kind": "engine_install",
                                        "engines": [spec(name="opencode",
                                                         command=f"sh {installer}",
                                                         dirs=[str(bin_dir)])],
                                        "timeout_s": 60}))
        entry = result["engines_out"][0]
        assert entry["path"] == str(bin_dir / "opencode")
        assert entry["path_added"] == str(bin_dir)
        assert entry["version_installed"] == "opencode 1.2.3"
        # and the next process this worker starts can find it
        assert os.environ["PATH"].split(os.pathsep)[0] == str(bin_dir)
    finally:
        os.environ["PATH"] = original


def test_a_successful_install_announces_the_engines_again(monkeypatch, tmp_path):
    """The panel's engines table comes from the connect frame — without a second
    hello a successful install would still read "✗ not installed"."""
    worker_mod = load_worker()
    installer = executable(tmp_path / "install-hello.sh", "echo 'ok'\n")
    monkeypatch.setattr(worker_mod.shutil, "which", lambda name: None)

    async def fake_capabilities():
        return [{"name": "claude", "label": "Claude", "installed": True, "version": "2.0"}]

    monkeypatch.setattr(worker_mod, "engine_capabilities", fake_capabilities)
    worker = make_worker(worker_mod, allow_install=True)
    frames = run(worker, {"turn_id": "t-8", "kind": "engine_install",
                          "engines": [spec(command=f"sh {installer}")], "timeout_s": 60})
    assert result_of(frames)["status"] == "succeeded"
    hello = [f["payload"] for f in frames if f["type"] == "hello"]
    assert len(hello) == 1
    assert hello[0]["engines"] == [{"name": "claude", "label": "Claude",
                                    "installed": True, "version": "2.0"}]
    assert hello[0]["allow_install"] is True
    assert hello[0]["version"] == worker_mod.WORKER_VERSION


def test_a_refused_install_does_not_announce_anything():
    worker_mod = load_worker()
    worker = make_worker(worker_mod, allow_install=False)
    frames = run(worker, {"turn_id": "t-9", "kind": "engine_install",
                          "engines": [spec(command="true")]})
    assert [f["type"] for f in frames] == ["result"]


def test_cancel_before_start_yields_cancelled():
    worker_mod = load_worker()
    worker = make_worker(worker_mod, allow_install=True)
    worker.cancelled.add("t-10")
    result = result_of(run(worker, {"turn_id": "t-10", "kind": "engine_install",
                                    "engines": [], "timeout_s": 60}))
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
    asyncio.run(worker.run_job({"turn_id": "t-11", "kind": "engine_install", "engines": []}))
    assert calls == ["install"]
