#!/usr/bin/env python3
"""Worker: the remote machine client of Agent Orchestrator.

You start it on the computer that is supposed to host the "agents". The worker connects to
the orchestrator over WebSocket itself (no ports need to be opened on that machine),
authenticates with a client secret and waits for jobs — agent turns and
predefined script commands. Each turn runs locally: it starts `claude`/`codex` (or the demo
engine) inside an isolated git worktree and streams back the same normalized events the
server shows in the UI; a script job runs one shell command and sends its output back.

    ./run-worker.sh --url http://192.168.0.10:8080 --id <id> --secret <secret>

Requirements: Python 3.11+, `pip install websockets`, and the CLI of the engine you want to use.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import platform
import shutil
import signal
import socket
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

try:
    import websockets
except ImportError:  # pragma: no cover
    print("'websockets' is missing. Install it: pip install websockets", file=sys.stderr)
    raise SystemExit(2) from None

WORKER_VERSION = "1.7"   # 1.7 engine_install jobs behind --allow-install; 1.6 session id sent at once

INSTALL_TEXT_CAP = 20_000
INSTALL_VERIFY_TIMEOUT = 20.0

# A single stream-json line (a big tool result, a base64 image, a long reasoning
# item) can be many megabytes; `readline()` stops at asyncio's stream limit and
# raises "Separator is found, but chunk is longer than limit". The engine streams
# are therefore read in chunks (`app.lines.iter_lines`) — no limit anywhere.

# The engine adapters are shared with the server — the same code, the same parsers.
BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.engines.base import ParserState, TurnRequest  # noqa: E402
from app.engines.codex import RolloutTail, tail_rollout_reasoning  # noqa: E402
from app.engines.registry import discover, get_engine  # noqa: E402
from app.lines import iter_lines  # noqa: E402


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
async def drain_readers(readers) -> None:
    """Wait for reader tasks we cancelled ourselves.

    Awaiting a cancelled future raises `CancelledError` — a `BaseException` — so the
    old `contextlib.suppress(Exception)` never caught it and a timed-out job left
    the handler as if the job itself had been cancelled. When *we* are the ones
    being cancelled, the exception must travel further.
    """
    with contextlib.suppress(Exception):
        readers.cancel()
    try:
        await readers
    except asyncio.CancelledError:
        me = asyncio.current_task()
        if me is not None and me.cancelling():
            raise
    except Exception:      # noqa: BLE001
        pass


def log(message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


class PathMapper:
    """Maps server paths onto local paths (`--path-map /srv/repo=/home/you/repo`)."""

    def __init__(self, pairs: list[str]) -> None:
        self.pairs: list[tuple[str, str]] = []
        for pair in pairs:
            if "=" not in pair:
                log(f"! skipping --path-map without '=': {pair}")
                continue
            src, dst = pair.split("=", 1)
            self.pairs.append((src.rstrip("/"), dst.rstrip("/")))
        self.pairs.sort(key=lambda p: len(p[0]), reverse=True)   # the longest prefix wins

    def map(self, path: str) -> str:
        if not path:
            return path
        normalized = path.rstrip("/")
        for src, dst in self.pairs:
            if normalized == src or normalized.startswith(src + "/"):
                return dst + normalized[len(src):]
        return path


async def engine_capabilities() -> list[dict]:
    statuses = await discover()
    return [{"name": e.name, "label": e.label, "installed": bool(e.installed),
             "version": getattr(e, "version", "") or ""} for e in statuses]


def write_bridge_config(bridge: dict) -> Path:
    """MCP configuration for the CLI started ON THIS machine (bridge -> server)."""
    target = Path(tempfile.gettempdir()) / f"orch-mcp-{bridge['turn_id'][:8]}.json"
    config = {
        "mcpServers": {
            "orchestrator": {
                "command": sys.executable,
                "args": [bridge["script"]],
                "env": {
                    "ORCH_BASE_URL": bridge["base_url"],
                    "ORCH_TOKEN": bridge.get("token", ""),
                    "ORCH_TURN_ID": bridge["turn_id"],
                    "ORCH_APPROVAL_TIMEOUT": str(bridge.get("timeout_s", 600)),
                },
            },
        },
    }
    target.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return target


async def git(*args: str, cwd: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "git", *args, cwd=cwd, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT)
    out, _ = await proc.communicate()
    return proc.returncode or 0, out.decode("utf-8", "replace")


async def is_git_repo(path: str) -> bool:
    if not path or not Path(path).is_dir():
        return False
    if shutil.which("git") is None:
        return False
    code, _ = await git("rev-parse", "--is-inside-work-tree", cwd=path)
    return code == 0


async def prepare_workspace(payload: dict, mapper: PathMapper, keep: bool) -> tuple[str, str]:
    """Returns (working directory, worktree directory). Creates the worktree locally."""
    project_root = mapper.map(payload.get("project_root") or "")
    cwd = mapper.map(payload.get("cwd") or "") or project_root or os.getcwd()
    if not (payload.get("isolate") and await is_git_repo(project_root or cwd)):
        return cwd, ""
    root = project_root or cwd
    target = Path(tempfile.gettempdir()) / "orch-worktrees" / f"turn-{payload['turn_id'][:8]}"
    if target.exists():
        await git("worktree", "remove", "--force", str(target), cwd=root)
    target.parent.mkdir(parents=True, exist_ok=True)
    code, out = await git("worktree", "add", "--detach", str(target), "HEAD", cwd=root)
    if code != 0:
        log(f"! could not create the worktree ({out.strip()[:200]}) — working in {cwd}")
        return cwd, ""
    return str(target), str(target)


async def diff_of(worktree: str) -> tuple[str, str]:
    """(stat, patch) — exactly like the server does for local turns."""
    if not worktree:
        return "", ""
    _, stat = await git("status", "--short", cwd=worktree)
    _, unstaged = await git("diff", cwd=worktree)
    _, staged = await git("diff", "--cached", cwd=worktree)
    return stat.strip(), (staged + unstaged)[:400_000]


# --------------------------------------------------------------------------- #
#  Running a single job
# --------------------------------------------------------------------------- #
class Worker:
    def __init__(self, ws, args) -> None:
        self.ws = ws
        self.args = args
        self.mapper = PathMapper(args.path_map)
        self.cancelled: set[str] = set()
        self._procs: dict[str, asyncio.subprocess.Process] = {}   # turn_id -> CLI process
        self.allow_install = bool(getattr(args, "allow_install", False))   # old args ⇒ off
        self._outbox: asyncio.Queue = asyncio.Queue()
        self.name = args.name or socket.gethostname()

    async def cancel(self, turn_id: str) -> None:
        """Stop a job that is running right now.

        Setting a flag is not enough: the flag was only read *after* the CLI had
        exited, so a `cancel` from the server (or a shutdown of the orchestrator)
        changed nothing on this machine — the agent kept working, its result went
        nowhere and the server had already closed the turn.
        """
        self.cancelled.add(turn_id)
        proc = self._procs.get(turn_id)
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGINT)
        await asyncio.sleep(2)
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)

    async def send(self, kind: str, payload: dict) -> None:
        await self._outbox.put({"type": kind, "payload": payload})

    async def flusher(self) -> None:
        """Batches events — fewer WS frames, the same smoothness in the UI.

        ONLY `event` messages are batched. Anything else (`result`, `pong`,
        `heartbeat`) is sent as-is, even in the middle of a batch: a `result`
        that fell into the batching branch would be re-emitted as an empty
        event frame and the turn would hang on the server until timeout.
        """
        while True:
            message = await self._outbox.get()
            if message["type"] != "event":
                await self.ws.send(json.dumps(message))
                continue
            events = message["payload"]["events"]
            turn_id = message["payload"]["turn_id"]
            deadline = time.monotonic() + 0.08
            flushed = False
            while len(events) < 50 and time.monotonic() < deadline:
                try:
                    nxt = self._outbox.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if nxt["type"] == "event" and nxt["payload"]["turn_id"] == turn_id:
                    events.extend(nxt["payload"]["events"])
                    continue
                await self.ws.send(json.dumps(message))   # flush this batch first
                flushed = True
                if nxt["type"] != "event":
                    await self.ws.send(json.dumps(nxt))   # result/pong — pass it through
                    break
                message, events = nxt, (nxt["payload"].get("events") or [])
                flushed = False        # the new batch still has to be sent
            if not flushed:
                await self.ws.send(json.dumps({"type": "event",
                                               "payload": {"turn_id": turn_id, "events": events}}))

    async def run_script_job(self, payload: dict) -> None:
        """A predefined command from the flow library — a plain shell command.

        No engine, no parser, no worktree: the command runs in the mapped working
        directory and the output comes back as the `result` of the job.
        """
        turn_id = payload["turn_id"]
        started = time.monotonic()
        command = (payload.get("command") or "").strip()
        timeout = float(payload.get("timeout_s") or 900)
        result = {"turn_id": turn_id, "kind": "script", "runner_name": self.name,
                  "status": "failed", "exit_code": None, "error": "", "text": "",
                  "duration_s": 0.0}
        try:
            cwd = self.mapper.map(payload.get("cwd") or "")
            if not Path(cwd).is_dir():
                # The path map may not cover the worktree — fall back to the
                # project root, then to whatever directory the worker lives in.
                alternative = self.mapper.map(payload.get("project_root") or "")
                cwd = alternative if Path(alternative).is_dir() else os.getcwd()
            if not command:
                result["error"] = "empty command"
            elif turn_id in self.cancelled:
                result["status"], result["error"] = "cancelled", "cancelled by the user"
            else:
                log(f"command {turn_id[:8]}: {command[:80]}")
                proc = await asyncio.create_subprocess_shell(
                    command, cwd=cwd, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT, start_new_session=True)
                self._procs[turn_id] = proc     # so `cancel` can find it
                try:
                    out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGTERM)
                    await asyncio.sleep(1)
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    result["status"] = "timeout"
                    result["error"] = f"timeout exceeded ({int(timeout)} s)"
                else:
                    text = (out or b"").decode("utf-8", "replace")[-20000:]
                    exit_code = proc.returncode
                    ok = (exit_code or 0) == 0
                    result.update({
                        "status": "succeeded" if ok else "failed",
                        "exit_code": exit_code, "text": text,
                        "error": "" if ok else f"exit code {exit_code}",
                    })
        except asyncio.CancelledError:
            proc = self._procs.get(turn_id)
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            raise
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            self._procs.pop(turn_id, None)
            result["duration_s"] = round(time.monotonic() - started, 2)
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.send("result", result)

    # ------------------------------------------------------------------ #
    #  engine_install — installing a CLI on this machine with `nash`
    # ------------------------------------------------------------------ #
    def _install_result(self, turn_id: str) -> dict:
        return {"turn_id": turn_id, "kind": "engine_install", "runner_name": self.name,
                "status": "failed", "exit_code": None, "error": "", "text": "",
                "duration_s": 0.0, "engines_out": []}

    def _install_summary(self, result: dict, engines_out: list[dict], text_parts: list[str],
                         started: float) -> None:
        """Rolls the per-engine entries into the envelope (status, exit_code, text, duration)."""
        bad = [e for e in engines_out if e["error"]]
        if engines_out:
            result["status"] = ("succeeded" if not bad
                                else "failed" if len(bad) == len(engines_out) else "partial")
        result["engines_out"] = engines_out
        result["exit_code"] = 0 if result["status"] == "succeeded" else next(
            (e["exit_code"] for e in bad if e["exit_code"] is not None), 1)
        result["text"] = "".join(text_parts)[-INSTALL_TEXT_CAP:]
        result["duration_s"] = round(time.monotonic() - started, 2)

    async def _install_progress(self, turn_id: str, engine: str, phase: str, message: str) -> None:
        event = {"kind": "engine_install_progress", "engine": engine, "phase": phase,
                 "message": message, "at": datetime.now(UTC).isoformat()}
        with contextlib.suppress(Exception):
            await self.send("event", {"turn_id": turn_id, "events": [event]})

    async def _install_one(self, turn_id: str, spec: dict, entry: dict,
                           text_parts: list[str], deadline: float) -> None:
        """One engine: check → `nash install` → verify. Sequential, never parallel.

        `entry` is the pre-built result row for this engine (already in
        `engines_out` of the caller) — it is filled in place, never re-created
        or appended (one row per engine, in request order).
        """
        name = str(spec.get("name") or "")
        package = str(spec.get("package") or "")
        version_requested = str(spec.get("version") or "")
        manager = str(spec.get("manager") or "")
        verify = [str(a) for a in (spec.get("verify") or [])]
        entry.update({"name": name, "package": package,
                      "version_requested": version_requested})

        await self._install_progress(turn_id, name, "checking", f"checking whether {name} is installed")
        path = shutil.which(name) if name else None
        if path:
            _, version = await self._install_verify(path, verify)
            entry.update({"skipped": "already installed", "version_installed": version,
                          "exit_code": 0})
            await self._install_progress(
                turn_id, name, "done",
                f"{name} is already installed" + (f" ({version})" if version else ""))
            return
        if manager != "nash":
            entry["error"] = "unsupported install manager"
            await self._install_progress(turn_id, name, "error", "unsupported install manager")
            return

        spec_arg = f"{package}@{version_requested}" if (package and version_requested) else package
        command = f"nash install {spec_arg}"
        await self._install_progress(turn_id, name, "installing", command)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        proc = await asyncio.create_subprocess_shell(
            command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True)
        self._procs[turn_id] = proc     # so `cancel` kills the current install
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(), timeout=remaining)
        except TimeoutError:
            self._kill_group(proc)
            raise
        finally:
            if self._procs.get(turn_id) is proc:
                self._procs.pop(turn_id, None)
        text = (raw or b"").decode("utf-8", "replace")
        entry["exit_code"] = proc.returncode
        entry["output_tail"] = text[-INSTALL_TEXT_CAP:]
        text_parts.append(f"\n=== {name}: {command} ===\n{text}")
        if turn_id in self.cancelled:
            entry["error"] = "cancelled by the user"
            await self._install_progress(turn_id, name, "error", "cancelled by the user")
            return
        if proc.returncode != 0:
            entry["error"] = f"exit code {proc.returncode}"
            await self._install_progress(turn_id, name, "error",
                                          f"{name}: install failed (exit code {proc.returncode})")
            return

        await self._install_progress(turn_id, name, "verifying",
                                     " ".join(verify) or "verifying installation")
        installed_path = shutil.which(name)
        _, version = await self._install_verify(installed_path, verify) if installed_path else ("", "")
        entry["version_installed"] = version
        # A binary outside this worker's (frozen) PATH reports "" — not a failure;
        # the install's exit code decides.
        await self._install_progress(
            turn_id, name, "done",
            f"{name} installed" + (f" ({version})" if version else ""))

    async def _install_verify(self, path: str | None, argv: list[str]) -> tuple[int, str]:
        """Re-probe after install: (exit code, version line). Never raises."""
        if not argv:
            return 0, ""
        program = path if Path(argv[0]).is_absolute() or "/" in argv[0] else (
            shutil.which(argv[0]) or argv[0])
        try:
            proc = await asyncio.create_subprocess_exec(
                program, *argv[1:], stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT)
        except (OSError, ValueError) as exc:
            return 127, f"{type(exc).__name__}: {exc}"
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(), timeout=INSTALL_VERIFY_TIMEOUT)
        except TimeoutError:
            self._kill_group(proc)
            return 124, ""
        lines = [ln for ln in (raw or b"").decode("utf-8", "replace").strip().splitlines() if ln.strip()]
        return (proc.returncode or 0), (lines[0][:120] if lines else "")

    @staticmethod
    def _kill_group(proc: asyncio.subprocess.Process) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)

    async def run_install_job(self, payload: dict) -> None:
        """Install engine CLIs on this machine — `nash install <package>[@version]` per engine.

        The server resolves the recipe allowlist (INSTALL_RECIPES) and sends the
        resolved `engines` list; this side only executes what it is given. Gated
        by the `--allow-install` CLI flag: without it the job is refused loudly.
        """
        turn_id = payload["turn_id"]
        started = time.monotonic()
        timeout = float(payload.get("timeout_s") or 900)
        engines_out: list[dict] = []
        text_parts: list[str] = []
        result = self._install_result(turn_id)
        timed_out = False
        try:
            if not self.allow_install:
                result.update({"status": "refused",
                               "error": "install is disabled on this worker — restart it with --allow-install"})
            elif turn_id in self.cancelled:
                result["status"], result["error"] = "cancelled", "cancelled by the user"
            elif not (payload.get("engines") or []):
                result["error"] = "no engines to install"
            else:
                deadline = started + timeout
                for spec in payload["engines"]:
                    spec = spec or {}
                    if turn_id in self.cancelled or time.monotonic() >= deadline:
                        break
                    entry = {"name": str(spec.get("name") or ""), "package": str(spec.get("package") or ""),
                             "version_requested": str(spec.get("version") or ""), "version_installed": "",
                             "exit_code": None, "skipped": "", "output_tail": "", "error": ""}
                    engines_out.append(entry)
                    try:
                        await self._install_one(turn_id, spec, entry, text_parts, deadline)
                    except TimeoutError:
                        timed_out = True
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 — one bad engine must not kill the rest
                        entry["error"] = f"{type(exc).__name__}: {exc}"
                        text_parts.append(f"\n=== {entry['name']}: {entry['error']} ===\n")
                self._install_summary(result, engines_out, text_parts, started)
                if timed_out:
                    result["status"] = "timeout"
                    result["error"] = f"timeout exceeded ({int(timeout)} s)"
                elif turn_id in self.cancelled:
                    result["status"] = "cancelled"
                if result["status"] in ("partial", "failed"):
                    result["error"] = next((f"{e['name']}: {e['error']}" for e in engines_out
                                            if e["error"]), "install failed")
        except asyncio.CancelledError:
            proc = self._procs.get(turn_id)
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            result.update({"status": "cancelled", "error": "cancelled (connection lost)"})
            self._install_summary(result, engines_out, text_parts, started)
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.send("result", result)
            raise
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"{type(exc).__name__}: {exc}"
            result["status"] = "failed" if engines_out else result["status"]
        finally:
            self._procs.pop(turn_id, None)
            if result["status"] not in ("refused", "cancelled", "timeout"):
                self._install_summary(result, engines_out, text_parts, started)
            else:
                result["engines_out"] = engines_out
                result["text"] = "".join(text_parts)[-INSTALL_TEXT_CAP:]
                result["duration_s"] = round(time.monotonic() - started, 2)
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.send("result", result)

    async def run_job(self, payload: dict) -> None:
        if payload.get("kind") == "script":
            return await self.run_script_job(payload)
        if payload.get("kind") == "engine_install":
            return await self.run_install_job(payload)
        turn_id = payload["turn_id"]
        started = time.monotonic()
        result = {
            "turn_id": turn_id, "runner_name": self.name, "status": "failed",
            "exit_code": None, "error": "", "text": "", "structured": None,
            "cost_usd": 0.0, "tokens_in": 0, "tokens_out": 0,
            "engine_session_id": None, "worktree": "", "diff_stat": "", "diff_patch": "",
            "warnings": [], "stderr_tail": [], "duration_s": 0.0, "log": "",
        }
        log_path = Path(tempfile.gettempdir()) / f"orch-{turn_id[:8]}.log"
        worktree = ""
        try:
            engine = get_engine(payload["engine"])
            cwd, worktree = await prepare_workspace(payload, self.mapper, self.args.keep_worktrees)
            result["worktree"] = worktree or cwd

            opts = dict(payload.get("engine_opts") or {})
            bridge = payload.get("approval_bridge")
            if bridge:
                config = write_bridge_config(bridge)
                opts["approval_tool"] = "mcp__orchestrator__request_approval"
                opts["mcp_config"] = str(config)
            schema = payload.get("output_schema")
            last_message = None
            if isinstance(schema, dict):
                if engine.name == "codex":
                    schema_file = Path(tempfile.mkdtemp(prefix="orch-schema-")) / "schema.json"
                    schema_file.write_text(json.dumps(schema), encoding="utf-8")
                    opts["schema_path"] = str(schema_file)
                last_message = str(Path(tempfile.mkdtemp(prefix="orch-last-")) / "last.json")
                opts["last_message_path"] = last_message

            request = TurnRequest(
                turn_id=turn_id,
                prompt=payload["prompt"],
                user_prompt=payload.get("user_prompt") or payload["prompt"],
                cwd=cwd,
                model=payload.get("model") or None,
                permission_preset=payload.get("permission_preset") or "safe-edit",
                session_ref=payload.get("session_ref"),
                new_session_id=None,
                max_turns=40 if payload.get("max_turns") is None else payload["max_turns"],
                max_budget_usd=payload.get("max_budget_usd"),
                effort=payload.get("effort") or "",
                output_schema=schema if isinstance(schema, dict) else None,
                engine_opts=opts,
                allow_dangerous=os.environ.get("ALLOW_YOLO") == "1",
                extra_env={str(k): str(v) for k, v in (payload.get("env") or {}).items()},
            )
            argv = engine.build_command(request)
            # The engine's own environment (effort level, non-interactive switches,
            # the custom engine's ORCH_* variables) — the same as a local turn gets.
            env = engine.build_env(request)

            state = ParserState()
            batch: list[dict] = []
            rollout_task: asyncio.Task | None = None
            rollout_stop = asyncio.Event()

            async def emit(event) -> None:
                batch.append({"type": event.type, "payload": event.payload,
                              "raw_type": event.raw_type})
                # The session id goes at once: the server keeps it to continue the
                # conversation, even if the link drops before the next full batch.
                if len(batch) >= 20 or event.type == "session.init":
                    chunk = batch[:]
                    batch.clear()
                    await self.send("event", {"turn_id": turn_id, "events": chunk})

            log_lines = [json.dumps({"cmd": argv})]
            stderr_tail: list[str] = []
            timeout = float(payload.get("timeout_s") or 1800)
            exit_code = None
            timed_out = False
            # Before the spawn: what a resumed thread's rollout holds now is history.
            tail = RolloutTail(request.session_ref, new_thread=not request.session_ref,
                               home=env.get("CODEX_HOME")) if engine.name == "codex" else None

            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=cwd, env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True)
            self._procs[turn_id] = proc
            if turn_id in self.cancelled:      # cancel arrived before the process existed
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGINT)

            async def read_stdout() -> None:
                nonlocal rollout_task
                assert proc.stdout is not None
                async for line in iter_lines(proc.stdout):
                    text = line.decode("utf-8", "replace")
                    if not text.strip():
                        continue
                    log_lines.append(text[:20000])
                    events = engine.parse_line(text, state)
                    if tail is None:
                        for event in events:
                            await emit(event)
                        continue
                    tail.attach(state.session_id)
                    await tail.forward(events, emit)
                    if state.session_id and rollout_task is None:
                        rollout_task = asyncio.create_task(tail_rollout_reasoning(
                            state.session_id, emit, rollout_stop, state.warnings, tail))

            async def read_stderr() -> None:
                assert proc.stderr is not None
                async for line in iter_lines(proc.stderr):
                    text = line.decode("utf-8", "replace")
                    if text.strip():
                        stderr_tail.append(text[:500])
                        del stderr_tail[:-40]
                        log_lines.append(json.dumps({"stderr": text[:2000]}))

            readers = asyncio.gather(read_stdout(), read_stderr())
            try:
                await asyncio.wait_for(readers, timeout=timeout)
                exit_code = await proc.wait()
            except TimeoutError:
                timed_out = True
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                await asyncio.sleep(2)
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await drain_readers(readers)
            finally:
                rollout_stop.set()
                if rollout_task is not None:
                    with contextlib.suppress(Exception):
                        await rollout_task
                if batch:
                    await self.send("event", {"turn_id": turn_id, "events": batch[:]})
                    batch.clear()

            if last_message and Path(last_message).exists():
                with contextlib.suppress(Exception):
                    state.structured_output = json.loads(
                        Path(last_message).read_text(encoding="utf-8").strip())

            status = "succeeded"
            error = ""
            if turn_id in self.cancelled:
                status, error = "cancelled", "cancelled by the user"
            elif timed_out:
                status, error = "timeout", f"timeout exceeded ({int(timeout)} s)"
            elif exit_code not in (0, None):
                status = "failed"
                error = state.error or (stderr_tail[-1] if stderr_tail else f"exit code {exit_code}")

            stat, patch = await diff_of(worktree)
            result.update({
                "status": status, "error": error, "exit_code": exit_code,
                "text": state.text, "structured": state.structured_output,
                "cost_usd": state.cost_usd, "tokens_in": state.tokens_in,
                "tokens_out": state.tokens_out,
                "engine_session_id": state.session_id,
                "diff_stat": stat, "diff_patch": patch,
                "warnings": state.warnings, "stderr_tail": stderr_tail,
            })
            log_path.write_text("\n".join(log_lines)[-500_000:], encoding="utf-8")
            result["log"] = log_path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            result["error"] = (f"Executable not found ({exc}). "
                               f"Install the CLI on this machine or provide the full path.")
        except asyncio.CancelledError:
            # The connection to the orchestrator is gone (or the worker is stopping).
            # Without this the CLI kept running in its own session: the agent worked,
            # nobody could see it, and its work landed on disk unexpectedly.
            proc = self._procs.get(turn_id)
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(asyncio.CancelledError, Exception):
                result["status"], result["error"] = "cancelled", "cancelled (connection lost)"
                await self.send("result", result)
            raise
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            result["duration_s"] = round(time.monotonic() - started, 2)
            result.setdefault("runner_name", self.name)
            if worktree and not self.args.keep_worktrees:
                with contextlib.suppress(Exception):
                    await git("worktree", "remove", "--force", worktree,
                              cwd=str(Path(worktree).parent))
            await self.send("result", result)


# --------------------------------------------------------------------------- #
#  Connection loop
# --------------------------------------------------------------------------- #
async def heartbeat(worker: Worker) -> None:
    while True:
        await asyncio.sleep(15)
        with contextlib.suppress(Exception):
            await worker.send("heartbeat", {"ts": datetime.now(UTC).isoformat()})


async def session(args) -> None:
    url = args.url.rstrip("/")
    scheme = "wss" if url.startswith("https") else "ws"
    host = url.split("://", 1)[-1]
    endpoint = f"{scheme}://{host}/ws/runner?id={args.id}&secret={args.secret}"

    log(f"connecting to {host} …")
    async with websockets.connect(endpoint, ping_interval=20, ping_timeout=20,
                                  max_size=32 * 1024 * 1024,
                                  ssl=None if not args.insecure else False) as ws:
        worker = Worker(ws, args)
        semaphore = asyncio.Semaphore(max(1, args.max_concurrency))
        tasks: set[asyncio.Task] = set()
        flusher = asyncio.create_task(worker.flusher())
        pinger = asyncio.create_task(heartbeat(worker))

        await worker.send("hello", {
            "name": worker.name,
            "host": socket.gethostname(),
            "platform": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(),
            "version": WORKER_VERSION,
            "max_concurrency": args.max_concurrency,
            "allow_install": worker.allow_install,
            "engines": await engine_capabilities(),
            "scope": [str(Path(p).expanduser()) for p in (args.scope or [os.getcwd()])],
        })
        engines = await engine_capabilities()
        log(f"connected. Engines: "
            f"{', '.join(e['name'] + ('' if e['installed'] else ' (missing)') for e in engines)}")

        async def handle(payload: dict) -> None:
            async with semaphore:
                await worker.run_job(payload)

        try:
            async for raw in ws:
                message = json.loads(raw)
                kind = message.get("type")
                if kind == "job":
                    payload = message.get("payload") or {}
                    # A new job under an old id is a retry: the "cancel" of the
                    # previous attempt does not apply. (Not in `run_job`: a cancel
                    # may arrive while this job still waits for a free slot.)
                    worker.cancelled.discard(payload.get("turn_id", ""))
                    if payload.get("kind") == "script":
                        log(f"command {payload.get('turn_id', '')[:8]}")
                    elif payload.get("kind") == "engine_install":
                        names = ", ".join(str(e.get("name")) for e in (payload.get("engines") or [])
                                          if isinstance(e, dict))
                        log(f"install {payload.get('turn_id', '')[:8]}: {names}")
                    else:
                        log(f"job {payload.get('turn_id', '')[:8]} "
                            f"(engine {payload.get('engine')})")
                    task = asyncio.create_task(handle(payload))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
                elif kind == "cancel":
                    turn_id = (message.get("payload") or {}).get("turn_id", "")
                    task = asyncio.create_task(worker.cancel(turn_id))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
                elif kind == "ping":
                    await worker.send("pong", {})
        finally:
            for task in tasks:
                task.cancel()
            flusher.cancel()
            pinger.cancel()
            await asyncio.gather(flusher, pinger, *tasks, return_exceptions=True)


async def main_async(args) -> int:
    delay = 2
    while True:
        try:
            await session(args)
            delay = 2
        except (OSError, websockets.exceptions.WebSocketException) as exc:
            log(f"disconnected: {type(exc).__name__}: {exc}")
        except asyncio.CancelledError:
            return 0
        if args.once:
            return 0
        log(f"retrying in {delay} s (Ctrl+C stops)")
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Remote machine worker for Agent Orchestrator")
    parser.add_argument("--url", required=True, help="orchestrator address, e.g. http://192.168.0.10:8080")
    parser.add_argument("--id", required=True, help="machine id from the UI (Machines tab)")
    parser.add_argument("--secret", required=True, help="client secret from the UI (shown once)")
    parser.add_argument("--name", default="", help="name shown in the UI (hostname by default)")
    parser.add_argument("--path-map", action="append", default=[], metavar="SERVER=LOCAL",
                        help="path mapping; may be given several times")
    parser.add_argument("--scope", action="append", default=[],
                        help="directories the worker may work in (a safety control)")
    parser.add_argument("--max-concurrency", type=int, default=1,
                        help="how many turns run in parallel on this machine")
    parser.add_argument("--allow-install", action="store_true",
                        help="let this machine run engine_install jobs (`nash install …`); off by default")
    parser.add_argument("--keep-worktrees", action="store_true",
                        help="keep the worktree after a turn (for debugging)")
    parser.add_argument("--insecure", action="store_true", help="do not verify the TLS certificate")
    parser.add_argument("--once", action="store_true", help="exit after the first disconnect")
    args = parser.parse_args()

    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        log("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
