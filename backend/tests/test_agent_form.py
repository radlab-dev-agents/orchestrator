"""Tests for the working directory picker, the turn limit and the "thinking" blocks."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import AgentIn, browse_dirs  # noqa: E402
from app.engines.base import ParserState, TurnRequest  # noqa: E402
from app.engines.claude import ClaudeEngine  # noqa: E402
from app.engines.demo import DemoEngine  # noqa: E402


# --- directory browser ------------------------------------------------------
def test_browse_lists_only_directories(tmp_path):
    (tmp_path / "project").mkdir()
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    (tmp_path / ".hidden").mkdir()
    data = __import__("asyncio").run(browse_dirs(path=str(tmp_path)))
    names = [e["name"] for e in data["entries"]]
    assert names == ["project"], "files and hidden directories must not be listed"
    assert data["path"] == str(tmp_path.resolve())
    assert data["parent"] == str(tmp_path.parent)


def test_browse_marks_git_repo(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    data = __import__("asyncio").run(browse_dirs(path=str(tmp_path)))
    assert data["entries"][0]["is_git"] is True
    assert data["is_git"] is False
    assert data["writable"] is True
    assert data["shortcuts"], "the shortcuts (home, app repo, data) are always available"


def test_browse_show_hidden(tmp_path):
    (tmp_path / ".config").mkdir()
    visible = __import__("asyncio").run(browse_dirs(path=str(tmp_path)))
    hidden = __import__("asyncio").run(browse_dirs(path=str(tmp_path), show_hidden=True))
    assert visible["entries"] == []
    assert [e["name"] for e in hidden["entries"]] == [".config"]


def test_browse_rejects_missing_and_file(tmp_path):
    from fastapi import HTTPException

    missing = tmp_path / "does-not-exist"
    with pytest.raises(HTTPException) as exc:
        __import__("asyncio").run(browse_dirs(path=str(missing)))
    assert exc.value.status_code == 404

    a_file = tmp_path / "file.txt"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(HTTPException) as exc2:
        __import__("asyncio").run(browse_dirs(path=str(a_file)))
    assert exc2.value.status_code == 400


# --- turn limit: 0 = unlimited ----------------------------------------------
def test_agent_accepts_zero_max_turns():
    payload = {"name": "Unlimited", "max_turns": 0}
    assert AgentIn(**payload).max_turns == 0
    assert AgentIn(name="Default").max_turns == 40


def test_agent_rejects_negative_max_turns():
    with pytest.raises(Exception):
        AgentIn(name="Bad", max_turns=-1)


def _req(**kwargs) -> TurnRequest:
    base = dict(turn_id="t1", prompt="task", user_prompt="task", cwd="/tmp",
                permission_preset="safe-edit")
    base.update(kwargs)
    return TurnRequest(**base)


def test_claude_omits_max_turns_when_unlimited():
    engine = ClaudeEngine()
    limited = engine.build_command(_req(max_turns=25))
    unlimited = engine.build_command(_req(max_turns=0))
    assert "--max-turns" in limited and "25" in limited
    assert "--max-turns" not in unlimited


def test_codex_omits_max_turns_when_unlimited():
    from app.engines.codex import CodexEngine

    engine = CodexEngine()
    assert "--max-turns" not in engine.build_command(_req(max_turns=0))


def test_runner_treats_zero_as_unlimited(monkeypatch):
    import dataclasses

    from app import runner as runner_mod

    monkeypatch.setattr(runner_mod, "settings", dataclasses.replace(
        runner_mod.settings, max_turns_default=99))
    assert runner_mod._max_turns(0) == 0, "0 must stay 0 (no limit)"
    assert runner_mod._max_turns(None) == 99
    assert runner_mod._max_turns(7) == 7


# --- agent "thinking" -------------------------------------------------------
def test_claude_emits_reasoning_events():
    line = json.dumps({"type": "assistant", "message": {
        "role": "assistant",
        "content": [{"type": "thinking", "thinking": "Checking whether the file exists."}],
    }})
    events = ClaudeEngine().parse_line(line, ParserState())
    assert [e.type for e in events] == ["reasoning"]
    assert "Checking" in events[0].payload["text"]


def test_demo_engine_emits_reasoning_first():
    """The demo engine must emit reasoning so it can be seen without a real CLI."""
    import subprocess

    script = Path(__file__).resolve().parent.parent / "tools" / "demo_engine.py"
    proc = subprocess.run(
        [sys.executable, str(script), "--prompt", "make a report", "--cwd", "/tmp",
         "--turn", "t1"],
        capture_output=True, text=True, timeout=60,
        env={"DEMO_DELAY": "0", "PATH": "/usr/bin:/bin"})
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    types = [line["type"] for line in lines]
    assert "reasoning" in types
    assert types.index("reasoning") < types.index("delta"), "reasoning comes before the answer"
    assert DemoEngine.name == "demo"
