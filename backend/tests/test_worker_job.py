"""A job on a remote machine runs with the same environment as a local turn."""
from __future__ import annotations

import asyncio
import os
import sys
from types import SimpleNamespace

from app.engines.base import NormalizedEvent
from test_worker_flusher import load_worker


def test_the_engine_environment_reaches_the_remote_cli(tmp_path):
    worker_mod = load_worker()
    args = SimpleNamespace(path_map=[], name="box", keep_worktrees=False)
    worker = worker_mod.Worker(ws=None, args=args)
    command = f'{sys.executable} -c "import os; print(os.environ[\'SYQENZA_TURN_ID\'])"'

    async def scenario():
        await worker.run_job({
            "turn_id": "turn-123", "engine": "custom", "prompt": "p",
            "cwd": str(tmp_path), "isolate": False, "engine_opts": {"command": command}})
        frames = []
        while not worker._outbox.empty():
            frames.append(worker._outbox.get_nowait())
        return next(f["payload"] for f in frames if f["type"] == "result")

    result = asyncio.run(scenario())
    assert result["status"] == "succeeded", result["error"]
    # only `engine.build_env` sets it — the bare `compose_env` did not
    assert result["text"].strip() == "turn-123"


def test_the_session_id_is_sent_while_the_turn_still_runs(tmp_path, monkeypatch):
    """The server keeps it to continue the conversation — a link that drops
    before the first full batch of events must not take it along."""
    worker_mod = load_worker()
    release = tmp_path / "release"
    script = ("import pathlib, sys, time\n"
              "print('init', flush=True)\n"
              f"while not pathlib.Path({str(release)!r}).exists(): time.sleep(0.05)\n")

    class Engine:
        name = "fake"

        def build_command(self, request):
            return [sys.executable, "-c", script]

        def build_env(self, request):
            return dict(os.environ)

        def parse_line(self, line, state):
            state.session_id = "conv-1"
            return [NormalizedEvent("session.init", {"session_id": "conv-1"})]

    monkeypatch.setattr(worker_mod, "get_engine", lambda _name: Engine())
    args = SimpleNamespace(path_map=[], name="box", keep_worktrees=False)
    worker = worker_mod.Worker(ws=None, args=args)

    async def scenario():
        job = asyncio.create_task(worker.run_job({
            "turn_id": "turn-7", "engine": "fake", "prompt": "p",
            "cwd": str(tmp_path), "isolate": False}))
        try:
            frame = await asyncio.wait_for(worker._outbox.get(), timeout=20)
            return frame, job.done()
        finally:
            release.touch()
            await job

    frame, finished = asyncio.run(scenario())
    assert not finished
    assert frame["type"] == "event"
    assert [e["type"] for e in frame["payload"]["events"]] == ["session.init"]
