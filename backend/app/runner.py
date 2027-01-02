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
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from .config import settings
from .db import session_scope
from .engines.base import (
    NormalizedEvent,
    ParserState,
    TurnRequest,
    compose_prompt,
    lost_session,
    shell_preview,
)
from .engines.codex import RolloutTail, tail_rollout_reasoning
from .engines.registry import engine_version, get_engine
from .lines import iter_lines
from .models import (
    Agent,
    Approval,
    AuditLog,
    ChatBranch,
    ChatSession,
    FlowRun,
    Job,
    NodeRun,
    Project,
    RunEvent,
    Turn,
    utcnow,
)
from .realtime import bus
from .sanitize import clean, clean_text
from .services import (
    agent_files,
    budgets,
    chat_worktrees,
    handover,
    notify_rules,
    run_files,
    versions,
    worktrees,
)
from .services import chat_branches as branches
from .services.approvals import TOOL_NAME as APPROVAL_TOOL
from .services.approvals import bridge_payload, write_mcp_config
from .services.capabilities import attachment_hints, deliver_attachments
from .services.decide_links import link_for
from .services.envs import resolve_agent_env
from .services.limits import Limits, get_limits
from .services.notifications import notify_soon

log = logging.getLogger("syqenza.runner")

TERMINAL = {"succeeded", "failed", "cancelled", "timeout"}

LOST_SESSION_NOTE = ("The CLI no longer has this conversation — a new one was started. "
                     "The agent does not see the earlier messages of this chat.")


# Put before the message when a turn goes on after the app was stopped in the middle of it.
RESUME_NOTE = (
    "[The app was restarted while you were working on the message below, so you were cut off. "
    "Do not start over: look at what is already done, here in the conversation and in the "
    "files, check the last thing you were doing, and carry on from there.]\n\n")
MACHINE_BACK_S = 60.0       # how long a remote machine has to connect again after a restart


class _AppStopping(Exception):
    """The turn ended only because the app is going down."""


class _SpawnError(Exception):
    """The CLI could not be started: (message for the turn, short reason)."""


class EventSink:
    """Event buffer: batched INSERT + immediate push to WebSockets."""

    def __init__(self, turn_id: str, start: int = 0) -> None:
        self.turn_id = turn_id
        self._buffer: list[dict[str, Any]] = []
        self.seq = self.start = start          # a resumed turn goes on counting
        self._last_flush = time.monotonic()
        self._lock = asyncio.Lock()

    async def add(self, event: NormalizedEvent) -> None:
        self.seq += 1
        # A CLI prints anything — including bytes PostgreSQL refuses (U+0000, lone
        # surrogates). Cleaning here covers the local runner AND the remote worker
        # (its events arrive through the same sink), and the push to the browser.
        payload = clean(event.payload)
        row = {
            "turn_id": self.turn_id,
            "seq": self.seq,
            "ts": utcnow(),
            "type": clean_text(event.type, 40),
            "payload": payload,
            "raw_type": clean_text(event.raw_type, 60),
        }
        self._buffer.append(row)
        await bus.publish(f"turn:{self.turn_id}",
                          {"kind": "event", "turn_id": self.turn_id, "seq": self.seq,
                           "type": row["type"], "payload": payload})
        if len(self._buffer) >= 40 or (
                time.monotonic() - self._last_flush > settings.event_flush_ms / 1000):
            await self.flush()

    async def flush(self) -> None:
        """Store the buffered events. **Never** breaks the turn.

        Storing a transcript is not worth losing a 30-minute turn: when the batch
        INSERT fails (the DataError above, a closed connection, a full disk) we
        retry row by row, and drop only the rows that still cannot be stored. The
        browser has already received every event over the WebSocket, so the UI
        stays complete; the database is the durable copy, not the only one.
        """
        async with self._lock:
            if not self._buffer:
                return
            batch, self._buffer = self._buffer, []
            self._last_flush = time.monotonic()
            try:
                async with session_scope() as s:
                    await s.execute(sa.insert(RunEvent), batch)
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                # A transcript write must not kill a turn (ruff: BLE001 applies below
                # only to rows we deliberately drop).
                log.exception("could not store %s events of turn %s — retrying one by one",
                              len(batch), self.turn_id)
            kept = 0
            for row in batch:
                try:
                    async with session_scope() as s:
                        await s.execute(sa.insert(RunEvent), [row])
                    kept += 1
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001  (the row is dropped, the turn goes on)
                    log.warning("dropping an unstorable event (turn %s, seq %s, type %s)",
                                self.turn_id, row.get("seq"), row.get("type"))
            if kept != len(batch):
                log.warning("turn %s: stored %s/%s events of a batch",
                            self.turn_id, kept, len(batch))


async def _drain(awaitable, *, cancel: bool = True) -> None:
    """Wait for a task/future we gave up on, without turning that into our own death.

    Two rules:

    * a cancelled future raises ``CancelledError`` when awaited — ``suppress(Exception)``
      does not catch it (``CancelledError`` is a ``BaseException`` since 3.8), so the
      neat "the turn timed out" path used to escape as a bogus cancellation;
    * but if *this* task is being cancelled (the app is stopping, the user hit
      Ctrl-C), the ``CancelledError`` must travel further — swallowing it would
      leave the turn running while the process is going down.

    ``Task.cancelling()`` tells the two apart: it is non-zero only when somebody
    cancelled *us*.
    """
    if cancel:
        with contextlib.suppress(Exception):
            awaitable.cancel()
    try:
        await awaitable
    except asyncio.CancelledError:
        me = asyncio.current_task()
        if me is not None and me.cancelling():
            raise
    except Exception:      # noqa: BLE001 — a drained child is never interesting
        pass


def _wants_isolation(session: dict, agent: dict) -> bool:
    """Does this turn get its own git worktree instead of the shared directory?

    The session owns the decision (it is created from the agent's setting and can be
    changed per chat since `PATCH /api/sessions/{id}`), the agent is the fallback for
    rows that never stored a value. `None` must not silently mean "isolate": a chat
    switched to the shared directory has to stay there, and vice versa.
    """
    value = session.get("isolate_worktree")
    if value is None:
        value = agent.get("isolate_worktree")
    return True if value is None else bool(value)


def _max_turns(value) -> int:
    """0 = no limit (the CLI then gets no --max-turns); None = the default value."""
    if value is None:
        return settings.max_turns_default
    return max(0, int(value))


