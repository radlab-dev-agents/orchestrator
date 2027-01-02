"""Reasoning effort: the agent field, its argv in both engines, and the node override.

Three questions, one place:

* `agents.effort` — a level the API accepts ("" = the CLI decides), an unknown one
  dropped instead of refused (a backup from a newer installation may carry a level
  this build does not know);
* the engines — Claude gets `--effort <level>` (plus the env variable, so a build
  without the flag still honours the level), Codex `-c model_reasoning_effort=…`
  placed before `resume`;
* the flow editor — a node starts out following the agent's level
  (`"__agent__"`) and may pin its own; the graph round-trips through
  `_graph()` with the pinned value, and the run view shows what the node ran with;
* the run itself — a node's pin lands on its Turn (`turns.effort`, NULL = follow
  the agent) and the runner puts that on the request, locally and on the remote
  payload, ahead of the agent's level.
"""
from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import realtime
from app import runner as runner_mod
from app.api.routes import AgentIn
from app.api.routes.flows import _graph
from app.db import Base
from app.engines.base import EFFORT_LEVELS, TurnRequest
from app.engines.claude import ClaudeEngine
from app.engines.codex import CodexEngine
from app.flows.engine import turn_effort
from app.models import Agent, ChatSession, Turn
from app.services import capabilities as caps_mod


def _req(**kwargs) -> TurnRequest:
    base = {"turn_id": "t1", "prompt": "task", "user_prompt": "task", "cwd": "/tmp"}
    base.update(kwargs)
    return TurnRequest(**base)


# --- the field on the agent --------------------------------------------------
def test_agent_effort_defaults_to_the_cli():
    assert AgentIn(name="Plain").effort == ""
    assert AgentIn(name="Planner", effort="high").effort == "high"


def test_agent_effort_is_case_and_space_tolerant():
    assert AgentIn(name="Planner", effort=" High ").effort == "high"


def test_agent_effort_drops_an_unknown_level():
    # a level this build does not know must not become a flag the CLI rejects
    assert AgentIn(name="Planner", effort="ultra").effort == ""


def test_agent_effort_accepts_every_documented_level():
    for level in EFFORT_LEVELS:
        assert AgentIn(name="Planner", effort=level).effort == level


# --- Claude ------------------------------------------------------------------
def test_claude_passes_the_effort_flag():
    argv = ClaudeEngine().build_command(_req(effort="xhigh"))
    assert "--effort" in argv and argv[argv.index("--effort") + 1] == "xhigh"
    # the env variable carries the same level for a CLI build without the flag
    assert ClaudeEngine().build_env(_req(effort="xhigh"))["CLAUDE_CODE_EFFORT_LEVEL"] == "xhigh"


def test_claude_without_effort_says_nothing(monkeypatch):
    # the host environment may carry the variable (a Claude Code session sets
    # it); with no effort picked the engine must not invent one, but a value
    # inherited from the host is not the engine's own doing
    monkeypatch.delenv("CLAUDE_CODE_EFFORT_LEVEL", raising=False)
    argv = ClaudeEngine().build_command(_req())
    assert "--effort" not in argv
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in ClaudeEngine().build_env(_req())


def test_the_chosen_level_beats_an_env_set_and_the_host(monkeypatch):
    # Claude Code lets the variable override `--effort`
    monkeypatch.setenv("CLAUDE_CODE_EFFORT_LEVEL", "max")
    from_env_set = {"CLAUDE_CODE_EFFORT_LEVEL": "low"}
    env = ClaudeEngine().build_env(_req(effort="high", extra_env=from_env_set))
    assert env["CLAUDE_CODE_EFFORT_LEVEL"] == "high"
    # "CLI default" leaves the CLI's own configuration alone
    env = ClaudeEngine().build_env(_req(extra_env=from_env_set))
    assert env["CLAUDE_CODE_EFFORT_LEVEL"] == "low"


# --- Codex -------------------------------------------------------------------
def test_codex_passes_the_effort_as_a_config_override():
    argv = CodexEngine().build_command(_req(effort="medium", session_ref="thr-9"))
    assert "-c" in argv and "model_reasoning_effort=medium" in argv
    # a global `-c` must stay BEFORE the word `resume`
    override = argv.index("model_reasoning_effort=medium")
    assert argv[override - 1] == "-c"
    assert override < argv.index("resume")


def test_codex_without_effort_has_no_override():
    argv = CodexEngine().build_command(_req())
    assert not any("model_reasoning_effort" in part for part in argv)


# --- the flow node override --------------------------------------------------
def _nodes():
    return [
        {"key": "plan", "kind": "agent", "label": "Plan"},
        {"key": "code", "kind": "agent", "label": "Code", "effort": "high"},
        {"key": "gate", "kind": "approval", "message": "ok?"},
        {"key": "cli", "kind": "agent", "label": "CLI", "effort": ""},
    ]


