"""Hub of remote machines (workers).

Model: **pull over WebSocket**, no open ports on the remote machine.
The worker connects to the orchestrator itself (also through NAT/firewall), authenticates
with a client secret, announces its capabilities (`hello`) and waits for jobs. The server
sends `job`, the worker streams `event`s back and finally `result`.

Security:
  * the secret is shown **once** when the machine is created; the database keeps only its
    hash (SHA-256 salted with the machine id);
  * comparison in constant time (`hmac.compare_digest`);
  * revocation invalidates the secret immediately (the connection is closed);
  * the worker has no privileges beyond executing the job it was given — it cannot
    assign work to others, read the database or call the orchestrator API.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

log = logging.getLogger("orchestrator.hub")


def new_secret() -> tuple[str, str, str]:
    """Returns (secret, hash, hint). Only the user ever sees the secret."""
    secret = "orch_" + secrets.token_urlsafe(32)
    return secret, hash_secret(secret), secret[:10]


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def verify_secret(secret: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_secret(secret), stored_hash or "")


@dataclass
class RunnerConn:
    runner_id: str
    ws: Any
    capabilities: dict = field(default_factory=dict)
    inflight: dict[str, asyncio.Future] = field(default_factory=dict)
    # Event callback per job id (`turn_id`) — with several jobs in flight the
    # events of each one must reach ITS sink, not the last one registered.
    handlers: dict[str, Callable[[dict], Awaitable[None]]] = field(default_factory=dict)
    connected_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def name(self) -> str:
        return self.capabilities.get("name") or self.runner_id

    @property
    def engines(self) -> list[str]:
        return [e.get("name", "?") for e in self.capabilities.get("engines", [])]

    @property
    def max_concurrency(self) -> int:
        return int(self.capabilities.get("max_concurrency") or 1)

    @property
    def busy(self) -> int:
        return len(self.inflight)


class RunnerHub:
    SLOT_POLL_S = 0.5        # how often a job waiting for a busy machine looks again

    def __init__(self) -> None:
        self._conns: dict[str, RunnerConn] = {}
        self._lock = asyncio.Lock()
        self._waiting: dict[str, bool] = {}   # job waiting for a free slot -> stopped?

    # ---------------------------------------------------------------- registration
    async def attach(self, conn: RunnerConn) -> None:
        async with self._lock:
            previous = self._conns.get(conn.runner_id)
            self._conns[conn.runner_id] = conn
        if previous is not None:
            log.info("runner %s reconnected — closing the old connection",
                     conn.runner_id)
            with_ = previous.inflight
            for future in with_.values():
                if not future.done():
                    future.set_exception(RuntimeError("connection replaced by a new one"))
            try:
                await previous.ws.close(code=4409)
            except Exception:  # noqa: BLE001 — the old socket may already be dead
                pass
        log.info("runner %s online (%s, engines: %s)", conn.runner_id, conn.name,
                 ", ".join(conn.engines) or "none")

    async def detach(self, conn: RunnerConn) -> None:
        async with self._lock:
            if self._conns.get(conn.runner_id) is conn:
                self._conns.pop(conn.runner_id, None)
        for future in list(conn.inflight.values()):
            if not future.done():
                future.set_exception(RuntimeError("the machine disconnected during the turn"))
        conn.inflight.clear()
        log.info("runner %s offline", conn.runner_id)

    def get(self, runner_id: str) -> RunnerConn | None:
        return self._conns.get(runner_id)

    def is_online(self, runner_id: str) -> bool:
        return runner_id in self._conns

    def online_ids(self) -> list[str]:
        return list(self._conns)

    def snapshot(self) -> dict[str, dict]:
        return {
            rid: {"capabilities": conn.capabilities, "busy": conn.busy,
                  "connected_at": conn.connected_at.isoformat()}
            for rid, conn in self._conns.items()
        }

    def abort_waiting(self, job_id: str) -> bool:
        """Drop jobs still waiting for their machine (a "Stop"); `job_id` may be a prefix."""
        found = [key for key in self._waiting if key.startswith(job_id)]
        for key in found:
            self._waiting[key] = True
        return bool(found)

    async def cancel(self, runner_id: str, turn_id: str) -> bool:
        """Tell a worker to stop a job it is running **now**.

        The worker knows the `cancel` frame (it kills the process group), but until
        now the server never sent one: cancelling a remote turn only changed a row
        in our database while the agent on the other machine worked to the end —
        and its result went nowhere.
        """
        if self.abort_waiting(turn_id):
            return True
        conn = self._conns.get(runner_id)
        if conn is None:
            return False
        try:
            await conn.ws.send_json({"type": "cancel", "payload": {"turn_id": turn_id}})
            return True
        except Exception:  # noqa: BLE001 — a dead socket is not an error worth raising
            log.warning("could not send cancel for turn %s to %s", turn_id, runner_id)
            return False

    # --------------------------------------------------------------- execution
    async def dispatch(self, runner_id: str, payload: dict,
                       on_event: Callable[[dict], Awaitable[None]],
                       timeout: float) -> dict:
        """Sends the job and waits for `result`, forwarding events to `on_event`.

        A machine with no free slot is waited for, not refused: the job goes out
        as soon as one frees up (`cancel` ends the wait). `timeout` counts from
        the moment the job is sent.
        """
        conn = self._conns.get(runner_id)
        if conn is None:
            raise RuntimeError("the machine is offline — start run-worker.sh on it")
        turn_id = payload["turn_id"]
        if conn.busy >= conn.max_concurrency:
            self._waiting[turn_id] = False
            try:
                while conn.busy >= conn.max_concurrency:
                    await asyncio.sleep(self.SLOT_POLL_S)
                    if self._waiting[turn_id]:
                        raise RuntimeError("stopped while waiting for the machine")
                    conn = self._conns.get(runner_id)
                    if conn is None:
                        raise RuntimeError("the machine disconnected while the job "
                                           "waited for a free slot")
            finally:
                self._waiting.pop(turn_id, None)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        conn.inflight[turn_id] = future
        conn.handlers[turn_id] = on_event
        conn.on_event = on_event  # type: ignore[attr-defined]  # fallback for old routing
        try:
            await conn.ws.send_json({"type": "job", "payload": payload})
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            conn.inflight.pop(turn_id, None)
            conn.handlers.pop(turn_id, None)


hub = RunnerHub()
