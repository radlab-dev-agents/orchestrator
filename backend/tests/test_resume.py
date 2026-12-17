"""Resuming a turn after the link to a remote machine dropped."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import runner as runner_mod  # noqa: E402
from app.runner import Runner  # noqa: E402


class FakeSink:
    def __init__(self, seq: int = 0) -> None:
        self.seq = seq


class FakeHub:
    """The first dispatch fails as if the worker vanished; the second one succeeds."""

    def __init__(self, error: str = "the machine disconnected during the turn",
                 online_after: int = 1) -> None:
        self.error = error
        self.online_after = online_after
        self.calls: list[str] = []
        self.checks = 0

    async def dispatch(self, runner_id, payload, on_event, timeout):
        self.calls.append(runner_id)
        if len(self.calls) == 1:
            raise RuntimeError(self.error)
        return {"status": "succeeded", "text": "done"}

    def is_online(self, runner_id: str) -> bool:
        self.checks += 1
        return self.checks >= self.online_after


@pytest.fixture()
def runner(monkeypatch):
    instance = Runner()
    published: list[tuple[str, dict]] = []

    async def fake_publish(topic, message):
        published.append((topic, message))

    from app import realtime
    monkeypatch.setattr(realtime.bus, "publish", fake_publish)
    instance.published = published
    return instance


def run(coro):
    return asyncio.run(coro)


def test_retries_once_when_worker_returns(monkeypatch, runner):
    hub = FakeHub(online_after=1)
    monkeypatch.setattr("app.runners.hub.hub", hub)
    monkeypatch.setattr(runner, "_wait_online", lambda rid, s: asyncio.sleep(0, result=True))

    result = run(runner._dispatch_with_retry("r1", {"turn_id": "t1"}, None, 5, FakeSink()))
    assert result["status"] == "succeeded"
    assert hub.calls == ["r1", "r1"], "the dispatch must be retried exactly once"
    assert any(msg.get("kind") == "info" for _, msg in runner.published)


def test_no_retry_when_worker_stays_offline(monkeypatch, runner):
    hub = FakeHub(online_after=99)
    monkeypatch.setattr("app.runners.hub.hub", hub)
    monkeypatch.setattr(runner, "_wait_online", lambda rid, s: asyncio.sleep(0, result=False))

    with pytest.raises(RuntimeError):
        run(runner._dispatch_with_retry("r1", {"turn_id": "t1"}, None, 5, FakeSink()))
    assert hub.calls == ["r1"]


def test_no_retry_when_events_already_arrived(monkeypatch, runner):
    hub = FakeHub(online_after=1)
    monkeypatch.setattr("app.runners.hub.hub", hub)
    monkeypatch.setattr(runner, "_wait_online", lambda rid, s: asyncio.sleep(0, result=True))

    with pytest.raises(RuntimeError):
        run(runner._dispatch_with_retry("r1", {"turn_id": "t1"}, None, 5, FakeSink(seq=7)))
    assert hub.calls == ["r1"], "once events arrived the work must not be duplicated"


def test_other_errors_are_not_retried(monkeypatch, runner):
    hub = FakeHub(error="the machine is offline — start run-worker.sh on it", online_after=1)
    monkeypatch.setattr("app.runners.hub.hub", hub)
    monkeypatch.setattr(runner, "_wait_online", lambda rid, s: asyncio.sleep(0, result=True))

    with pytest.raises(RuntimeError):
        run(runner._dispatch_with_retry("r1", {"turn_id": "t1"}, None, 5, FakeSink()))
    assert hub.calls == ["r1"]
