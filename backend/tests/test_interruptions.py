"""A turn that is interrupted must say the truth — and must really stop the work.

Three failures are covered here, all of them visible in the wild as a turn that
"stopped" in the UI while the agent kept editing files:

1. ``DataError: unsupported Unicode escape sequence`` — a tool result with ``U+0000``
   killed the INSERT into ``run_events`` and, with it, the whole turn;
2. a cancelled future re-raised ``CancelledError`` through ``suppress(Exception)``,
   so a *timeout* was reported as "interrupted (application shutdown)";
3. nothing stopped the CLI process (or the remote worker) when a turn's task was
   cancelled — the bookkeeping changed, the work did not.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import runner as runner_mod
from app.engines.base import NormalizedEvent
from app.runner import EventSink, Runner, _drain
from app.runners.hub import hub
from app.sanitize import clean, clean_text


# --------------------------------------------------------------------------- #
#  U+0000 / lone surrogates — what PostgreSQL refuses
# --------------------------------------------------------------------------- #
def test_nul_bytes_are_dropped_before_the_row_reaches_the_database():
    dirty = "['claude', 'codex']\nINFO: Application shutdown complete.\n\x00\x00end"
    assert "\x00" not in clean_text(dirty)
    assert clean_text(dirty).endswith("end")


def test_lone_surrogates_become_the_replacement_character():
    dirty = "broken \udcff byte"
    cleaned = clean_text(dirty)
    assert "\udcff" not in cleaned
    assert "\ufffd" in cleaned
    cleaned.encode("utf-8")        # must not raise


def test_clean_walks_nested_payloads():
    payload = {"text": "a\x00b", "nested": [{"out": "c\ud800d"}], "n": 3, "ok": True}
    cleaned = clean(payload)
    assert cleaned["text"] == "ab"
    assert cleaned["nested"][0]["out"].startswith("c")
    assert cleaned["n"] == 3 and cleaned["ok"] is True
    json.dumps(cleaned).encode("utf-8")            # JSONB needs exactly this


def test_clean_text_honours_the_limit():
    assert clean_text("x" * 50, 10) == "x" * 10


# --------------------------------------------------------------------------- #
#  EventSink: a transcript write never kills a turn
# --------------------------------------------------------------------------- #
class _FakeSession:
    def __init__(self, store: dict) -> None:
        self.store = store

    async def execute(self, _stmt, params=None):
        if self.store["fail"]:
            raise RuntimeError("DataError: unsupported Unicode escape sequence")
        self.store["rows"].extend(params or [])


def _fake_scope(store: dict):
    @contextlib.asynccontextmanager
    async def scope():
        yield _FakeSession(store)
    return scope()


def _sink_with_one_event(turn_id: str = "turn-1") -> EventSink:
    sink = EventSink(turn_id)
    sink._last_flush = -1e9            # force a flush on the next `add`
    return sink


def test_events_are_sanitized_on_the_way_in(monkeypatch):
    store = {"fail": False, "rows": []}
    monkeypatch.setattr(runner_mod, "session_scope", lambda: _fake_scope(store))
    sink = _sink_with_one_event()

    async def scenario():
        await sink.add(NormalizedEvent("tool.result", {"text": "out\x00put"}, "user/tool_result"))
        await sink.flush()

    asyncio.run(scenario())
    assert len(store["rows"]) == 1
    assert store["rows"][0]["payload"]["text"] == "output"


def test_a_failing_insert_does_not_raise_out_of_flush(monkeypatch):
    store = {"fail": True, "rows": []}
    monkeypatch.setattr(runner_mod, "session_scope", lambda: _fake_scope(store))
    sink = _sink_with_one_event()
    sink._buffer = [{"turn_id": "turn-1", "seq": 1, "ts": None, "type": "message",
                     "payload": {"text": "x"}, "raw_type": ""}]

    asyncio.run(sink.flush())          # the old code let DataError escape from here
    assert sink._buffer == []          # the batch is consumed, the turn goes on


# --------------------------------------------------------------------------- #
#  _drain: a child we cancelled must not look like our own cancellation
# --------------------------------------------------------------------------- #
def test_draining_a_cancelled_child_does_not_raise():
    async def scenario():
        task = asyncio.create_task(asyncio.sleep(30))
        task.cancel()
        await _drain(task)             # used to escape as CancelledError

    asyncio.run(scenario())


def test_draining_a_failed_child_does_not_raise():
    async def scenario():
        task = asyncio.create_task(_failing())
        await _drain(task, cancel=False)

    asyncio.run(scenario())


async def _failing() -> None:
    raise ValueError("parser exploded")


# --------------------------------------------------------------------------- #
#  Stopping the work, not only the bookkeeping
# --------------------------------------------------------------------------- #
def test_stop_work_kills_the_local_engine_process():
    async def scenario():
        proc = await asyncio.create_subprocess_exec(
            "sleep", "30", start_new_session=True,
            stdin=asyncio.subprocess.DEVNULL)
        r = Runner()
        r._procs["turn-1"] = proc
        await r._stop_work("turn-1")
        try:
            await asyncio.wait_for(proc.wait(), timeout=10)
        finally:
            if proc.returncode is None:      # pragma: no cover - diagnostic only
                proc.kill()
        return proc.returncode

    assert asyncio.run(scenario()) is not None     # it ended, and it was not left running


def test_stop_work_tells_the_remote_machine(monkeypatch):
    calls: list[tuple[str, str]] = []

    async def fake_cancel(runner_id: str, turn_id: str) -> bool:
        calls.append((runner_id, turn_id))
        return True

    monkeypatch.setattr(hub, "cancel", fake_cancel)

    async def scenario():
        r = Runner()
        r._remotes["turn-1"] = "runner-7"
        await r._stop_work("turn-1")

    asyncio.run(scenario())
    assert calls == [("runner-7", "turn-1")]


# --------------------------------------------------------------------------- #
#  The message the user sees
# --------------------------------------------------------------------------- #
def _interrupted_turn(monkeypatch, *, stopping: bool) -> list[dict]:
    published: list[dict] = []

    async def fake_publish(_topic, message):
        published.append(message)

    class _NullSession:
        async def get(self, *_args, **_kwargs):
            return None

    @contextlib.asynccontextmanager
    async def null_scope():
        yield _NullSession()

    async def cancelled(_turn_id):
        raise asyncio.CancelledError

    monkeypatch.setattr(runner_mod.bus, "publish", fake_publish)
    monkeypatch.setattr(runner_mod, "session_scope", null_scope)

    async def scenario():
        r = Runner()
        r._sem = asyncio.Semaphore(1)
        r._stopping = stopping
        monkeypatch.setattr(r, "_execute_turn", cancelled)
        with pytest.raises(asyncio.CancelledError):
            await r._run_job("job-1", "turn-1", "session-1", "agent-1")

    asyncio.run(scenario())
    return [m for m in published if m.get("kind") == "status"]


def test_a_real_shutdown_is_reported_as_a_shutdown(monkeypatch):
    status = _interrupted_turn(monkeypatch, stopping=True)
    assert status and "application shutdown" in status[0]["error"]


def test_any_other_cancellation_is_not_blamed_on_a_shutdown(monkeypatch):
    status = _interrupted_turn(monkeypatch, stopping=False)
    assert status
    assert "application shutdown" not in status[0]["error"]
    assert status[0]["status"] == "cancelled"
