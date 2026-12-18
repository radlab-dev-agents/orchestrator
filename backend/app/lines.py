"""Line reading from a stream with **no size limit**.

`asyncio.StreamReader.readline()` stops at the stream limit (64 KiB by default;
the worker had raised it to 16 MiB): a single stream-json line longer than that —
a big tool result, a base64 image, a long reasoning item — makes it raise
`ValueError: Separator is found, but chunk is longer than limit`. On the server
the local runner had no guard at all, so the whole turn died; on the worker the
guard only caught the error above the cap and dropped the line (the turn lost
its events).

Reading in fixed chunks and splitting on newlines has no such limit — a line
may be as long as memory allows. Both the runner (local engines) and the worker
(remote engines) read their process streams through `iter_lines`.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

CHUNK = 64 * 1024


async def iter_lines(reader: asyncio.StreamReader) -> AsyncIterator[bytes]:
    """Yields the lines of `reader`, however long they are.

    Lines come without their trailing newline; a final line without a trailing
    newline is yielded as well; EOF ends the iteration.
    """
    carry = b""
    while True:
        chunk = await reader.read(CHUNK)
        if not chunk:
            break
        carry += chunk
        parts = carry.split(b"\n")
        carry = parts.pop()
        for line in parts:
            yield line
    if carry:
        yield carry
