"""WebSocket: stream of turn events, flow state and global notifications.

Rule: REST returns data, WS only notifies. A connection can be replayed —
the client passes `since=<seq>` and receives the missing events from the database,
so a page refresh never loses a chunk of the transcript.
"""
import asyncio
import contextlib
import hmac

import sqlalchemy as sa
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..config import settings
from ..db import SessionLocal
from ..engines.base import THINKING_TICK
from ..models import RunEvent, Turn, utcnow
from ..realtime import bus

router = APIRouter()


def _authorized(ws: WebSocket) -> bool:
    if not settings.auth_token:
        return True
    token = ws.query_params.get("token") or ws.headers.get("x-app-token", "")
    return hmac.compare_digest(token, settings.auth_token)


async def _pump(ws: WebSocket, topic: str, initial: dict | None = None) -> None:
    await ws.accept()
    if initial:
        await ws.send_json(initial)
    async with bus.subscribe(topic) as queue:
        # One persistent task owns ws.receive(): it unblocks the moment the server
        # shuts the socket down, so shutdown notices a dead/absent client instantly.
        # Racing it against the queue means the pump no longer depends on ws.send()
        # (the ping every 25 s) to discover that the client is gone.
        receiver = asyncio.create_task(ws.receive())
        try:
            while True:
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait(
                    {getter, receiver}, timeout=25, return_when=asyncio.FIRST_COMPLETED)
                if receiver in done:
                    with contextlib.suppress(Exception):
                        receiver.result()
                    getter.cancel()
                    return
                if getter in done:
                    await ws.send_json(getter.result())
                else:
                    getter.cancel()
                    await ws.send_json({"kind": "ping"})   # keep-alive for proxies
        except (WebSocketDisconnect, RuntimeError):
            return
        finally:
            receiver.cancel()


@router.websocket("/ws/turns/{turn_id}")
async def ws_turn(ws: WebSocket, turn_id: str) -> None:
    if not _authorized(ws):
        await ws.close(code=4401)
        return
    since = int(ws.query_params.get("since") or 0)
    events: list[dict] = []
    status = None
    async with SessionLocal() as session:
        rows = (await session.execute(
            sa.select(RunEvent).where(RunEvent.turn_id == turn_id, RunEvent.seq > since,
                                       RunEvent.raw_type != THINKING_TICK)
            .order_by(RunEvent.seq))).scalars().all()
        events = [{"kind": "event", "turn_id": turn_id, "seq": r.seq, "type": r.type,
                   "payload": r.payload, "ts": r.ts.isoformat()} for r in rows]
        turn = await session.get(Turn, turn_id)
        status = turn.status if turn else None
    await _pump(ws, f"turn:{turn_id}",
                {"kind": "replay", "turn_id": turn_id, "events": events, "status": status})


@router.websocket("/ws/flows/{flow_run_id}")
async def ws_flow(ws: WebSocket, flow_run_id: str) -> None:
    if not _authorized(ws):
        await ws.close(code=4401)
        return
    await _pump(ws, f"flow:{flow_run_id}", {"kind": "hello", "flow_run_id": flow_run_id})


@router.websocket("/ws/plan-runs/{plan_run_id}")
async def ws_plan_run(ws: WebSocket, plan_run_id: str) -> None:
    """Live progress of a plan: step started / step finished / plan finished.

    Same rule as everywhere else — the socket only *notifies*, the page re-reads
    `GET /api/plan-runs/{id}` when a message arrives.
    """
    if not _authorized(ws):
        await ws.close(code=4401)
        return
    await _pump(ws, f"plan:{plan_run_id}", {"kind": "hello", "plan_run_id": plan_run_id})


@router.websocket("/ws/global")
async def ws_global(ws: WebSocket) -> None:
    if not _authorized(ws):
        await ws.close(code=4401)
        return
    await _pump(ws, "global", {"kind": "hello"})


# --------------------------------------------------------------------------- #
#  Remote worker (client-server): the machine connects to us, we dispatch turns
# --------------------------------------------------------------------------- #
@router.websocket("/ws/runner")
async def ws_runner(ws: WebSocket) -> None:
    """Channel for `run-worker.sh`. Authenticated with a client secret in the query string."""
    from ..models import Runner
    from ..runners.hub import RunnerConn, hub, verify_secret

    runner_id = ws.query_params.get("id") or ""
    secret = ws.query_params.get("secret") or ""
    if not runner_id or not secret:
        await ws.close(code=4401)
        return

    async with SessionLocal() as session:
        runner_row = await session.get(Runner, runner_id)
        if runner_row is None or runner_row.revoked_at is not None:
            await ws.close(code=4403)
            return
        if not verify_secret(secret, runner_row.secret_hash):
            await ws.close(code=4401)
            return
        runner_row.status = "online"
        runner_row.last_seen = utcnow()
        await session.commit()

    await ws.accept()
    conn = RunnerConn(runner_id=runner_id, ws=ws)
    await hub.attach(conn)
    try:
        while True:
            message = await ws.receive_json()
            kind = message.get("type")
            if kind == "hello":
                conn.capabilities = message.get("payload") or {}
                async with SessionLocal() as session:
                    row = await session.get(Runner, runner_id)
                    if row is not None:
                        row.capabilities = conn.capabilities
                        row.host = str(conn.capabilities.get("host", ""))[:200]
                        row.max_concurrency = conn.max_concurrency
                        row.last_seen = utcnow()
                        await session.commit()
                await bus.publish("global", {"kind": "runner.online", "runner_id": runner_id,
                                             "name": conn.name})
            elif kind == "event":
                payload = message.get("payload") or {}
                # The batch carries the job id: route it to THAT job's callback
                # (several jobs may be in flight on one machine).
                callback = conn.handlers.get(payload.get("turn_id", "")) \
                    or getattr(conn, "on_event", None)
                if callback:
                    for event in payload.get("events", []):
                        await callback(event)
            elif kind == "result":
                payload = message.get("payload") or {}
                future = conn.inflight.get(payload.get("turn_id", ""))
                if future and not future.done():
                    future.set_result(payload)
            elif kind in ("heartbeat", "pong"):
                async with SessionLocal() as session:
                    row = await session.get(Runner, runner_id)
                    if row is not None:
                        row.last_seen = utcnow()
                        row.status = "online"
                        await session.commit()
                await ws.send_json({"type": "pong"})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await hub.detach(conn)
        async with SessionLocal() as session:
            row = await session.get(Runner, runner_id)
            if row is not None and row.status == "online":
                row.status = "offline"
                row.last_seen = utcnow()
                await session.commit()
        with contextlib.suppress(Exception):
            await bus.publish("global", {"kind": "runner.offline", "runner_id": runner_id})