def test_graph_keeps_the_pinned_effort():
    graph = _graph(_nodes(), [])
    by_key = {n["key"]: n for n in graph["nodes"]}
    # pinned on the node …
    assert by_key["code"]["effort"] == "high"
    # … and pinned to the CLI default (an explicit "", not "absent")
    assert by_key["cli"]["effort"] == ""
    # a node that never set one stores nothing — the editor treats absent as inherit
    assert "effort" not in by_key["plan"]
    # other kinds are left alone
    assert "effort" not in by_key["gate"]


def test_graph_drops_a_broken_effort_value():
    graph = _graph([{"key": "x", "kind": "agent", "effort": {"level": "high"}}], [])
    assert "effort" not in graph["nodes"][0]


def test_a_node_level_is_normalised_or_dropped():
    graph = _graph([{"key": "x", "kind": "agent", "effort": " High "},
                    {"key": "y", "kind": "agent", "effort": "ultra"}], [])
    assert graph["nodes"][0]["effort"] == "high"
    assert "effort" not in graph["nodes"][1]
    # a graph stored before the cleaning: the unknown level pins nothing
    assert turn_effort({"effort": "ultra"}) is None


# --- the pin reaches the turn ------------------------------------------------
def test_turn_effort_follows_the_agent_unless_pinned():
    # absent (a node written before the dropdown existed) and the explicit
    # "from the agent" marker both mean: the turn says nothing, the agent decides
    assert turn_effort({"key": "a", "kind": "agent"}) is None
    assert turn_effort({"effort": "__agent__"}) is None
    # a level pins it on the node …
    assert turn_effort({"effort": "high"}) == "high"
    # … and "" pins the CLI default over the agent's level
    assert turn_effort({"effort": ""}) == ""
    # anything the editor could not have written is ignored
    assert turn_effort({"effort": {"level": "high"}}) is None


# --- the runner honours the pin ----------------------------------------------
# The pin travels on the Turn (`turns.effort`, NULL = follow the agent). The
# runner must put it on the request ahead of the agent's level — on the local
# path (a TurnRequest) and on the remote payload (the agent snapshot it sends).
class FakeEngine:
    """A stand-in engine: it remembers the request and exits with success."""

    name = "demo"

    def __init__(self, captured: list) -> None:
        self.captured = captured

    def build_command(self, req):
        self.captured.append(req)
        return [sys.executable, "-c", ""]          # starts and exits at once

    def build_env(self, req):
        return dict(os.environ)

    def parse_line(self, line, state):
        return []


