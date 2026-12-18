"""Stream line reading: whatever the line length, it must survive whole."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.lines import iter_lines


async def _from_chunks(chunks: list[bytes]) -> list[bytes]:
    reader = asyncio.StreamReader()
    for chunk in chunks:
        reader.feed_data(chunk)
    reader.feed_eof()
    return [line async for line in iter_lines(reader)]


def test_short_lines_split_cleanly():
    got = asyncio.run(_from_chunks([b"alpha\nbeta\ngamma\n"]))
    assert got == [b"alpha", b"beta", b"gamma"]


def test_empty_stream_yields_nothing():
    assert asyncio.run(_from_chunks([])) == []


def test_final_line_without_a_newline_is_yielded():
    assert asyncio.run(_from_chunks([b"one\ntwo"])) == [b"one", b"two"]


def test_blank_lines_survive():
    assert asyncio.run(_from_chunks([b"a\n\nb\n"])) == [b"a", b"", b"b"]


def test_lines_split_across_chunk_boundaries():
    got = asyncio.run(_from_chunks([b"al", b"pha\nbe", b"ta\n\nlast"]))
    assert got == [b"alpha", b"beta", b"", b"last"]


def test_a_huge_line_survives_a_real_subprocess():
    """The regression: `readline()` raises `ValueError: Separator is found, but
    chunk is longer than limit` once a line passes the stream limit (64 KiB by
    default). A 1 MiB line must come through whole — `iter_lines` reads chunks,
    so the limit never applies."""
    size = 1024 * 1024

    async def scenario():
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", f"print('x' * {size})",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        lines = [line async for line in iter_lines(proc.stdout)]
        await proc.wait()
        return lines

    lines = asyncio.run(scenario())
    assert len(lines) == 1
    assert lines[0] == b"x" * size
