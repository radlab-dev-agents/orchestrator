"""Dispatcher: durable job queue + engine process management.

Rules that apply here:
  1. Job state lives in the database, not in memory. A process restart loses no work:
     orphaned jobs go back to the queue and abandoned processes are killed.
  2. One session = at most one turn at a time. A CLI session cannot run twice
     concurrently, it would corrupt its own transcript.
  3. A global limit (semaphore) and a per-agent limit protect the machine from 20 agents
     started with a single click.
  4. Events are batched (dozens per write) but published to the UI immediately.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import socket
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from .config import settings
from .db import session_scope
from .engines.base import NormalizedEvent, ParserState, TurnRequest, compose_prompt, shell_preview
from .engines.codex import tail_rollout_reasoning
from .engines.registry import engine_version, get_engine
from .models import Agent, AuditLog, ChatSession, Job, NodeRun, Project, RunEvent, Turn, utcnow
from .realtime import bus
from .services import worktrees
from .services.approvals import TOOL_NAME as APPROVAL_TOOL
from .services.approvals import bridge_payload, write_mcp_config
from .services.envs import resolve_agent_env

log = logging.getLogger("orchestrator.runner")

TERMINAL = {"succeeded", "failed", "cancelled", "timeout"}


class EventSink:
    """Event buffer: batched INSERT + immediate push to WebSockets."""

    def __init__(self, turn_id: str) -> None:
        self.turn_id = turn_id
        self._buffer: list[dict[str, Any]] = []
        self.seq = 0
        self._last_flush = time.monotonic()
        self._lock = asyncio.Lock()

    async def add(self, event: NormalizedEvent) -> None:
        self.seq += 1
        row = {
            "turn_id": self.turn_id,
            "seq": self.seq,
            "ts": utcnow(),
            "type": event.type,
            "payload": event.payload,
            "raw_type": event.raw_type,
        }
        self._buffer.append(row)
        await bus.publish(f"turn:{self.turn_id}",
                          {"kind": "event", "turn_id": self.turn_id, "seq": self.seq,
                           "type": event.type, "payload": event.payload})
        if len(self._buffer) >= 40 or (
                time.monotonic() - self._last_flush > settings.event_flush_ms / 1000):
            await self.flush()

    async def flush(self) -> None:
        async with self._lock:
            if not self._buffer:
                return
            batch, self._buffer = self._buffer, []
            self._last_flush = time.monotonic()
            async with session_scope() as s:
                await s.execute(sa.insert(RunEvent), batch)


def _max_turns(value) -> int:
    """0 = no limit (the CLI then gets no --max-turns); None = the default value."""
    if value is None:
        return settings.max_turns_default
    return max(0, int(value))


class Runner:
    def __init__(self) -> None:
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"
        self._sem: asyncio.Semaphore | None = None
        self._active_sessions: dict[str, str] = {}       # session_id -> turn_id
        self._active_agents: dict[str, int] = defaultdict(int)
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        self._cancel: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._loops: list[asyncio.Task] = []
        self._stopping = False

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._sem = asyncio.Semaphore(max(1, settings.max_concurrent_turns))
        await self._recover()
        self._loops = [
            asyncio.create_task(self._dispatch_loop(), name="dispatch-loop"),
            asyncio.create_task(self._heartbeat_loop(), name="heartbeat-loop"),
        ]
        log.info("runner started (worker=%s, limit=%s)",
                 self.worker_id, settings.max_concurrent_turns)

    async def stop(self) -> None:
        self._stopping = True
        for task in self._loops:
            task.cancel()
        for proc in list(self._procs.values()):
            with contextlib.suppress(Exception):
                os.killpg(proc.pid, signal.SIGTERM)
        for task in list(self._tasks):
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.gather(*self._loops, *self._tasks, return_exceptions=True)

    # ------------------------------------------------------------------ API
    async def enqueue_turn(self, turn_id: str, priority: int = 100) -> str:
        async with session_scope() as s:
            job = Job(kind="turn", ref_id=turn_id, priority=priority, state="queued")
            s.add(job)
            await s.flush()
            job_id = job.id
        await bus.publish("global", {"kind": "job.queued", "turn_id": turn_id, "job_id": job_id})
        return job_id

    def _interrupt_process(self, proc: asyncio.subprocess.Process) -> None:
        """Ask a CLI to stop cleanly, then kill its process group if it ignores SIGINT."""
        if proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGINT)

        async def _hard_kill() -> None:
            await asyncio.sleep(8)
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)

        task = asyncio.create_task(_hard_kill())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def request_cancel(self, turn_id: str) -> bool:
        self._cancel.add(turn_id)
        proc = self._procs.get(turn_id)
        if proc and proc.returncode is None:
            self._interrupt_process(proc)
            return True
        # it never started — mark it in the database
        async with session_scope() as s:
            turn = await s.get(Turn, turn_id)
            if turn and turn.status in ("queued", "running", "waiting_approval"):
                turn.status = "cancelled"
                turn.finished_at = utcnow()
        await bus.publish(f"turn:{turn_id}", {"kind": "status", "turn_id": turn_id,
                                             "status": "cancelled"})
        return False

    # ------------------------------------------------------------------ recovery
    async def _recover(self) -> None:
        """After a restart: kill orphaned processes, return jobs to the queue."""
        cutoff = datetime.now(UTC) - timedelta(seconds=45)
        async with session_scope() as s:
            jobs = (await s.execute(
                sa.select(Job).where(Job.state == "running"))).scalars().all()
            for job in jobs:
                if job.pid and _pid_matches(job.pid, job.ref_id):
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(job.pid, signal.SIGTERM)
                stale = job.heartbeat_at is None or _naive(job.heartbeat_at) < cutoff
                if stale:
                    job.state = "queued"
                    job.locked_by = None
                    job.heartbeat_at = None
                    job.version += 1
                    log.warning("recovery: job %s goes back to the queue (attempt=%s)",
                                job.id, job.attempt)
                    turn = await s.get(Turn, job.ref_id)
                    if turn and turn.status in ("running", "waiting_approval"):
                        turn.status = "queued"
                        turn.error = (turn.error or "") + " [resumed after restart]"
            await s.flush()

    # ------------------------------------------------------------------ loops
    async def _heartbeat_loop(self) -> None:
        while not self._stopping:
            try:
                await asyncio.sleep(5)
                async with session_scope() as s:
                    await s.execute(
                        sa.update(Job)
                        .where(Job.state == "running", Job.locked_by == self.worker_id)
                        .values(heartbeat_at=utcnow()))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("heartbeat")

    async def _dispatch_loop(self) -> None:
        assert self._sem is not None
        while not self._stopping:
            try:
                await self._sem.acquire()
            except asyncio.CancelledError:
                raise
            try:
                claimed = await self._claim_next()
            except Exception:
                log.exception("claim")
                claimed = None
            if claimed is None:
                self._sem.release()
                await asyncio.sleep(0.35)
                continue
            job_id, turn_id, session_id, agent_id = claimed
            self._active_sessions[session_id] = turn_id
            self._active_agents[agent_id] += 1
            task = asyncio.create_task(
                self._run_job(job_id, turn_id, session_id, agent_id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _claim_next(self) -> tuple[str, str, str, str] | None:
        now = datetime.now(UTC)
        async with session_scope() as s:
            candidates = (await s.execute(
                sa.select(Job).where(Job.state == "queued")
                .order_by(Job.priority.asc(), Job.created_at.asc()).limit(25))).scalars().all()
            for job in candidates:
                if job.run_after and _naive(job.run_after) > now:
                    continue
                turn = await s.get(Turn, job.ref_id)
                if turn is None:
                    job.state = "failed"
                    job.error = "the turn does not exist"
                    continue
                if turn.status in TERMINAL:
                    job.state = "done"
                    continue
                session = await s.get(ChatSession, turn.session_id)
                if session is None:
                    job.state = "failed"
                    job.error = "the session does not exist"
                    continue
                # session busy -> defer, never block the queue
                if session.id in self._active_sessions:
                    job.run_after = now + timedelta(seconds=2)
                    continue
                agent_id = session.agent_id
                agent = await s.get(Agent, agent_id)
                limit = max(1, (agent.concurrency_limit if agent else 1))
                if self._active_agents[agent_id] >= limit:
                    job.run_after = now + timedelta(seconds=2)
                    continue
                # atomic job claim (works on SQLite and PostgreSQL)
                result = await s.execute(
                    sa.update(Job)
                    .where(Job.id == job.id, Job.state == "queued")
                    .values(state="running", locked_by=self.worker_id,
                            heartbeat_at=utcnow(), attempt=Job.attempt + 1,
                            version=Job.version + 1))
                if result.rowcount != 1:
                    continue
                await s.flush()
                return job.id, turn.id, session.id, agent_id
        return None

    # ------------------------------------------------------------------ wykonanie
    async def _run_job(self, job_id: str, turn_id: str,
                       session_id: str, agent_id: str) -> None:
        assert self._sem is not None
        status, error = "failed", ""
        try:
            status, error = await self._execute_turn(turn_id)
        except asyncio.CancelledError:
            status, error = "cancelled", "interrupted (application shutdown)"
            raise
        except Exception as exc:
            log.exception("turn %s failed to execute", turn_id)
            status, error = "failed", f"{type(exc).__name__}: {exc}"
        finally:
            self._active_sessions.pop(session_id, None)
            self._active_agents[agent_id] = max(0, self._active_agents[agent_id] - 1)
            self._cancel.discard(turn_id)
            self._procs.pop(turn_id, None)
            self._sem.release()
            async with session_scope() as s:
                job = await s.get(Job, job_id)
                if job:
                    job.state = "done"
                    job.error = error[:2000] if error else ""
                    job.pid = None
                if status in TERMINAL:
                    # The exception may have hit before the status was saved — never leave
                    # the turn in "queued", it would never be picked up again.
                    turn = await s.get(Turn, turn_id)
                    if turn is not None and turn.status not in TERMINAL:
                        turn.status = status
                        turn.error = (error or "")[:2000]
                        turn.finished_at = utcnow()
                        if turn.started_at is None:
                            turn.started_at = utcnow()
            if status in TERMINAL:
                await bus.publish(f"turn:{turn_id}", {
                    "kind": "status", "turn_id": turn_id, "status": status, "error": error})
                await bus.publish("global", {
                    "kind": "turn.finished", "turn_id": turn_id, "status": status,
                    "error": error, "agent_id": agent_id, "session_id": session_id})

    async def _execute_turn(self, turn_id: str) -> tuple[str, str]:
        # --- input data ---
        async with session_scope() as s:
            turn = await s.get(Turn, turn_id)
            if turn is None:
                return "failed", "the turn does not exist"
            if turn.status in TERMINAL:
                return turn.status, turn.error
            session = await s.get(ChatSession, turn.session_id)
            agent = await s.get(Agent, session.agent_id) if session else None
            if session is None or agent is None:
                turn.status = "failed"
                turn.error = "no session or agent"
                return "failed", turn.error
            turn.status = "running"
            turn.started_at = utcnow()
            turn.error = ""
            await s.flush()
            env_resolution = await resolve_agent_env(s, agent.id)
            agent_snapshot = _snapshot(agent)
            session_snapshot = _snapshot(session)
            user_prompt = turn.prompt
            seq = turn.seq
            turn_schema = turn.output_schema

        # --- remote machine: all the work happens on the worker ---
        if agent_snapshot.get("runner_id"):
            return await self._execute_remote(
                turn_id, agent_snapshot, session_snapshot, user_prompt, seq,
                turn_schema, env_resolution, engine_name=agent_snapshot["engine"])

        engine = get_engine(agent_snapshot["engine"])
        cwd, worktree_path, wt_error = await self._resolve_cwd(
            session_snapshot, agent_snapshot, turn_id)
        if cwd is None:
            await self._finalize(turn_id, "failed", wt_error)
            return "failed", wt_error

        version = await engine_version(engine.name)
        schema = None
        opts = dict(agent_snapshot["engine_opts"] or {})
        # MCP bridge: the CLI asks the UI to approve individual tool calls.
        if engine.name == "claude" and agent_snapshot.get("approval_bridge"):
            try:
                config = write_mcp_config(turn_id)
                opts["approval_tool"] = APPROVAL_TOOL
                opts["mcp_config"] = str(config)
            except OSError as exc:
                log.warning("could not write the MCP configuration: %s", exc)
        schema_raw = turn_schema if isinstance(turn_schema, dict) else opts.get("output_schema")
        if isinstance(schema_raw, dict):
            schema = schema_raw
            if engine.name == "codex":
                tmp = Path(tempfile.mkdtemp(prefix="orch-schema-"))
                schema_file = tmp / "schema.json"
                schema_file.write_text(json.dumps(schema), encoding="utf-8")
                opts["schema_path"] = str(schema_file)
            opts["last_message_path"] = str(settings.artifacts_dir / f"{turn_id}.last.json")

        request = TurnRequest(
            turn_id=turn_id,
            prompt=compose_prompt(agent_snapshot["system_prompt"],
                                  agent_snapshot["skill_prompt"], user_prompt),
            user_prompt=user_prompt,
            cwd=cwd,
            model=agent_snapshot["model"] or None,
            permission_preset=agent_snapshot["permission_preset"],
            session_ref=session_snapshot["engine_session_id"],
            new_session_id=None,
            max_turns=_max_turns(agent_snapshot.get("max_turns")),
            max_budget_usd=agent_snapshot["max_budget_usd"],
            output_schema=schema,
            engine_opts=opts,
            allow_dangerous=settings.allow_yolo,
            extra_env=env_resolution.values,
        )
        argv = engine.build_command(request)
        env = engine.build_env(request)

        log_path = settings.logs_dir / f"{turn_id}.jsonl"
        state = ParserState()
        sink = EventSink(turn_id)
        warnings: list[str] = []
        rollout_task: asyncio.Task | None = None
        rollout_stop = asyncio.Event()

        if agent_snapshot["permission_preset"] == "autonomous" and not settings.allow_yolo:
            warnings.append("Preset 'autonomous' blocked (ALLOW_YOLO=0) — limited permissions used instead.")

        await bus.publish(f"turn:{turn_id}", {
            "kind": "started", "turn_id": turn_id,
            "command": shell_preview(argv[1:] if len(argv) > 1 else argv),
            "cwd": cwd, "engine": engine.name, "seq": seq,
            "env_keys": env_resolution.keys})

        started = time.monotonic()
        timeout = agent_snapshot["turn_timeout_s"] or settings.default_turn_timeout_s
        stderr_tail: list[str] = []
        exit_code: int | None = None
        timed_out = False
        cancelled = False

        with open(log_path, "a", encoding="utf-8") as log_file:
            log_file.write(json.dumps({"ts": utcnow().isoformat(), "cmd": argv}) + "\n")
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv, cwd=cwd, env=env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True)          # own process group = a clean ^C
            except FileNotFoundError:
                await self._finalize(turn_id, "failed",
                                     f"Executable not found: {argv[0]}. "
                                     f"Install the CLI or set the path in the agent options.")
                return "failed", "executable not found"
            except PermissionError as exc:
                await self._finalize(turn_id, "failed", f"No permission to run: {exc}")
                return "failed", str(exc)

            self._procs[turn_id] = proc
            # request_cancel() can arrive after the turn is marked running but before
            # create_subprocess_exec() returns and registers the process. In that race
            # it records the cancellation without being able to signal a PID. Recheck
            # immediately after registration so the newly-started CLI is stopped too.
            if turn_id in self._cancel:
                self._interrupt_process(proc)
            async with session_scope() as s:
                job = (await s.execute(sa.select(Job).where(
                    Job.ref_id == turn_id, Job.state == "running"))).scalars().first()
                if job:
                    job.pid = proc.pid
            await bus.publish("global", {"kind": "process.started", "turn_id": turn_id,
                                         "pid": proc.pid})

            async def read_stderr() -> None:
                assert proc.stderr is not None
                while True:
                    line = await proc.stderr.readline()
                    if not line:
                        break
                    text = line.decode("utf-8", "replace").rstrip("\n")
                    if text.strip():
                        stderr_tail.append(text[:500])
                        del stderr_tail[:-40]
                        log_file.write(json.dumps({"stderr": text[:2000]}) + "\n")

            async def read_stdout() -> None:
                nonlocal rollout_task
                assert proc.stdout is not None
                while True:
                    line = await proc.stdout.readline()
                    if not line:
                        break
                    text = line.decode("utf-8", "replace").rstrip("\n")
                    if not text.strip():
                        continue
                    log_file.write(text[:20000] + "\n")
                    for event in engine.parse_line(text, state):
                        await sink.add(event)
                    if engine.name == "codex" and state.session_id and rollout_task is None:
                        rollout_task = asyncio.create_task(tail_rollout_reasoning(
                            state.session_id, sink.add, rollout_stop, state.warnings))

            readers = asyncio.gather(read_stdout(), read_stderr())
            try:
                await asyncio.wait_for(readers, timeout=timeout)
                exit_code = await proc.wait()
            except TimeoutError:
                timed_out = True
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                await asyncio.sleep(3)
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                readers.cancel()
                with contextlib.suppress(Exception):
                    await readers
            finally:
                if turn_id in self._cancel:
                    cancelled = True
                rollout_stop.set()
                if rollout_task is not None:
                    with contextlib.suppress(Exception):
                        await rollout_task
                await sink.flush()

        duration = time.monotonic() - started
        if warnings:
            for warning in warnings:
                await sink.add(NormalizedEvent("info", {"message": warning,
                                                        "level": "warning"}, "internal"))

        # --- structured result from a file (Codex) ---
        last_path = opts.get("last_message_path")
        if last_path and Path(last_path).exists():
            try:
                raw = Path(last_path).read_text(encoding="utf-8").strip()
                with contextlib.suppress(json.JSONDecodeError):
                    state.structured_output = json.loads(raw)
            except OSError:
                pass

        status, error = self._classify(state, exit_code, timed_out, cancelled, stderr_tail)
        if cancelled:
            status = "cancelled"
        elif timed_out:
            status = "timeout"
            error = f"timeout exceeded ({int(timeout)} s)"

        # --- diff and wrap-up ---
        diff_path = None
        diff_stat = ""
        if worktree_path:
            with contextlib.suppress(Exception):
                diff_stat = await worktrees.diff_stat(worktree_path)
                patch = await worktrees.diff_patch(worktree_path)
                if patch.strip():
                    diff_path = settings.artifacts_dir / f"{turn_id}.patch"
                    diff_path.write_text(patch, encoding="utf-8")
                    diff_path = str(diff_path)

        await self._finalize(
            turn_id, status, error,
            exit_code=exit_code, cost=state.cost_usd, tokens_in=state.tokens_in,
            tokens_out=state.tokens_out, engine_session_id=state.session_id,
            result_text=state.text, output={"structured": state.structured_output,
                                            "duration_s": round(duration, 2),
                                            "warnings": state.warnings,
                                            "env_keys": env_resolution.keys,
                                            "env_sources": env_resolution.sources,
                                            "stderr_tail": stderr_tail[-20:]},
            diff_stat=diff_stat, diff_patch_path=diff_path, log_path=str(log_path),
            worktree_path=worktree_path, engine_version=version)
        log.info("turn %s -> %s (%.1fs, exit=%s)", turn_id, status, duration, exit_code)
        return status, error

    async def _execute_remote(self, turn_id: str, agent: dict, session: dict,
                              user_prompt: str, seq: int, turn_schema: dict | None,
                              env_resolution, engine_name: str) -> tuple[str, str]:
        """Dispatch a turn to a remote machine (`run-worker.sh` on the other computer)."""
        from .runners.hub import hub

        runner_id = agent["runner_id"]
        if not hub.is_online(runner_id):
            message = ("The remote machine is offline. Start `./run-worker.sh` on it "
                       "and check the address and client secret in the Machines tab.")
            await self._finalize(turn_id, "failed", message)
            return "failed", message

        # We send paths as they are: the worker maps them to its own (`--path-map`).
        workdir = (session.get("working_dir") or agent.get("working_dir") or "").strip()
        project_root = ""
        if not workdir:
            async with session_scope() as s:
                if session.get("project_id"):
                    project = await s.get(Project, session["project_id"])
                    project_root = project.root_path if project else ""
        isolate = bool(session.get("isolate_worktree", True))

        opts = dict(agent.get("engine_opts") or {})
        payload = {
            "turn_id": turn_id,
            "engine": engine_name,
            "prompt": compose_prompt(agent.get("system_prompt", ""),
                                    agent.get("skill_prompt", ""), user_prompt),
            "user_prompt": user_prompt,
            "cwd": workdir,
            "project_root": project_root,
            "isolate": isolate,
            "model": agent.get("model") or None,
            "permission_preset": agent.get("permission_preset"),
            "session_ref": session.get("engine_session_id"),
            "max_turns": _max_turns(agent.get("max_turns")),
            "max_budget_usd": agent.get("max_budget_usd"),
            "output_schema": turn_schema if isinstance(turn_schema, dict) else
                             opts.get("output_schema"),
            "engine_opts": opts,
            "env": env_resolution.values,
            "timeout_s": agent.get("turn_timeout_s") or settings.default_turn_timeout_s,
            "approval_bridge": bridge_payload(turn_id) if agent.get("approval_bridge")
                               and engine_name == "claude" else None,
        }

        sink = EventSink(turn_id)
        await bus.publish(f"turn:{turn_id}", {
            "kind": "started", "turn_id": turn_id, "engine": engine_name,
            "command": f"[zdalnie] {engine_name}", "cwd": workdir or project_root,
            "seq": seq, "env_keys": env_resolution.keys, "runner_id": runner_id})

        async def on_event(event: dict) -> None:
            # The worker sends the same normalized events as the local parser.
            await sink.add(NormalizedEvent(type=event.get("type", "message"),
                                           payload=event.get("payload") or {},
                                           raw_type=event.get("raw_type")))

        timeout = float(payload["timeout_s"]) + 60
        started = time.monotonic()
        try:
            result = await self._dispatch_with_retry(runner_id, payload, on_event, timeout, sink)
        except TimeoutError:
            await sink.flush()
            await self._finalize(turn_id, "timeout", "the remote machine did not answer in time")
            return "timeout", "timeout"
        except Exception as exc:  # noqa: BLE001 — offline, busy, dropped connection
            await sink.flush()
            await self._finalize(turn_id, "failed", str(exc))
            return "failed", str(exc)

        await sink.flush()
        duration = time.monotonic() - started
        status = result.get("status") or "failed"
        if status not in TERMINAL:
            status = "failed"
        error = (result.get("error") or "")[:2000]

        patch_path = None
        if result.get("diff_patch"):
            patch_path = settings.artifacts_dir / f"{turn_id}.diff"
            patch_path.write_text(result["diff_patch"], encoding="utf-8")
        log_path = settings.logs_dir / f"{turn_id}.jsonl"
        if result.get("log"):
            log_path.write_text(result["log"], encoding="utf-8")

        await self._finalize(
            turn_id, status, error,
            result_text=result.get("text") or "",
            engine_session_id=result.get("engine_session_id"),
            cost_usd=float(result.get("cost_usd") or 0.0),
            tokens_in=int(result.get("tokens_in") or 0),
            tokens_out=int(result.get("tokens_out") or 0),
            exit_code=result.get("exit_code"),
            output={"structured": result.get("structured"),
                    "duration_s": round(duration, 2),
                    "warnings": result.get("warnings") or [],
                    "env_keys": env_resolution.keys,
                    "env_sources": env_resolution.sources,
                    "runner_id": runner_id,
                    "runner_name": result.get("runner_name"),
                    "worktree": result.get("worktree"),
                    "stderr_tail": (result.get("stderr_tail") or [])[-20:]},
            diff_stat=result.get("diff_stat") or "",
            diff_patch_path=str(patch_path) if patch_path else None,
            log_path=str(log_path) if log_path.exists() else None,
        )
        log.info("turn %s -> %s (remote: %s, %.1fs)", turn_id, status,
                 result.get("runner_name") or runner_id, duration)
        return status, error

    RETRY_WAIT_S = 25.0

    async def _dispatch_with_retry(self, runner_id: str, payload: dict, on_event, timeout: float,
                                   sink) -> dict:
        """Dispatch a turn to a remote machine; after a dropped link it waits for a comeback and retries once.

        We retry only when the worker has not sent a single event yet — otherwise
        we would duplicate work that is already visible in the transcript.
        """
        from .runners.hub import hub
        try:
            return await hub.dispatch(runner_id, payload, on_event, timeout)
        except RuntimeError as exc:
            if sink.seq or "disconnect" not in str(exc).lower():
                raise
            if not await self._wait_online(runner_id, self.RETRY_WAIT_S):
                raise
            log.info("machine %s came back — retrying the dispatch", runner_id)
            await bus.publish(f"turn:{payload.get('turn_id')}", {
                "kind": "info", "turn_id": payload.get("turn_id"),
                "payload": {"message": "the machine came back — retrying the dispatch", "level": "warning"}})
            return await hub.dispatch(runner_id, payload, on_event, timeout)

    @staticmethod
    async def _wait_online(runner_id: str, seconds: float) -> bool:
        from .runners.hub import hub
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if hub.is_online(runner_id):
                return True
            await asyncio.sleep(1.0)
        return hub.is_online(runner_id)

    async def _resolve_cwd(self, session: dict, agent: dict,
                           turn_id: str) -> tuple[str | None, str | None, str]:
        """Working directory of the turn. Defaults to an isolated worktree when the project is a git repo."""
        isolate = session.get("isolate_worktree", True)
        base = (session.get("working_dir") or agent.get("working_dir") or "").strip()
        if not base:
            async with session_scope() as s:
                from .models import Project
                project = await s.get(Project, session.get("project_id")) \
                    if session.get("project_id") else None
                base = project.root_path if project else ""
        if not base:
            return None, None, (
                "The agent has neither a working directory nor a project. "
                "Fill in the 'working directory' field in the agent definition.")
        base_path = Path(base).expanduser()
        if not base_path.is_dir():
            return None, None, f"The working directory does not exist: {base_path}"

        # resumed turn — reuse the existing worktree
        async with session_scope() as s:
            turn = await s.get(Turn, turn_id)
            existing = turn.worktree_path if turn else None
        if existing and Path(existing).is_dir():
            return existing, existing, ""

        if not isolate:
            return str(base_path), None, ""
        try:
            wt = await worktrees.create_worktree(str(base_path), turn_id)
            async with session_scope() as s:
                turn = await s.get(Turn, turn_id)
                if turn is not None:
                    turn.worktree_path = wt.path
                    turn.worktree_branch = wt.branch
                    turn.output = dict(turn.output or {}) | {"base_root": wt.repo_root}
            return wt.path, wt.path, ""
        except worktrees.GitError as exc:
            log.warning("worktree unavailable (%s) — working in the shared directory", exc)
            await bus.publish("global", {"kind": "warning", "turn_id": turn_id,
                                         "message": f"Worktree isolation unavailable: {exc}"})
            return str(base_path), None, ""

    # ------------------------------------------------------------------ finalize
    @staticmethod
    def _classify(state: ParserState, exit_code: int | None, timed_out: bool,
                  cancelled: bool, stderr_tail: list[str]) -> tuple[str, str]:
        if cancelled:
            return "cancelled", "cancelled by the user"
        if timed_out:
            return "timeout", "timeout"
        error = state.error
        if exit_code not in (0, None) and not error:
            error = f"process exited with code {exit_code}"
            if stderr_tail:
                error += ": " + stderr_tail[-1][:300]
        if error:
            return "failed", error
        if exit_code is None:
            return "failed", "the process returned no exit code"
        return "succeeded", ""

    async def _finalize(self, turn_id: str, status: str, error: str, **fields: Any) -> None:
        async with session_scope() as s:
            turn = await s.get(Turn, turn_id)
            if turn is None:
                return
            turn.status = status
            turn.finished_at = utcnow()
            turn.error = (error or "")[:8000]
            for key, value in fields.items():
                if value is not None and hasattr(turn, key):
                    setattr(turn, key, value)
            if fields.get("cost") is None:
                turn.cost_usd = turn.cost_usd or 0.0
            session = await s.get(ChatSession, turn.session_id)
            if session:
                session.last_activity_at = utcnow()
                session.total_cost_usd = float(session.total_cost_usd or 0) + \
                    float(fields.get("cost") or 0)
                if fields.get("engine_session_id") and not session.engine_session_id:
                    session.engine_session_id = fields["engine_session_id"]
                if session.title in ("New chat", "") and turn.seq == 1:
                    session.title = (turn.prompt or "").strip().splitlines()[0][:60] or "Chat"
            node_run_id = turn.node_run_id
            if node_run_id:
                node_run = await s.get(NodeRun, node_run_id)
                if node_run:
                    node_run.turn_id = turn_id
                    node_run.status = ("succeeded" if status == "succeeded" else
                                       "failed" if status in ("failed", "timeout") else
                                       "cancelled")
                    node_run.finished_at = utcnow()
                    node_run.outputs = {
                        "text": (turn.result_text or "")[:20000],
                        "structured": (turn.output or {}).get("structured"),
                    }
                    node_run.error = turn.error
            s.add(AuditLog(action=f"turn.{status}", entity="turn", entity_id=turn_id,
                           meta={"error": (error or "")[:300]}))


def _snapshot(obj: Any) -> dict:
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}


def _naive(dt: datetime) -> datetime:
    """SQLite returns naive datetimes — we compare in UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _pid_matches(pid: int, marker: str) -> bool:
    """Does the PID still belong to our process? (protects against killing a foreign process)"""
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
    except (OSError, FileNotFoundError):
        return False
    return marker in cmdline or "demo_engine" in cmdline


runner = Runner()