class Runner:
    def __init__(self) -> None:
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"
        self._active_sessions: dict[str, str] = {}       # session_id -> turn_id
        self._active_agents: dict[str, int] = defaultdict(int)   # chat turns per agent
        # claimed turns of flow nodes: turn_id -> (root flow run, the node's flow run)
        self._flow_turns: dict[str, tuple[str, str]] = {}
        self._machine_turns: dict[str, str] = {}         # turn_id -> runner_id, sent or not yet
        self._roots: dict[str, tuple[str, str]] = {}     # node_run_id -> (root, own flow run)
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        self._remotes: dict[str, str] = {}               # turn_id -> runner_id (remote machine)
        self._agent_copies: dict[str, list[Path]] = {}   # turn_id -> agent files copied for it
        self._cancel: set[str] = set()
        self._over_budget: dict[str, float] = {}         # turn_id -> what it had cost when stopped
        self._asked: set[str] = set()                    # cost limits a human was told about
        self._tasks: set[asyncio.Task] = set()
        self._loops: list[asyncio.Task] = []
        self._stopping = False
        self._started_at: datetime | None = None

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._started_at = utcnow()
        await self._recover()
        self._loops = [
            asyncio.create_task(self._dispatch_loop(), name="dispatch-loop"),
            asyncio.create_task(self._heartbeat_loop(), name="heartbeat-loop"),
        ]
        async with session_scope() as s:
            limits = await get_limits(s)
        log.info("runner started (worker=%s, limit=%s)", self.worker_id, limits.max_agents)

    def going_down(self) -> None:
        """Called on the stop signal itself: the links to the machines close, and maybe the
        engines too, before `stop()` runs, and that must not pass for a failure."""
        self._stopping = True

    async def stop(self) -> None:
        """Turns at work go back to the queue and go on after the next start."""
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
        signalled = False
        proc = self._procs.get(turn_id)
        if proc and proc.returncode is None:
            self._interrupt_process(proc)
            signalled = True
        # A remote turn has no local process: the worker has to be told, otherwise
        # the agent on the other machine runs to the end and nobody sees the result.
        runner_id = self._remotes.get(turn_id)
        if runner_id:
            from .runners.hub import hub
            if await hub.cancel(runner_id, turn_id):
                signalled = True
        if signalled:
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

    def is_busy(self, turn_id: str) -> bool:
        """Is this process still working on the turn (its wind-down included)?"""
        return turn_id in self._active_sessions.values()

    def clear_cancel(self, turn_id: str) -> None:
        """Forget an earlier "Stop" before the turn is queued again.

        A turn stopped while it was still queued never ran, so nothing else would
        remove the flag — and the retried CLI got SIGINT the moment it started.
        """
        self._cancel.discard(turn_id)

    async def _stop_work(self, turn_id: str) -> None:
        """Stop the *actual* work of a turn, not just its bookkeeping.

        This is the difference between "the UI says the agent stopped" and "the
        agent stopped". The CLI runs in its own session (`start_new_session=True`)
        and a worker is a separate process on another machine — cancelling the
        asyncio task that *watches* them changes nothing for them. A turn that is
        abandoned (task cancelled, exception, app shutdown) must take the engine
        down with it, otherwise the agent keeps editing files after the transcript
        has already been closed.
        """
        proc = self._procs.get(turn_id)
        if proc is not None and proc.returncode is None:
            self._interrupt_process(proc)          # SIGINT, SIGKILL after 8 s
        runner_id = self._remotes.get(turn_id)
        if runner_id:
            from .runners.hub import hub
            await hub.cancel(runner_id, turn_id)

    async def _halt(self, turn_id: str) -> None:
        """Stop the engine and wait until it is gone: after the restart another one works on
        the same files."""
        proc = self._procs.get(turn_id)
        await self._stop_work(turn_id)
        if proc is None:
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), 5)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)        # and whatever it had started

    # ------------------------------------------------------------------ recovery
    async def _back_to_queue(self, s, job: Job, turn: Turn | None) -> None:
        job.state = "queued"
        job.locked_by = None
        job.heartbeat_at = None
        job.version += 1
        if turn is None or turn.status not in ("queued", "running", "waiting_approval"):
            return
        turn.status = "queued"
        turn.error = ""
        turn.output = {**(turn.output or {}), "interrupted": True}
        # The engine that asked is gone; the next one asks again.
        await s.execute(sa.update(Approval).where(
            Approval.turn_id == turn.id, Approval.status == "pending").values(
            status="expired", note="the app was restarted", decided_at=utcnow()))

    async def _recover(self, *, again: bool = False) -> None:
        """After a restart: kill orphaned processes, return jobs to the queue.

        Mostly for an app that was killed: one that was stopped has done it already.
        `again`: a look a while later, for jobs of another computer that may still live.
        """
        cutoff = datetime.now(UTC) - timedelta(seconds=45)
        async with session_scope() as s:
            jobs = (await s.execute(
                sa.select(Job).where(Job.state == "running"))).scalars().all()
            for job in jobs:
                if again and job.locked_by == self.worker_id:
                    continue
                stale = job.heartbeat_at is None or _naive(job.heartbeat_at) < cutoff
                if not stale and not _worker_gone(job.locked_by):
                    continue
                if job.pid and _pid_matches(job.pid, job.ref_id):
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(job.pid, signal.SIGKILL)     # it leads its own group
                log.warning("recovery: job %s goes back to the queue (attempt=%s)",
                            job.id, job.attempt)
                await self._back_to_queue(s, job, await s.get(Turn, job.ref_id))
            if not again:
                # Killed between writing a step's turn down and queueing it.
                known = sa.select(Job.ref_id).where(Job.state.in_(("queued", "running")))
                for turn_id in (await s.execute(sa.select(Turn.id).where(
                        Turn.status == "queued", Turn.node_run_id.is_not(None),
                        Turn.id.not_in(known)))).scalars().all():
                    s.add(Job(kind="turn", ref_id=turn_id, priority=50, state="queued"))
            await s.flush()

    # ------------------------------------------------------------------ loops
    async def _heartbeat_loop(self) -> None:
        look_again = time.monotonic() + 60
        while not self._stopping:
            try:
                await asyncio.sleep(5)
                if look_again and time.monotonic() > look_again:
                    look_again = 0
                    await self._recover(again=True)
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
        while not self._stopping:
            try:
                claimed = await self._claim_next()
            except Exception:
                log.exception("claim")
                claimed = None
            if claimed is None:
                await asyncio.sleep(0.35)
                continue
            job_id, turn_id, session_id, agent_id = claimed
            task = asyncio.create_task(
                self._run_job(job_id, turn_id, session_id, agent_id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _claim_next(self) -> tuple[str, str, str, str] | None:
        """Takes the first queued job the concurrency limits let run now.

        A blocked job stays `queued` and is looked at again on the next pass, so it
        never holds up the ones behind it.
        """
        now = datetime.now(UTC)
        claim = None
        spent: dict[str | None, dict | None] = {}
        held: list[dict] = []
        async with session_scope() as s:
            limits = await get_limits(s)
            if len(self._active_sessions) >= limits.max_agents:
                return None
            rows = (await s.execute(
                sa.select(Job, Turn, ChatSession, Agent)
                .outerjoin(Turn, Turn.id == Job.ref_id)
                .outerjoin(ChatSession, ChatSession.id == Turn.session_id)
                .outerjoin(Agent, Agent.id == ChatSession.agent_id)
                .where(Job.state == "queued")
                .order_by(Job.priority.asc(), Job.created_at.asc()))).all()
            for job, turn, session, agent in rows:
                if job.run_after and _naive(job.run_after) > now:
                    continue
                if turn is None:
                    job.state = "failed"
                    job.error = "the turn does not exist"
                    continue
                if turn.status in TERMINAL:
                    job.state = "done"
                    continue
                if session is None:
                    job.state = "failed"
                    job.error = "the session does not exist"
                    continue
                flow = await self._flow_of(s, turn)
                if self._blocker(limits, session.id, agent, flow):
                    continue
                root = flow[0] if flow else None
                if root not in spent:             # one look per run and pass, not per job
                    spent[root] = await budgets.blocker(s, root)
                if spent[root]:
                    held.append(spent[root])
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
                claim = (job.id, turn.id, session.id, session.agent_id, flow,
                         agent.runner_id if agent else None)
                break
        for state in held:
            await self._ask_for_more(state)
        if claim is None:
            return None
        job_id, turn_id, session_id, agent_id, flow, runner_id = claim
        self._active_sessions[session_id] = turn_id
        if flow:
            self._flow_turns[turn_id] = flow
        else:
            self._active_agents[agent_id] += 1
        if runner_id:
            self._machine_turns[turn_id] = runner_id
        return job_id, turn_id, session_id, agent_id

    async def _ask_for_more(self, state: dict) -> None:
        """Tell a human once that a cost limit holds work back."""
        ident = budgets.question_id(state)
        if ident in self._asked:
            return
        self._asked.add(ident)
        name = "This month" if state["scope"] == "month" else state["flow_name"]
        await bus.publish("global", {"kind": "budget.reached", "id": ident})
        if state["scope"] == "run":
            await bus.publish(f"flow:{state['id']}", {"kind": "budget.reached", "id": ident})
        notify_soon("approval.pending", f"{name}: the cost limit is used up",
                    {"message": f"${state['spent']:.2f} of ${state['limit']:.2f} spent. "
                                f"Allow ${state['step']:.2f} more?",
                     "scope": state["scope"], "subject": state["id"]}, link_for("budget", ident),
                    channels=await notify_rules.decision_channels(
                        flow_run_id=state["id"] if state["scope"] == "run" else None),
                    app_link=f"{settings.base_url}/#/" + (
                        f"runs/{state['id']}" if state["scope"] == "run" else "home"),
                    buttons=[{"label": f"Allow ${state['step']:.2f} more", "decision": "yes"}] + (
                        [{"label": "Stop the run", "decision": "no"}]
                        if state["scope"] == "run" else []))

    async def _flow_of(self, db, turn: Turn) -> tuple[str, str] | None:
        """(root flow run, the node's flow run) of a flow node's turn; None for a chat."""
        if not turn.node_run_id:
            return None
        known = self._roots.get(turn.node_run_id)
        if known:
            return known
        node = await db.get(NodeRun, turn.node_run_id)
        run = await db.get(FlowRun, node.flow_run_id) if node else None
        if run is None:
            return None
        own, seen = run.id, {run.id}
        while run.parent_run_id and run.parent_run_id not in seen:
            parent = await db.get(FlowRun, run.parent_run_id)
            if parent is None:
                break
            run = parent
            seen.add(run.id)
        if len(self._roots) > 5000:
            self._roots.clear()
        self._roots[turn.node_run_id] = (run.id, own)
        return run.id, own

    def _blocker(self, limits: Limits, session_id: str, agent: Agent | None,
                 flow: tuple[str, str] | None) -> str:
        """Why a queued turn cannot start right now ("" = it can).

        The agent's own limit is for its chats only: in a flow run the flow limits
        decide, so nodes that share an agent run side by side like any others.
        """
        if len(self._active_sessions) >= limits.max_agents:
            slots = ("the only agent slot is" if limits.max_agents == 1
                     else f"all {limits.max_agents} agent slots are")
            return f"{slots} in use (total limit)"
        if session_id in self._active_sessions:
            return "the previous turn of this chat is still running"
        if flow:
            busy = sum(root == flow[0] for root, _ in self._flow_turns.values())
            if limits.max_agents_per_flow and busy >= limits.max_agents_per_flow:
                who = "1 agent of this flow run is" if busy == 1 else \
                    f"{busy} agents of this flow run are"
                return (f"{who} already working "
                        f"(limit per flow: {limits.max_agents_per_flow})")
        elif agent and self._active_agents.get(agent.id, 0) >= max(1, agent.concurrency_limit):
            return "this agent is working in another chat"
        if agent and agent.runner_id:
            from .runners.hub import hub
            conn = hub.get(agent.runner_id)        # offline: claim it, the turn says why
            if conn is not None:
                used = len(set(conn.inflight) | {
                    turn for turn, machine in self._machine_turns.items()
                    if machine == agent.runner_id})
                if used >= conn.max_concurrency:
                    return (f"machine {conn.name} is busy ({used}/{conn.max_concurrency}, "
                            "its worker's --max-concurrency)")
        return ""

    async def waiting_reason(self, db, turn: Turn) -> str:
        """Why a queued turn has not started yet ("" = it is about to)."""
        if turn.status != "queued" or turn.id in self._active_sessions.values():
            return ""
        session = await db.get(ChatSession, turn.session_id)
        if session is None:
            return ""
        agent = await db.get(Agent, session.agent_id)
        flow = await self._flow_of(db, turn)
        reason = self._blocker(await get_limits(db), session.id, agent, flow)
        if not reason and (state := await budgets.blocker(db, flow[0] if flow else None)):
            reason = budgets.reason(state)
        # The awaits above hand the dispatch loop a chance to claim this very
        # turn. A claimed turn is running, not waiting — yet its own session
        # now sits in `_active_sessions`, which would read as "the previous
        # turn of this chat is still running". The guard at the top went
        # stale, so check once more (synchronously, right before answering)
        # whether the turn was claimed in the meantime.
        return "" if turn.id in self._active_sessions.values() else reason

    # ------------------------------------------------------------------ execution
    async def _run_job(self, job_id: str, turn_id: str,
                       session_id: str, agent_id: str) -> None:
        status, error = "failed", ""
        interrupted = False
        try:
            status, error = await self._execute_turn(turn_id)
        except _AppStopping:
            interrupted = True
        except asyncio.CancelledError:
            # A cancellation is NOT necessarily an application shutdown. This task is
            # cancelled when the app stops (`runner.stop()`), but a CancelledError can
            # also reach us from a child future we cancelled ourselves (the readers of
            # a timed-out turn) or from anything else that cancelled us. The old code
            # blamed "application shutdown" every time and left the CLI running, so a
            # live agent looked dead in the UI while it kept working.
            interrupted = self._stopping
            status = "cancelled"
            error = ("interrupted (the turn was cancelled inside the app — see the "
                     "server log; the engine process was stopped)")
            if not interrupted:
                with contextlib.suppress(Exception):
                    await self._stop_work(turn_id)     # the engine must die with the turn
                log.warning("turn %s was cancelled without a shutdown — stopping its engine",
                            turn_id, exc_info=True)
            raise
        except Exception as exc:
            log.exception("turn %s failed to execute", turn_id)
            status, error = "failed", f"{type(exc).__name__}: {clean_text(str(exc), 2000)}"
            # An exception in the middle of a turn (a database error while storing an
            # event, a bug in a parser) used to leave the CLI running to completion:
            # invisible work, a transcript that stops mid-sentence.
            with contextlib.suppress(Exception):
                await self._stop_work(turn_id)
        finally:
            # Going down: the turn goes on after the start, unless a human stopped it.
            interrupted = interrupted and turn_id not in self._cancel
            if self._stopping:
                with contextlib.suppress(Exception):
                    await self._halt(turn_id)
            if interrupted:
                status, error = "queued", ""
            self._active_sessions.pop(session_id, None)
            if self._flow_turns.pop(turn_id, None) is None:
                self._active_agents[agent_id] = max(0, self._active_agents[agent_id] - 1)
            self._machine_turns.pop(turn_id, None)
            self._cancel.discard(turn_id)
            self._over_budget.pop(turn_id, None)
            self._procs.pop(turn_id, None)
            self._remotes.pop(turn_id, None)
            if copies := self._agent_copies.pop(turn_id, None):
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(agent_files.release, copies)
            with contextlib.suppress(Exception):
                async with session_scope() as s:
                    job = await s.get(Job, job_id)
                    turn = await s.get(Turn, turn_id) if interrupted else None
                    if job and turn is not None and turn.status not in TERMINAL:
                        await self._back_to_queue(s, job, turn)
                        job.pid = None
                        log.info("turn %s goes on after the next start", turn_id)
                    elif job:
                        job.state = "done"
                        job.error = clean_text(error, 2000) if error else ""
                        job.pid = None
                    if status in TERMINAL:
                        # The exception may have hit before the status was saved — never leave
                        # the turn in "queued", it would never be picked up again.
                        turn = await s.get(Turn, turn_id)
                        if turn is not None and turn.status not in TERMINAL:
                            turn.status = status
                            turn.error = clean_text(error or "", 2000)
                            turn.finished_at = utcnow()
                            if turn.started_at is None:
                                turn.started_at = utcnow()
            if status in TERMINAL:
                with contextlib.suppress(Exception):
                    await bus.publish(f"turn:{turn_id}", {
                        "kind": "status", "turn_id": turn_id, "status": status,
                        "error": error})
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
            # Cut off by a restart earlier: its events stay and the work goes on.
            last_seq = await s.scalar(sa.select(sa.func.max(RunEvent.seq)).where(
                RunEvent.turn_id == turn_id)) or 0
            resumed = bool((turn.output or {}).get("interrupted")) and last_seq > 0
            handed_before = (turn.output or {}).get("handover") or {}
            begin = (turn.output or {}).get("begin")
            # A flow node pinned the agent definition it was queued with; the
            # turn executes that snapshot, so an edit landing after queueing
            # cannot leak in. Chat turns (no pin) follow the live agent.
            execution_agent, pinned_version_id = agent, None
            if turn.agent_version_id:
                execution_agent, pinned_version_id = await versions.agent_execution(
                    s, agent, turn.agent_version_id)
            env_resolution = await resolve_agent_env(s, execution_agent.id)
            agent_snapshot = _snapshot(agent) if pinned_version_id is None else _snapshot(execution_agent)
            session_snapshot = _snapshot(session)
            user_prompt = (RESUME_NOTE if resumed else "") + turn.prompt
            seq = turn.seq
            turn_schema = turn.output_schema
            prices = (await budgets.get_budgets(s)).prices
            # The agent's own prompts as this turn was queued: [[KEY]] bound.
            agent_snapshot.update(turn.role_prompts or {})

        flow = self._flow_turns.get(turn_id)
        if flow:                       # the run view shows the node as queued until now
            with contextlib.suppress(Exception):
                await bus.publish(f"flow:{flow[1]}",
                                  {"kind": "node.turn_started", "turn_id": turn_id})

        # A flow node may pin its own effort on the turn ("" = the CLI default, a
        # level pins it) — it wins over the agent's; NULL follows the agent.
        if turn.effort is not None:
            agent_snapshot["effort"] = turn.effort

        # --- remote machine: all the work happens on the worker ---
        if agent_snapshot.get("runner_id"):
            return await self._execute_remote(
                turn_id, agent_snapshot, session_snapshot, user_prompt, seq,
                turn_schema, env_resolution, engine_name=agent_snapshot["engine"],
                last_seq=last_seq, resumed=resumed)

        engine = get_engine(agent_snapshot["engine"])
        cwd, worktree_path, wt_error = await self._resolve_cwd(
            session_snapshot, agent_snapshot, turn_id)
        if cwd is None:
            await self._finalize(turn_id, "failed", wt_error)
            return "failed", wt_error

        # Attachments land in the workspace now that it exists (a worktree
        # included) — one hint line per file, appended to what the engine sees.
        user_prompt = await deliver_attachments(turn_id, cwd, user_prompt)
        async with session_scope() as db:
            row = await db.get(Turn, turn_id)
            row.working_dir = cwd              # file links of the answer point here
            agent_row = await db.get(Agent, agent_snapshot["id"])
            step_files = await run_files.turn_items(db, row, agent_row)
            refs = agent_files.agent_refs(agent_row)
            moved_from = (row.output or {}).get("moved_from")
        if moved_from:
            user_prompt = user_prompt.rstrip() + "\n\n" + chat_worktrees.moved_note(cwd, moved_from)
        # The files of the flow and of the run (already named in the prompt) …
        flow_names, missing = await asyncio.to_thread(run_files.copy_in, step_files, cwd)
        if missing:
            user_prompt = user_prompt.rstrip() + "\n\n" + "\n".join(missing)
        # … and the agent's own, which last as long as the turn (`_run_job` removes them).
        attached, undelivered, copies = await asyncio.to_thread(agent_files.deliver, refs, cwd)
        self._agent_copies[turn_id] = copies
        attached = attachment_hints(attached)
        if attached or undelivered:
            user_prompt = user_prompt.rstrip() + "\n\n" + "\n".join(attached + undelivered)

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

        # Conversation branches: resume the CLI session of THIS turn's branch;
        # for the main branch of a pre-branch chat, the session-level id.
        async with session_scope() as _bs:
            _bt = await _bs.get(Turn, turn_id)
            turn_branch_id = (_bt.branch_id or "main") if _bt else "main"
            _brow = await _bs.get(ChatBranch,
                                  (session_snapshot["id"], turn_branch_id))
            branch_session_ref = _brow.engine_session_id if _brow else None
            if branch_session_ref is None and turn_branch_id == "main":
                branch_session_ref = session_snapshot.get("engine_session_id")
            # A forked branch with caps["fork"] copies the parent CLI session on
            # its FIRST turn; after that it owns its own id and resumes normally.
            fork_ref = branches.fork_ref_of(_brow)
            if fork_ref and getattr(engine, "caps", {}).get("fork"):
                branch_session_ref = fork_ref
                opts["fork"] = True

        # Last before the engine starts: from here on a change is the agent's (or the user's).
        if worktree_path and not begin:
            begin = await worktrees.resolve_ref(worktree_path, "HEAD")
            async with session_scope() as s:       # its changes are counted from here, also
                row = await s.get(Turn, turn_id)   # when a restart comes in between
                row.output = {**(row.output or {}), "begin": begin}
        watch = await handover.start(session_scope, turn_id, cwd)
        if watch:
            opts["keep_out_of"] = watch.root

        request = TurnRequest(
            turn_id=turn_id,
            prompt=compose_prompt(agent_snapshot["system_prompt"],
                                  agent_snapshot["skill_prompt"], user_prompt),
            user_prompt=user_prompt,
            cwd=cwd,
            model=agent_snapshot["model"] or None,
            permission_preset=agent_snapshot["permission_preset"],
            session_ref=branch_session_ref,
            new_session_id=None,
            max_turns=_max_turns(agent_snapshot.get("max_turns")),
            max_budget_usd=agent_snapshot["max_budget_usd"],
            effort=agent_snapshot.get("effort") or "",
            output_schema=schema,
            engine_opts=opts,
            allow_dangerous=settings.allow_yolo,
            extra_env=env_resolution.values,
        )
        argv = engine.build_command(request)

        log_path = settings.logs_dir / f"{turn_id}.jsonl"
        sink = EventSink(turn_id, last_seq)
        warnings: list[str] = []
        # A leftover of an earlier attempt must not pass for this run's answer.
        if opts.get("last_message_path"):
            with contextlib.suppress(OSError):
                Path(opts["last_message_path"]).unlink(missing_ok=True)

        if agent_snapshot["permission_preset"] == "autonomous" and not settings.allow_yolo:
            warnings.append("\"No limits\" is not allowed (Settings → Risky options) — limited permissions used instead.")

        await bus.publish(f"turn:{turn_id}", {
            "kind": "started", "turn_id": turn_id,
            "command": shell_preview(argv[1:] if len(argv) > 1 else argv),
            "cwd": cwd, "engine": engine.name, "seq": seq,
            "env_keys": env_resolution.keys})

        if resumed:
            await sink.add(_resumed_event())
        if attached or flow_names:     # shown in the transcript of the turn
            names = [line.removeprefix("[attachment] ")
                     for line in attached + attachment_hints([(n, "") for n in flow_names])]
            await sink.add(NormalizedEvent(
                "info", {"message": "Attached files: " + ", ".join(names),
                         "attached": names}, "internal"))
        if env_resolution.problem:
            await sink.add(NormalizedEvent(
                "info", {"message": env_resolution.problem, "level": "warning"}, "internal"))
        for note in undelivered:
            await sink.add(NormalizedEvent(
                "info", {"message": note.strip("[]"), "level": "warning"}, "internal"))

        started = time.monotonic()
        timeout = agent_snapshot["turn_timeout_s"] or settings.default_turn_timeout_s
        exit_code: int | None = None
        timed_out = False

        with open(log_path, "a", encoding="utf-8") as log_file:
            while True:
                state = ParserState()
                stderr_tail: list[str] = []
                argv = engine.build_command(request)
                env = {**engine.build_env(request), "SYQENZA_TURN_ID": turn_id}
                log_file.write(json.dumps({"ts": utcnow().isoformat(), "cmd": argv}) + "\n")
                try:
                    exit_code, timed_out = await self._run_cli(
                        turn_id, session_snapshot["id"], engine, request, argv, env,
                        timeout, sink, state, stderr_tail, log_file,
                        branch=turn_branch_id, prices=prices)
                except _SpawnError as exc:
                    message, reason = exc.args
                    await self._finalize(turn_id, "failed", message)
                    return "failed", reason
                except asyncio.CancelledError:
                    if self._stopping and watch:
                        await self._keep_handover(turn_id, watch, handed_before)
                    raise
                if exit_code not in (0, None) and not timed_out and turn_id not in self._cancel \
                        and turn_id not in self._over_budget:
                    # The stop signal may have reached the engine before it reached us.
                    if exit_code < 0 or exit_code > 128:
                        await asyncio.sleep(1)
                    if self._stopping:
                        if watch:
                            await self._keep_handover(turn_id, watch, handed_before)
                        raise _AppStopping

                # A stop that was too early (or a CLI that cleaned up old transcripts)
                # leaves us with an id nothing can resume — every later turn of the
                # chat would fail the same way. Nothing ran, so start afresh.
                if not (exit_code not in (0, None) and not timed_out and not state.text
                        and turn_id not in self._cancel
                        and lost_session(request.session_ref, [state.error, *stderr_tail])):
                    break
                await self._forget_engine_session(session_snapshot["id"],
                                                  request.session_ref,
                                                  turn_branch_id)
                await sink.add(NormalizedEvent(
                    "info", {"message": LOST_SESSION_NOTE, "level": "warning"}, "internal"))
                request = replace(request, session_ref=None)

        cancelled = turn_id in self._cancel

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
        elif turn_id in self._over_budget:
            status = "failed"
            error = (f"stopped at the cost limit of this agent: ${self._over_budget[turn_id]:.2f} "
                     f"spent, ${request.max_budget_usd:.2f} allowed for one answer")

        # --- diff and wrap-up ---
        diff_path = None
        diff_stat = ""
        if worktree_path:
            with contextlib.suppress(Exception):
                diff_stat = await worktrees.diff_stat(worktree_path, begin or "HEAD")
                patch = await worktrees.diff_patch(worktree_path, begin or "HEAD")
                if patch.strip():
                    diff_path = settings.artifacts_dir / f"{turn_id}.patch"
                    diff_path.write_text(patch, encoding="utf-8")
                    diff_path = str(diff_path)

        handed = handover.together(handed_before, await handover.finish(session_scope, watch)) \
            if watch else {}
        await self._finalize(
            turn_id, status, error,
            exit_code=exit_code, cost=state.cost_usd, tokens_in=state.tokens_in,
            tokens_out=state.tokens_out, engine_session_id=state.session_id,
            result_text=state.text, output={"structured": state.structured_output,
                                            "duration_s": round(duration, 2),
                                            "warnings": state.warnings,
                                            "env_keys": env_resolution.keys,
                                            "env_sources": env_resolution.sources,
                                            "stderr_tail": stderr_tail[-20:],
                                            **({"handover": handed} if handed else {})},
            diff_stat=diff_stat, diff_patch_path=diff_path, log_path=str(log_path),
            worktree_path=worktree_path, engine_version=version)
        log.info("turn %s -> %s (%.1fs, exit=%s)", turn_id, status, duration, exit_code)
        return status, error

    async def _keep_handover(self, turn_id: str, watch, before: dict) -> None:
        """What the turn changed until the app stopped; after the start it is counted anew."""
        await self._halt(turn_id)
        with contextlib.suppress(Exception):
            report = await asyncio.wait_for(handover.finish(session_scope, watch), 15)
            async with session_scope() as s:
                turn = await s.get(Turn, turn_id)
                turn.output = {**(turn.output or {}),
                               "handover": handover.together(before, report)}

    async def _run_cli(self, turn_id: str, session_id: str, engine, request: TurnRequest,
                       argv: list[str], env: dict[str, str], timeout: float,
                       sink: EventSink, state: ParserState, stderr_tail: list[str],
                       log_file, branch: str | None = None,
                       prices: dict | None = None) -> tuple[int | None, bool]:
        """One run of the engine CLI: (exit code, timed out). Output goes to `sink`."""
        rollout_task: asyncio.Task | None = None
        rollout_stop = asyncio.Event()
        # Built before the spawn: what a resumed thread's rollout holds now is history.
        tail = RolloutTail(request.session_ref, new_thread=not request.session_ref,
                           home=env.get("CODEX_HOME")) if engine.name == "codex" else None
        exit_code: int | None = None
        timed_out = False
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=request.cwd, env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True)          # own process group = a clean ^C
        except FileNotFoundError:
            raise _SpawnError(f"Executable not found: {argv[0]}. "
                              f"Install the CLI or set the path in the agent options.",
                              "executable not found") from None
        except PermissionError as exc:
            raise _SpawnError(f"No permission to run: {exc}", str(exc)) from None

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
            async for line in iter_lines(proc.stderr):
                text = line.decode("utf-8", "replace")
                if text.strip():
                    stderr_tail.append(text[:500])
                    del stderr_tail[:-40]
                    log_file.write(json.dumps({"stderr": text[:2000]}) + "\n")

        async def read_stdout() -> None:
            nonlocal rollout_task
            remembered = False
            assert proc.stdout is not None
            async for line in iter_lines(proc.stdout):
                text = line.decode("utf-8", "replace")
                if not text.strip():
                    continue
                log_file.write(text[:20000] + "\n")
                events = engine.parse_line(text, state)
                # Claude Code watches its budget itself; for the others we do, as soon as
                # they say what they used. One that says it only at the end is done anyway.
                if request.max_budget_usd and not state.saw_result \
                        and turn_id not in self._over_budget:
                    cost, _ = budgets.cost_of(engine.name, prices or {}, state.cost_usd,
                                              state.tokens_in, state.tokens_out)
                    if cost > request.max_budget_usd:
                        self._over_budget[turn_id] = cost
                        self._interrupt_process(proc)
                if state.session_id and not remembered:
                    remembered = True
                    await self._remember_engine_session(session_id,
                                                        state.session_id,
                                                        branch)
                if tail is None:
                    for event in events:
                        await sink.add(event)
                    continue
                tail.attach(state.session_id)
                await tail.forward(events, sink.add)
                if state.session_id and rollout_task is None:
                    rollout_task = asyncio.create_task(tail_rollout_reasoning(
                        state.session_id, sink.add, rollout_stop, state.warnings, tail))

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
            # `await` on a cancelled future raises CancelledError — a BaseException,
            # so the old `suppress(Exception)` never caught it. The turn then left
            # this function as "cancelled / interrupted (application shutdown)"
            # instead of the "timeout" it actually was.
            await _drain(readers)
        finally:
            rollout_stop.set()
            if rollout_task is not None:
                await _drain(rollout_task, cancel=False)
            await sink.flush()
        return exit_code, timed_out

    async def _remember_engine_session(self, session_id: str, ref: str,
                                       branch: str | None = None) -> None:
        """Keep the CLI's conversation id as soon as it is known.

        Waiting for the end of the turn lost it whenever the turn did not get there
        (the app stopped, an error on the way), and the next message started a new
        conversation instead of continuing this one. With a branch, the id
        belongs to that branch's own CLI session; the session-level field
        mirrors the main branch.
        """
        try:
            async with session_scope() as s:
                session = await s.get(ChatSession, session_id)
                if session is None:
                    return
                if branch and branch != "main":
                    row = await s.get(ChatBranch, (session_id, branch))
                    if row is not None:
                        if not row.engine_session_id:
                            row.engine_session_id = str(ref)[:120]
                        row.fork_from_engine_session_id = None
                    return
                if not session.engine_session_id:
                    session.engine_session_id = str(ref)[:120]
                row = await s.get(ChatBranch, (session_id, "main"))
                if row is not None and not row.engine_session_id:
                    row.engine_session_id = str(ref)[:120]
        except Exception:            # bookkeeping never costs a turn
            log.exception("could not store the engine session of chat %s", session_id)

    async def _forget_engine_session(self, session_id: str, ref: str,
                                     branch: str | None = None) -> None:
        try:
            async with session_scope() as s:
                session = await s.get(ChatSession, session_id)
                if branch and branch != "main":
                    row = await s.get(ChatBranch, (session_id, branch))
                    if row is not None and row.engine_session_id == ref:
                        row.engine_session_id = None
                    return
                if session is not None and session.engine_session_id == ref:
                    session.engine_session_id = None
                row = await s.get(ChatBranch, (session_id, "main"))
                if row is not None and row.engine_session_id == ref:
                    row.engine_session_id = None
        except Exception:            # bookkeeping never costs a turn
            log.exception("could not forget the engine session of chat %s", session_id)

    async def _execute_remote(self, turn_id: str, agent: dict, session: dict,
                              user_prompt: str, seq: int, turn_schema: dict | None,
                              env_resolution, engine_name: str, *, last_seq: int = 0,
                              resumed: bool = False) -> tuple[str, str]:
        """Dispatch a turn to a remote machine (`run-worker.sh` on the other computer)."""
        from .runners.hub import hub

        runner_id = agent["runner_id"]
        # Remembered so a cancellation/shutdown can tell THAT machine to stop:
        # there is no local process to signal for a remote turn.
        self._remotes[turn_id] = runner_id
        if not hub.is_online(runner_id) and await self._older_than_start(turn_id):
            # The app has just started: the machine needs a moment to connect again.
            await self._wait_online(runner_id, MACHINE_BACK_S)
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
        isolate = _wants_isolation(session, agent)

        opts = dict(agent.get("engine_opts") or {})
        async with session_scope() as s:
            _bt = await s.get(Turn, turn_id)
            turn_branch_id = (_bt.branch_id or "main") if _bt else "main"
            _brow = await s.get(ChatBranch, (session["id"], turn_branch_id))
            branch_session_ref = _brow.engine_session_id if _brow else None
            if branch_session_ref is None and turn_branch_id == "main":
                branch_session_ref = session.get("engine_session_id")
            fork_ref = branches.fork_ref_of(_brow)
            if fork_ref and branches.engine_can_fork(engine_name):
                branch_session_ref = fork_ref
                opts["fork"] = True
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
            "session_ref": branch_session_ref,
            "max_turns": _max_turns(agent.get("max_turns")),
            "max_budget_usd": agent.get("max_budget_usd"),
            "effort": agent.get("effort") or "",
            "output_schema": turn_schema if isinstance(turn_schema, dict) else
                             opts.get("output_schema"),
            "engine_opts": opts,
            "env": env_resolution.values,
            "timeout_s": agent.get("turn_timeout_s") or settings.default_turn_timeout_s,
            "approval_bridge": bridge_payload(turn_id) if agent.get("approval_bridge")
                               and engine_name == "claude" else None,
        }

        sink = EventSink(turn_id, last_seq)
        if resumed:
            await sink.add(_resumed_event())
            sink.start = sink.seq                  # ours, not the machine's
        await bus.publish(f"turn:{turn_id}", {
            "kind": "started", "turn_id": turn_id, "engine": engine_name,
            "command": f"[zdalnie] {engine_name}", "cwd": workdir or project_root,
            "seq": seq, "env_keys": env_resolution.keys, "runner_id": runner_id})

        if env_resolution.problem:
            await sink.add(NormalizedEvent(
                "info", {"message": env_resolution.problem, "level": "warning"}, "internal"))
        async with session_scope() as s:
            row = await s.get(Turn, turn_id)
            definition = await s.get(Agent, agent["id"]) if agent.get("id") else None
            skipped = (agent_files.agent_refs(definition)
                       or await run_files.turn_items(s, row, definition))
        if skipped:
            await sink.add(NormalizedEvent(
                "info", {"message": "Attached files are not sent to remote machines — "
                                    "this agent runs without them.",
                         "level": "warning"}, "internal"))

        async def on_event(event: dict) -> None:
            # The worker sends the same normalized events as the local parser.
            content = event.get("payload") or {}
            if event.get("type") == "session.init" and content.get("session_id"):
                await self._remember_engine_session(session["id"],
                                                    content["session_id"],
                                                    turn_branch_id)
            await sink.add(NormalizedEvent(type=event.get("type", "message"),
                                           payload=content,
                                           raw_type=event.get("raw_type")))

        async def stopped() -> tuple[str, str]:
            await sink.flush()
            await self._finalize(turn_id, "cancelled", "cancelled by the user")
            return "cancelled", "cancelled by the user"

        # "Stop" pressed before the job left this machine: there is nothing to tell
        # the worker yet, so do not send it the job at all. No `await` may come
        # between this check and the dispatch.
        if turn_id in self._cancel:
            return await stopped()

        timeout = float(payload["timeout_s"]) + 60
        started = time.monotonic()
        try:
            result = await self._dispatch_with_retry(runner_id, payload, on_event, timeout, sink)
            ref = payload["session_ref"]
            if (result.get("status") == "failed" and not result.get("text")
                    and turn_id not in self._cancel
                    and lost_session(ref, [result.get("error"),
                                           *(result.get("stderr_tail") or [])])):
                await self._forget_engine_session(session["id"], ref,
                                                  turn_branch_id)
                await sink.add(NormalizedEvent(
                    "info", {"message": LOST_SESSION_NOTE, "level": "warning"}, "internal"))
                payload["session_ref"] = None
                result = await self._dispatch_with_retry(
                    runner_id, payload, on_event, timeout, sink)
        except TimeoutError:
            await sink.flush()
            await self._finalize(turn_id, "timeout", "the remote machine did not answer in time")
            return "timeout", "timeout"
        except Exception as exc:  # offline, busy, dropped connection
            if turn_id in self._cancel:
                return await stopped()
            await sink.flush()
            if self._stopping:                     # we closed the link ourselves
                raise _AppStopping from exc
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
            cost=float(result.get("cost_usd") or 0.0),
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
            if self._stopping or sink.seq > getattr(sink, "start", 0) \
                    or "disconnect" not in str(exc).lower():
                raise
            if not await self._wait_online(runner_id, self.RETRY_WAIT_S):
                raise
            if payload.get("turn_id") in self._cancel:
                raise                                  # stopped while we were waiting
            log.info("machine %s came back — retrying the dispatch", runner_id)
            await bus.publish(f"turn:{payload.get('turn_id')}", {
                "kind": "info", "turn_id": payload.get("turn_id"),
                "payload": {"message": "the machine came back — retrying the dispatch", "level": "warning"}})
            return await hub.dispatch(runner_id, payload, on_event, timeout)

    async def _older_than_start(self, turn_id: str) -> bool:
        """Was the turn already there when this app started, a moment ago?"""
        started = self._started_at
        if started is None or utcnow() - started > timedelta(seconds=MACHINE_BACK_S):
            return False
        async with session_scope() as s:
            turn = await s.get(Turn, turn_id)
            return bool(turn and turn.created_at and _naive(turn.created_at) < started)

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
        """Working directory of the turn — the shared project directory, or a worktree when asked."""
        isolate = _wants_isolation(session, agent)
        base = (session.get("working_dir") or agent.get("working_dir") or "").strip()
        if not base:
            async with session_scope() as s:
                from .models import Project
                project = await s.get(Project, session.get("project_id")) \
                    if session.get("project_id") else None
                base = project.root_path if project else ""
        if not base and settings.global_workdir:
            # Global agent/session without a project: the deployment-wide
            # default (Settings → Folders, SYQENZA_GLOBAL_WORKDIR) is its working directory.
            base = settings.global_workdir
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
            log.info("turn %s: working in %s (shared directory — isolation is off)",
                     turn_id, base_path)
            return str(base_path), None, ""
        try:
            wt = await chat_worktrees.continue_from(session_scope, turn_id, str(base_path)) \
                or await worktrees.create_worktree(str(base_path), turn_id)
            moved_from = getattr(wt, "moved_from", "")
            async with session_scope() as s:
                turn = await s.get(Turn, turn_id)
                if turn is not None:
                    turn.worktree_path = wt.path
                    turn.worktree_branch = wt.branch
                    turn.output = dict(turn.output or {}) | {
                        "base_root": wt.repo_root,
                        **({"moved_from": moved_from} if moved_from else {})}
            return wt.path, wt.path, ""
        except chat_worktrees.WorkNotSaved as exc:
            return None, None, str(exc)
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
            turn.error = clean_text(error or "", 8000)
            for key, value in fields.items():
                # The caller says `cost`; the column is `cost_usd` (the old
                # hasattr guard silently dropped every turn's cost).
                attr = "cost_usd" if key == "cost" else key
                if value is not None and hasattr(turn, attr):
                    # Result text, structured output and stderr tails land in JSON
                    # columns — the same U+0000 that broke `run_events` breaks these.
                    if key == "output" and (turn.output or {}).get("base_root"):
                        # Recorded with the worktree; merging a chat or a run
                        # without a project has nothing else to go by.
                        value = {**value, "base_root": turn.output["base_root"]}
                    setattr(turn, attr, clean(value))
            session = await s.get(ChatSession, turn.session_id)
            agent = await s.get(Agent, session.agent_id) if session else None
            engine_name = agent.engine if agent else ""
            cost, estimated = budgets.cost_of(
                engine_name, (await budgets.get_budgets(s)).prices, float(fields.get("cost") or 0),
                turn.tokens_in, turn.tokens_out)
            turn.cost_usd = cost
            if estimated:
                turn.output = {**(turn.output or {}), "cost_estimated": True}
            if cost or turn.tokens_in or turn.tokens_out:
                await budgets.record(s, turn, engine_name, agent.id if agent else None,
                                     cost, estimated)
            if session:
                session.last_activity_at = utcnow()
                session.total_cost_usd = float(session.total_cost_usd or 0) + cost
                if fields.get("engine_session_id") and not session.engine_session_id:
                    session.engine_session_id = fields["engine_session_id"]
                if session.title in ("New chat", "") and turn.seq == 1:
                    session.title = (turn.prompt or "").strip().splitlines()[0][:60] or "Chat"
            node_run_id = turn.node_run_id
            if node_run_id:
                node_run = await s.get(NodeRun, node_run_id)
                # Only the turn the node is waiting for speaks for it: a "Retry" of
                # an older attempt (before a rerun) must not overwrite the node.
                if node_run and node_run.turn_id == turn_id:
                    # "held": the engine still has to merge the step's own copy or run
                    # its check, so an answer alone does not let the next steps start.
                    if status != "succeeded" or not (node_run.outputs or {}).get("held"):
                        node_run.status = ("succeeded" if status == "succeeded" else
                                           "failed" if status in ("failed", "timeout") else
                                           "cancelled")
                        node_run.finished_at = utcnow()
                    node_run.outputs = clean({
                        **(node_run.outputs or {}),       # keeps the prompt that was sent
                        "text": (turn.result_text or "")[:20000],
                        "structured": (turn.output or {}).get("structured"),
                    })
                    node_run.error = turn.error
            s.add(AuditLog(action=f"turn.{status}", entity="turn", entity_id=turn_id,
                           meta={"error": (error or "")[:300]}))
            # Search index in the same transaction: a finished turn is searchable
            # the moment its status lands (and a retry re-indexes automatically).
            from .services.search import index_turn
            await index_turn(s, turn)
            # Agent capabilities ride the same transaction: the review verdict
            # and the extractor's fields land with the turn (a retry redoes both).
            from .services.capabilities import finalize_capabilities
            notes = await finalize_capabilities(s, turn, session, agent)

        # …and only now, past the commit, the webhooks fire: a dead receiver
        # must never drag the turn's transaction along with it.
        for note in notes:
            try:
                channels, app_link = await notify_rules.told_about_answer(turn_id)
                notify_soon(note["kind"], note["title"], note["data"], app_link, channels=channels)
            except Exception as exc:  # noqa: BLE001 — a webhook is never fatal
                log.warning("notification %s failed: %s", note["kind"], exc)
        if not node_run_id:
            notify_rules.chat_answered(turn_id)


def _resumed_event() -> NormalizedEvent:
    return NormalizedEvent("info", {"message": "The app was restarted. The agent goes on from "
                                               "where it was cut off."}, "internal")


def _worker_gone(locked_by: str | None) -> bool:
    """Is the app that took the job certainly dead? Only for this computer; of another one
    only its heartbeat tells."""
    host, _, pid = (locked_by or "").rpartition(":")
    if host != socket.gethostname() or not pid.isdigit():
        return False
    if int(pid) == os.getpid():              # the number was given to us: we have just started
        return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    return False


def _snapshot(obj: Any) -> dict:
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}


def _naive(dt: datetime) -> datetime:
    """SQLite returns naive datetimes — we compare in UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _pid_matches(pid: int, marker: str) -> bool:
    """Does the PID still belong to our process? (protects against killing a foreign process)"""
    found = ""
    for what in ("cmdline", "environ"):        # the turn id is in its environment
        with contextlib.suppress(OSError):
            found += Path(f"/proc/{pid}/{what}").read_bytes().decode("utf-8", "replace")
    return marker in found


runner = Runner()
