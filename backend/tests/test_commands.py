"""Predefined commands: graph round-trip, resolution and local/remote execution."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes.flows import _graph
from app.flows.engine import resolve_script, run_script
from app.flows.templates import TemplateRenderError, build_context


def command_def(**kwargs) -> SimpleNamespace:
    base = {"name": "Run tests", "command": "python -m pytest -q",
            "timeout_s": 300, "runner_id": None}
    base.update(kwargs)
    return SimpleNamespace(**base)


# --- the stored graph --------------------------------------------------------
def test_graph_keeps_command_id():
    """A script node pointing at a library command must survive save/load."""
    graph = _graph(
        [{"key": "test", "kind": "script", "label": "Tests",
          "command": "python -m pytest -q", "command_id": "cmd-1"}], [])
    node = graph["nodes"][0]
    assert node["command_id"] == "cmd-1"
    assert node["command"] == "python -m pytest -q"
    assert graph["edges"] == []


def test_graph_without_command_id_is_null():
    graph = _graph([{"key": "test", "kind": "script", "command": "ls"}], [])
    assert graph["nodes"][0]["command_id"] is None


# --- the node coordinates ----------------------------------------------------
def test_graph_keeps_the_arranged_layout():
    """The layout the user dragged out has to survive save/load, not collapse
    back into one row per level."""
    graph = _graph([
        {"key": "a", "position": {"x": 60, "y": 40}},
        {"key": "b", "position": {"x": 420, "y": 210}},
    ], [])
    assert [n["position"] for n in graph["nodes"]] == [
        {"x": 60, "y": 40}, {"x": 420, "y": 210}]


def test_graph_accepts_flat_coordinates():
    graph = _graph([{"key": "a", "x": 120, "y": 300}], [])
    assert graph["nodes"][0]["position"] == {"x": 120, "y": 300}


def test_graph_position_defaults_to_the_origin():
    graph = _graph([{"key": "a"}, {"key": "b", "position": None}], [])
    assert [n["position"] for n in graph["nodes"]] == [{"x": 0, "y": 0}] * 2


def test_graph_keeps_the_whole_node_definition():
    """Every field the inspector edits has to come back from save/load — `note`
    (the text of a Note node) and `join` (the behaviour with several inputs, which
    the engine reads) used to be dropped silently."""
    graph = _graph([
        {"key": "a", "kind": "note", "note": "context for humans"},
        {"key": "b", "kind": "agent", "join": "any"},
    ], [])
    assert [n["note"] for n in graph["nodes"]] == ["context for humans", ""]
    assert [n["join"] for n in graph["nodes"]] == ["all", "any"]


# --- resolution: definition vs inline ---------------------------------------
def test_definition_wins_over_inline_text():
    """Text, timeout AND machine come from the definition — never from the node."""
    node = {"command": "old inline text", "timeout_s": 5}
    definition = command_def(command="python -m pytest -q", timeout_s=60,
                             runner_id="runner-7")
    command, timeout_s, runner_id = resolve_script(node, definition, {})
    assert command == "python -m pytest -q"
    assert timeout_s == 60.0
    assert runner_id == "runner-7"


def test_inline_command_runs_locally():
    node = {"command": "  git status --short  ", "timeout_s": 42}
    command, timeout_s, runner_id = resolve_script(node, None, {})
    assert command == "git status --short"        # stripped, exactly as written
    assert timeout_s == 42.0
    assert runner_id is None                      # NULL = this machine


def test_empty_command_is_rejected():
    with pytest.raises(ValueError, match="no command"):
        resolve_script({"command": "   "}, None, {})
    with pytest.raises(ValueError, match="no command"):
        resolve_script({}, command_def(command=""), {})


def test_definition_templates_receive_flow_inputs():
    ctx = build_context({"pattern": "billing"}, {}, {"id": "r1"})
    command, _, _ = resolve_script(
        {}, command_def(command="pytest -k {{ inputs.pattern }}"), ctx)
    assert command == "pytest -k billing"


def test_definition_template_syntax_error_fails_loudly():
    ctx = build_context({}, {}, {})
    with pytest.raises(TemplateRenderError):
        resolve_script({}, command_def(command="{{ inputs.pattern "), ctx)


# --- execution: the same shape locally and remotely --------------------------
def test_run_script_local_success(tmp_path):
    result = asyncio.run(run_script("echo hello", cwd=str(tmp_path), timeout_s=10))
    assert result["status"] == "succeeded"
    assert result["exit_code"] == 0
    assert "hello" in result["text"]


def test_run_script_local_failure_carries_exit_code(tmp_path):
    result = asyncio.run(run_script("exit 3", cwd=str(tmp_path), timeout_s=10))
    assert result["status"] == "failed"
    assert result["exit_code"] == 3
    assert "3" in result["error"]


def test_run_script_local_timeout(tmp_path):
    result = asyncio.run(run_script("sleep 5", cwd=str(tmp_path), timeout_s=0.2))
    assert result["status"] == "failed"
    assert result["error"] == "script timeout"


class FakeHub:
    def __init__(self, online: bool = True, result: dict | None = None,
                 error: str | None = None, version: str = "1.1") -> None:
        self.online = online
        self.result = result or {"status": "succeeded", "text": "remote output",
                                 "exit_code": 0, "runner_name": "workstation"}
        self.error = error
        self.version = version
        self.calls: list[tuple[str, dict]] = []

    def get(self, runner_id: str):
        if not self.online:
            return None
        return SimpleNamespace(capabilities={"version": self.version})

    async def dispatch(self, runner_id, payload, on_event, timeout):
        self.calls.append((runner_id, payload))
        if self.error:
            raise RuntimeError(self.error)
        return self.result


def test_run_script_remote_dispatches_a_script_job(monkeypatch, tmp_path):
    hub = FakeHub()
    monkeypatch.setattr("app.runners.hub.hub", hub)
    result = asyncio.run(run_script("make test", cwd="/srv/repo/.worktrees/x",
                                    timeout_s=60, runner_id="r1",
                                    project_root="/srv/repo"))
    assert result["status"] == "succeeded"
    assert result["runner_name"] == "workstation"
    runner_id, payload = hub.calls[0]
    assert runner_id == "r1"
    assert payload["kind"] == "script"
    assert payload["command"] == "make test"
    assert payload["cwd"] == "/srv/repo/.worktrees/x"
    assert payload["project_root"] == "/srv/repo"
    assert payload["turn_id"].startswith("script-")   # the hub keys jobs by it


def test_run_script_remote_offline_machine_fails_clearly(monkeypatch):
    monkeypatch.setattr("app.runners.hub.hub", FakeHub(online=False))
    result = asyncio.run(run_script("make test", cwd="/tmp", timeout_s=60,
                                    runner_id="r1"))
    assert result["status"] == "failed"
    assert "run-worker.sh" in result["error"]
    assert "offline" in result["error"]


def test_run_script_remote_busy_or_dropped_link(monkeypatch):
    monkeypatch.setattr("app.runners.hub.hub",
                        FakeHub(error="the machine disconnected during the turn"))
    result = asyncio.run(run_script("make test", cwd="/tmp", timeout_s=60,
                                    runner_id="r1"))
    assert result["status"] == "failed"
    assert "disconnected" in result["error"]


def test_run_script_remote_old_worker_refused(monkeypatch):
    """A 1.0 worker only knows engine turns — say so instead of failing deep inside."""
    hub = FakeHub(version="1.0")
    monkeypatch.setattr("app.runners.hub.hub", hub)
    result = asyncio.run(run_script("make test", cwd="/tmp", timeout_s=60,
                                    runner_id="r1"))
    assert result["status"] == "failed"
    assert "too old" in result["error"]
    assert hub.calls == []


def test_supports_script_jobs_versions():
    from app.flows.engine import supports_script_jobs

    conn = lambda v: SimpleNamespace(capabilities={"version": v})  # noqa: E731
    assert supports_script_jobs(conn("1.1")) is True
    assert supports_script_jobs(conn("1.10")) is True
    assert supports_script_jobs(conn("2.0")) is True
    assert supports_script_jobs(conn("1.0")) is False
    assert supports_script_jobs(conn("")) is False
    assert supports_script_jobs(SimpleNamespace(capabilities={})) is False


def test_run_script_remote_maps_worker_result(monkeypatch):
    monkeypatch.setattr("app.runners.hub.hub", FakeHub(result={
        "status": "failed", "text": "boom", "exit_code": 2,
        "error": "exit code 2", "runner_name": "workstation"}))
    result = asyncio.run(run_script("make test", cwd="/tmp", timeout_s=60,
                                    runner_id="r1"))
    assert result["status"] == "failed"
    assert result["exit_code"] == 2
    assert result["text"] == "boom"


# --- the model: the `commands` table ----------------------------------------
def test_commands_table_schema():
    from app.models import CommandDef

    columns = {c.name for c in CommandDef.__table__.columns}
    assert {"id", "name", "description", "command", "timeout_s", "runner_id",
            "created_at", "updated_at"} <= columns
    runner_id = CommandDef.__table__.c.runner_id
    foreign = [fk.target_fullname for fk in runner_id.foreign_keys]
    assert foreign and foreign[0].startswith("runners."), foreign
    assert runner_id.nullable is True, "NULL must mean: runs on the local machine"
    assert CommandDef.__table__.c.timeout_s.default.arg == 900


# --- the hub: dispatch keys jobs by id and cleans up after itself ------------
class FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, message: dict) -> None:
        self.sent.append(message)


async def _wait_registered(conn, *turn_ids: str) -> None:
    """Yields to the loop until dispatch() has registered the job(s)."""
    for _ in range(200):
        if all(tid in conn.inflight for tid in turn_ids):
            return
        await asyncio.sleep(0)
    raise AssertionError(f"jobs were never registered: {turn_ids}")


def test_hub_dispatch_registers_the_job_and_cleans_up():
    from app.runners.hub import RunnerConn, RunnerHub

    async def scenario():
        hub = RunnerHub()
        conn = RunnerConn(runner_id="r1", ws=FakeWS())
        await hub.attach(conn)

        async def on_event(_event):
            return None

        dispatch = asyncio.create_task(hub.dispatch(
            "r1", {"turn_id": "t-1", "kind": "script", "command": "true"},
            on_event, timeout=5))
        await _wait_registered(conn, "t-1")
        assert conn.handlers["t-1"] is on_event
        conn.inflight["t-1"].set_result({"status": "succeeded", "text": "ok"})
        result = await dispatch
        assert result["status"] == "succeeded"
        assert conn.ws.sent[0]["type"] == "job"
        assert conn.inflight == {} and conn.handlers == {}, "must clean up after itself"

    asyncio.run(scenario())


def test_hub_keeps_a_callback_per_job_in_flight():
    """Two jobs on one machine: each keeps ITS OWN sink — the fix for events
    landing in the last-registered callback."""
    from app.runners.hub import RunnerConn, RunnerHub

    async def scenario():
        hub = RunnerHub()
        conn = RunnerConn(runner_id="r1", ws=FakeWS(),
                          capabilities={"max_concurrency": 2})
        await hub.attach(conn)

        async def sink_a(_event):
            return None

        async def sink_b(_event):
            return None

        first = asyncio.create_task(hub.dispatch(
            "r1", {"turn_id": "job-a", "command": "a"}, sink_a, timeout=5))
        await _wait_registered(conn, "job-a")
        second = asyncio.create_task(hub.dispatch(
            "r1", {"turn_id": "job-b", "command": "b"}, sink_b, timeout=5))
        await _wait_registered(conn, "job-b")
        assert conn.handlers == {"job-a": sink_a, "job-b": sink_b}
        conn.inflight["job-b"].set_result({"status": "succeeded"})
        conn.inflight["job-a"].set_result({"status": "succeeded"})
        await asyncio.gather(first, second)
        assert conn.handlers == {} and conn.inflight == {}

    asyncio.run(scenario())
