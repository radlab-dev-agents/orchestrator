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
  `_graph()` with the pinned value, and the run view shows what the node ran with.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import AgentIn
from app.api.routes.flows import _graph
from app.engines.base import EFFORT_LEVELS, TurnRequest
from app.engines.claude import ClaudeEngine
from app.engines.codex import CodexEngine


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


def test_claude_without_effort_says_nothing():
    argv = ClaudeEngine().build_command(_req())
    assert "--effort" not in argv
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in ClaudeEngine().build_env(_req())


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