@pytest.fixture()
def turn_env(tmp_path, monkeypatch):
    """A database, a fake engine and a runner — `_execute_turn` runs for real."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'effort.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    asyncio.run(prepare())

    monkeypatch.setattr(runner_mod, "session_scope", scope)
    # attachments are delivered through the capabilities module's own scope
    monkeypatch.setattr(caps_mod, "session_scope", scope)
    monkeypatch.setattr(realtime.bus, "publish", _async_none)
    # `Settings` is a frozen dataclass and `logs_dir` a property — a proxy keeps
    # everything else (timeouts, flush interval) as the real settings has it.
    monkeypatch.setattr(runner_mod, "settings", _Settings(tmp_path))

    captured: list = []
    instance = runner_mod.Runner()
    monkeypatch.setattr(runner_mod, "get_engine", lambda name: FakeEngine(captured))
    monkeypatch.setattr(runner_mod, "engine_version", _async_none_result("0.0.0"))

    async def fake_cwd(session, agent, turn_id):
        return "/tmp", None, ""

    monkeypatch.setattr(instance, "_resolve_cwd", fake_cwd)

    async def make_turn(effort: str | None = None, runner_id: str = "") -> str:
        async with scope() as session:
            agent = Agent(name="A", slug="a", engine="demo", effort="high",
                          runner_id=runner_id)
            session.add(agent)
            await session.flush()
            chat = ChatSession(agent_id=agent.id)
            session.add(chat)
            await session.flush()
            turn = Turn(session_id=chat.id, seq=1, prompt="task",
                        status="queued", effort=effort)
            session.add(turn)
            await session.flush()
            return turn.id

    yield factory, instance, make_turn, captured
    asyncio.run(engine.dispose())


async def _async_none(*args, **kwargs) -> None:
    return None


class _Settings:
    """The real settings with one directory moved into `tmp_path`."""

    def __init__(self, logs_dir):
        # the dataclass is frozen and `logs_dir` a derived property, so the proxy
        # answers everything else through the real settings object
        self._inner = runner_mod.settings
        self.logs_dir = logs_dir

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _async_none_result(value):
    async def _fn(*args, **kwargs):
        return value
    return _fn


def test_the_turn_pin_wins_over_the_agent_local(turn_env):
    _, runner, make_turn, captured = turn_env

    async def scenario():
        turn_id = await make_turn(effort="low")
        return await runner._execute_turn(turn_id)

    # one event loop for the whole scenario: the pooled aiosqlite connection
    # belongs to the loop that first opened it
    status, error = asyncio.run(scenario())
    assert status == "succeeded", error
    assert captured[0].effort == "low", "the pin on the turn must reach the CLI"


def test_an_unpinned_turn_runs_the_agent_level(turn_env):
    _, runner, make_turn, captured = turn_env

    async def scenario():
        turn_id = await make_turn(effort=None)   # a chat turn — no pin at all
        return await runner._execute_turn(turn_id)

    asyncio.run(scenario())
    assert captured[0].effort == "high", "without a pin the agent's level decides"


def test_an_empty_pin_pins_the_cli_default(turn_env):
    _, runner, make_turn, captured = turn_env

    async def scenario():
        turn_id = await make_turn(effort="")
        return await runner._execute_turn(turn_id)

    asyncio.run(scenario())
    assert captured[0].effort == "", '"" pins the CLI default over the agent level'


def test_the_remote_payload_carries_the_pin(turn_env, monkeypatch):
    _, runner, make_turn, _ = turn_env
    sent: list[dict] = []

    async def capture_remote(turn_id, agent, session, user_prompt, seq, turn_schema,
                             env_resolution, engine_name: str, **_):
        sent.append(agent)
        return "succeeded", ""

    monkeypatch.setattr(runner, "_execute_remote", capture_remote)

    async def scenario():
        turn_id = await make_turn(effort="medium", runner_id="r1")
        return await runner._execute_turn(turn_id)

    asyncio.run(scenario())
    assert sent[0]["effort"] == "medium"


# --- the flow engine writes the pin on the turn ------------------------------
def test_the_flow_node_pin_lands_on_the_turn(tmp_path, monkeypatch):
    """Each node's turn carries the node's pin — or nothing when it follows its agent."""
    from app.flows import engine as engine_mod
    from app.flows.engine import FlowSupervisor
    from app.models import FlowRun, NodeRun

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'flow.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    asyncio.run(prepare())
    monkeypatch.setattr(engine_mod, "session_scope", scope)
    monkeypatch.setattr(realtime.bus, "publish", _async_none)

    pins = {"inherit": "__agent__", "pinned": "low", "absent": None, "cli-default": ""}

    class QueueRunner:
        """The queue: remembers the effort each node's turn was created with."""

        def __init__(self):
            self.by_node: dict[str, str | None] = {}

        async def enqueue_turn(self, turn_id: str, priority: int = 100) -> str:
            async with scope() as s:          # committed: the engine waits on this
                turn = await s.get(Turn, turn_id)
                chat = await s.get(ChatSession, turn.session_id)
                # the flow engine titles each node's session "flow <id> / <node key>"
                node_key = chat.title.rsplit(" / ", 1)[-1]
                self.by_node[node_key] = turn.effort
                turn.status = "succeeded"
            return turn_id

    async def scenario() -> dict[str, str | None]:
        queue = QueueRunner()
        monkeypatch.setattr(runner_mod, "runner", queue)
        supervisor = FlowSupervisor()
        nodes: list[dict] = []
        async with scope() as s:               # committed: the engine reads them
            agent = Agent(name="A", slug="a", engine="demo", effort="high")
            s.add(agent)
            await s.flush()
            flow_run = FlowRun(flow_id="x", status="running", context={})
            s.add(flow_run)
            await s.flush()
            for key, pin in pins.items():
                node_run = NodeRun(flow_run_id=flow_run.id, node_key=key,
                                   kind="agent", status="pending")
                s.add(node_run)
                await s.flush()
                node = {"key": key, "kind": "agent", "agent_id": agent.id,
                        "prompt": "go", "_flow_run_id": flow_run.id,
                        "_node_run_id": node_run.id, "_context": {}}
                if pin is not None:
                    node["effort"] = pin
                nodes.append(node)
        for node in nodes:
            await supervisor._run_agent_node(dict(node))
        return queue.by_node

    turns = asyncio.run(scenario())
    asyncio.run(engine.dispose())
    assert turns == {
        "inherit": None,        # "from the agent" — the turn says nothing
        "pinned": "low",        # the level rides on the turn
        "absent": None,         # written before the dropdown existed
        "cli-default": "",      # pins the CLI default over the agent's level
    }
