"""The worker's outbox flusher must never swallow a `result` frame.

Regression: the flusher batched event messages, but when a non-event message
(`result`) appeared in the middle of a batch the whole message was re-emitted
as an empty event frame — the server never got the result and the turn hung
until timeout.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / "worker" / "worker.py"


def load_worker():
    if str(ROOT / "backend") not in sys.path:
        sys.path.insert(0, str(ROOT / "backend"))
    spec = importlib.util.spec_from_file_location("orch_worker", WORKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeWS:
    """Records the frames; `on_first_send` runs while the first frame is on the wire."""

    def __init__(self) -> None:
        self.worker = None
        self.sent: list[dict] = []
        self.on_first_send = None

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))
        if len(self.sent) == 1 and self.on_first_send is not None:
            await self.on_first_send()


def make_worker(module, ws):
    args = types.SimpleNamespace(path_map=[], name="test", keep_worktrees=False)
    return module.Worker(ws, args)


async def _run(body) -> list[dict]:
    """Runs one scenario against a fresh flusher and returns the wire frames."""
    module = load_worker()
    ws = FakeWS()
    worker = make_worker(module, ws)
    ws.worker = worker
    flusher = asyncio.create_task(worker.flusher())
    await asyncio.sleep(0.01)
    await body(worker, ws)
    await asyncio.sleep(0.3)
    flusher.cancel()
    return ws.sent


def run(body) -> list[dict]:
    return asyncio.run(_run(body))


def types_sent(frames: list[dict]) -> list[str]:
    return [frame["type"] for frame in frames]


def test_result_is_not_swallowed_by_the_batcher() -> None:
    """The job finishes while the flusher is busy — the result must still arrive."""
    async def body(worker, ws) -> None:
        async def during_first_send() -> None:
            # the race from the bug: the last batch and the result are
            # queued while the flusher is writing the previous frame.
            await asyncio.sleep(0.005)
            await worker.send("event", {"turn_id": "t1", "events": [{"type": "message"}]})
            await asyncio.sleep(0.001)          # the git diff takes a moment
            await worker.send("result", {"turn_id": "t1", "status": "succeeded"})

        ws.on_first_send = during_first_send
        await worker.send("event", {"turn_id": "t1", "events": [{"type": "delta"}] * 20})

    frames = run(body)
    assert "result" in types_sent(frames), f"the result frame was dropped: {types_sent(frames)}"
    last = frames[-1]
    assert last["type"] == "result" and last["payload"]["status"] == "succeeded"


def test_events_are_still_batched() -> None:
    """The batching itself must keep working: small batches merge into one frame."""
    async def body(worker, ws) -> None:
        for _ in range(2):
            await worker.send("event", {"turn_id": "t1", "events": [{"type": "delta"}] * 10})

    frames = run(body)
    events = [f for f in frames if f["type"] == "event"]
    assert len(events) == 1
    assert len(events[0]["payload"]["events"]) == 20


def test_result_never_overtakes_pending_events() -> None:
    async def body(worker, ws) -> None:
        await worker.send("event", {"turn_id": "t1", "events": [{"type": "delta"}]})
        await worker.send("result", {"turn_id": "t1", "status": "failed"})

    frames = run(body)
    assert types_sent(frames) == ["event", "result"]


def test_large_backlog_keeps_every_event() -> None:
    """More events than one 50-event frame: nothing may be lost between frames."""
    async def body(worker, ws) -> None:
        for _ in range(12):
            await worker.send("event", {"turn_id": "t1", "events": [{"type": "delta"}] * 9})

    frames = run(body)
    total = sum(len(f["payload"]["events"]) for f in frames if f["type"] == "event")
    assert total == 108, f"events lost: {total}/108"