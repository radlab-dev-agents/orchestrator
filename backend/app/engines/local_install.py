"""Local engine installation — running the vendor installer on the backend host.

A port of the worker's install executor (`worker/worker.py` `_install_one`,
`_install_locate`, `_install_verify`, `_install_stream`), adapted to the
backend: progress goes to the shared `install_jobs` store under the sentinel
`runner_id == "local"` and to the global bus as `local.engine_install`, and a
binary that lands outside `PATH` is added to `os.environ["PATH"]` in this
process so the CLI is usable without a restart.

Safety: the only shell lines ever executed are `resolve_install_spec()`
outputs for allowlisted engine names, with the version substituted only
through the recipe's own `command_version` template. Nothing here builds a
command from a client-supplied string.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import signal
import time
from pathlib import Path

from ..realtime import bus
from ..runners.installs import install_jobs, iso_now, trim_result

log = logging.getLogger("syqenza.local_install")

LOCAL_RUNNER_ID = "local"

INSTALL_TEXT_CAP = 20_000
INSTALL_VERIFY_TIMEOUT = 20.0
INSTALL_OUTPUT_TAIL_LINES = 400
INSTALL_OUTPUT_EVENT_CAP = 300

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b.")

# Subprocess spawn indirection — thin wrappers over asyncio so tests can mock
# the process layer without a real `curl | bash`.
async def _spawn_shell(command: str, *, env: dict | None = None):
    return await asyncio.create_subprocess_shell(
        command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        start_new_session=True, env=env)


async def _spawn_exec(program: str, *args: str):
    return await asyncio.create_subprocess_exec(
        program, *args, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT)


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _kill_group(proc) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)


def _install_locate(name: str, dirs: list[str]) -> tuple[str, str]:
    """(path, directory added to PATH) — a freshly installed CLI usually lands
    outside this process's PATH (`~/.local/bin`, `~/.opencode/bin`), and
    without this the install "succeeds" while the CLI stays unusable. Adding
    the directory to `os.environ["PATH"]` makes it usable immediately."""
    if not name:
        return "", ""
    found = shutil.which(name)
    if found:
        return found, ""
    for raw in dirs or []:
        directory = os.path.expanduser(os.path.expandvars(str(raw or "")))
        if not directory:
            continue
        candidate = Path(directory) / name
        if not (candidate.is_file() and os.access(candidate, os.X_OK)):
            continue
        current = os.environ.get("PATH", "")
        if directory not in current.split(os.pathsep):
            os.environ["PATH"] = directory + os.pathsep + current
            return str(candidate), directory
        return str(candidate), ""
    return "", ""


async def _install_verify(path: str | None, argv: list[str]) -> tuple[int, str]:
    """Re-probe after install: (exit code, version line). Never raises."""
    if not argv:
        return 0, ""
    program = path if path and (Path(argv[0]).is_absolute() or "/" in argv[0]) else (
        shutil.which(argv[0]) or argv[0])
    try:
        proc = await _spawn_exec(program, *argv[1:])
    except (OSError, ValueError) as exc:
        return 127, f"{type(exc).__name__}: {exc}"
    try:
        raw, _ = await asyncio.wait_for(proc.communicate(), timeout=INSTALL_VERIFY_TIMEOUT)
    except TimeoutError:
        _kill_group(proc)
        return 124, ""
    lines = [ln for ln in (raw or b"").decode("utf-8", "replace").strip().splitlines()
             if ln.strip()]
    return (proc.returncode or 0), (lines[0][:120] if lines else "")


async def _install_stream(name: str, proc, tail: list[str], emit) -> None:
    """The installer's output, line by line: into the bounded tail and — up to
    a cap — as `output` progress events, so the panel shows the install while
    it happens instead of after it."""
    sent = 0
    async for raw in proc.stdout:
        line = _strip_ansi(raw.decode("utf-8", "replace")).strip()
        if not line:
            continue
        tail.append(line)
        if len(tail) > INSTALL_OUTPUT_TAIL_LINES:
            del tail[0]
        sent += 1
        if sent <= INSTALL_OUTPUT_EVENT_CAP:
            await emit(name, "output", line[:1000])


def _install_entry(spec: dict) -> dict:
    """The per-engine result slot — every key present from the start."""
    def text(key: str) -> str:
        return str(spec.get(key) or "")

    return {"name": text("name"), "method": text("method"), "command": text("command"),
            "source": text("source"), "version_requested": text("version"),
            "version_installed": "", "path": "", "path_added": "",
            "exit_code": None, "skipped": "", "output_tail": "", "error": "",
            "status": "failed"}


async def _install_one(spec: dict, out: dict, text_parts: list[str],
                       deadline: float, emit) -> None:
    """One engine (into its `out` entry): check → run the installer → verify.
    Sequential. The command is already resolved by the registry allowlist."""
    name = str(spec.get("name") or "")
    command = str(spec.get("command") or "")
    method = str(spec.get("method") or "")
    verify = [str(a) for a in (spec.get("verify") or [])]
    dirs = [str(d) for d in (spec.get("dirs") or [])]
    extra_env = {str(k): str(v) for k, v in (spec.get("env") or {}).items() if str(k)}
    out.update({"name": name, "method": method, "command": command,
                "source": str(spec.get("source") or ""),
                "version_requested": str(spec.get("version") or "")})

    await emit(name, "checking", f"checking whether {name} is installed")
    path = shutil.which(name) if name else None
    if path:
        exit_code, version = await _install_verify(path, verify)
        if exit_code == 0:
            out.update({"skipped": "already installed", "version_installed": version,
                        "path": path, "exit_code": 0, "status": "succeeded"})
            await emit(name, "done",
                       f"{name} is already installed" + (f" ({version})" if version else ""))
        else:
            out["error"] = f"already-installed {name} failed verification (exit code {exit_code})"
            await emit(name, "error", out["error"])
        return
    if method not in ("script", "package") or not command:
        out["error"] = "unsupported install method"
        await emit(name, "error", "unsupported install method")
        return

    await emit(name, "installing", command)
    log.info("local install (%s): %s", name, command[:160])
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    env = dict(os.environ)
    env.update(extra_env)
    proc = await _spawn_shell(command, env=env)
    tail: list[str] = []
    try:
        await asyncio.wait_for(_install_stream(name, proc, tail, emit),
                               timeout=remaining)
        left = deadline - time.monotonic()
        await asyncio.wait_for(proc.wait(), timeout=max(1.0, left))
    except TimeoutError:
        _kill_group(proc)
        raise
    text = "\n".join(tail)
    out["exit_code"] = proc.returncode
    out["output_tail"] = text[-INSTALL_TEXT_CAP:]
    text_parts.append(f"\n=== {name}: {command} ===\n{text}\n")
    if proc.returncode != 0:
        reason = tail[-1][:300] if tail else ""
        out["error"] = f"exit code {proc.returncode}" + (f": {reason}" if reason else "")
        await emit(name, "error", out["error"])
        return

    await emit(name, "verifying", " ".join(verify) or "verifying installation")
    # Locate (and add to this process's PATH if needed), then re-probe.
    installed_path, added = _install_locate(name, dirs)
    if installed_path:
        exit_code, version = await _install_verify(installed_path, verify)
    else:
        exit_code, version = 127, ""
    out.update({"path": installed_path, "path_added": added, "version_installed": version})
    if exit_code != 0 or not installed_path:
        out["error"] = (f"verification failed for {name} (exit code {exit_code})"
                        if installed_path else
                        f"{name} was not found after install — add its directory to PATH")
        await emit(name, "error", out["error"])
        return
    out["status"] = "succeeded"
    message = f"{name} installed" + (f" ({version})" if version else "")
    if added:
        message += f" — {added} added to this process's PATH"
    elif not installed_path:
        message += " — the binary is not on this process's PATH"
    await emit(name, "done", message)


def _install_summary(result: dict, engines_out: list[dict], text_parts: list[str],
                     started: float) -> None:
    """Rolls the per-engine entries into the envelope (status, exit_code, text)."""
    bad = [e for e in engines_out if e["error"]]
    if engines_out:
        result["status"] = ("succeeded" if not bad
                            else "failed" if len(bad) == len(engines_out) else "partial")
    result["engines_out"] = engines_out
    result["exit_code"] = 0 if result["status"] == "succeeded" else next(
        (e["exit_code"] for e in bad if e["exit_code"] is not None), 1)
    result["text"] = "".join(text_parts)[-INSTALL_TEXT_CAP:]
    result["duration_s"] = round(time.monotonic() - started, 2)


async def run_local_install_job(job) -> None:
    """Execute a local install job: run each resolved spec on this machine,
    streaming progress to the store and the global bus, then close the job."""
    if job is None or job.done:
        return

    async def emit(engine: str, phase: str, message: str) -> None:
        event = {"engine": engine, "phase": phase, "message": message, "at": iso_now()}
        install_jobs.on_progress(job, event)
        with contextlib.suppress(Exception):       # a dead global socket is no error
            await bus.publish("global", {
                "kind": "local.engine_install", "job_id": job.job_id,
                "runner_id": LOCAL_RUNNER_ID, "engine": engine, "phase": phase,
                "message": message, "at": event["at"], "status": job.status})

    started = time.monotonic()
    timeout = float(job.timeout_s or 900.0)
    deadline = started + timeout
    engines_out: list[dict] = []
    text_parts: list[str] = []
    result = {"status": "failed", "exit_code": 1, "error": "", "text": "",
              "duration_s": 0.0, "engines_out": []}
    timed_out = False
    try:
        specs = job.specs or []
        for spec in specs:
            spec = spec or {}
            if time.monotonic() >= deadline:
                timed_out = True
                break
            entry = _install_entry(spec)
            engines_out.append(entry)
            try:
                await _install_one(spec, entry, text_parts, deadline, emit)
            except TimeoutError:
                timed_out = True
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — one bad engine must not kill the rest
                entry["error"] = f"{type(exc).__name__}: {exc}"
                text_parts.append(f"\n=== {entry['name']}: {entry['error']} ===\n")
        _install_summary(result, engines_out, text_parts, started)
        if timed_out:
            result["status"] = "timeout"
            result["error"] = f"timeout exceeded ({int(timeout)} s)"
        elif result["status"] in ("partial", "failed"):
            result["error"] = next((f"{e['name']}: {e['error']}" for e in engines_out
                                    if e["error"]), "install failed")
    except asyncio.CancelledError:
        result.update({"status": "failed", "error": "cancelled"})
        _install_summary(result, engines_out, text_parts, started)
        result["status"] = "failed"
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["status"] = "failed"
    status_out = result["status"] if result["status"] in (
        "succeeded", "partial", "failed", "timeout") else "failed"
    install_jobs.finish(job, result, status_out)
    log.info("local engine install %s -> %s%s", job.job_id, status_out,
             f" ({job.error()})" if job.error() else "")
    with contextlib.suppress(Exception):
        await bus.publish("global", {
            "kind": "local.engine_install", "job_id": job.job_id,
            "runner_id": LOCAL_RUNNER_ID, "status": status_out, "finished": True,
            "finished_at": job.finished_at, "error": job.error(),
            "result": trim_result(result)})
