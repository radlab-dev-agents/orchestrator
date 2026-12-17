"""In-process event bus (pub/sub) plus a bridge to WebSockets.

The interface is deliberately minimal: `publish(topic, message)`. When API and workers
eventually need to run as separate processes, the implementation is swapped for Redis
pub/sub without touching the rest of the code.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def publish(self, topic: str, message: dict[str, Any]) -> None:
        message.setdefault("ts", datetime.now(UTC).isoformat())
        for queue in list(self._subs.get(topic, ())):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:      # a slow client must not block the agent
                pass
        if topic != "global":
            for queue in list(self._subs.get("global", ())):
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait({**message, "topic": topic})

    @contextlib.asynccontextmanager
    async def subscribe(self, topic: str, maxsize: int = 2000):
        queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        async with self._lock:
            self._subs[topic].add(queue)
        try:
            yield queue
        finally:
            async with self._lock:
                self._subs[topic].discard(queue)

    def subscriber_count(self, topic: str) -> int:
        return len(self._subs.get(topic, ()))


bus = EventBus()
