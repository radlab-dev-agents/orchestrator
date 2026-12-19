"""The timeline of a turn: thinking, text and tools in the order the agent produced them.

The blocks are folded in the browser (`backend/app/static/js/turn-flow.js`), so the test
runs that very module through node. The JS directory is copied next to a throw-away
`package.json`, because node reads a `.js` file as CommonJS without `{"type": "module"}`.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

HARNESS = """
import { readFileSync } from 'node:fs';
import { turnBlocks } from './js/turn-flow.js';

const events = JSON.parse(readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(turnBlocks(events)));
"""


@pytest.fixture(scope="module")
def turn_blocks(tmp_path_factory):
    """Returns `turnBlocks(events)` from the browser module (needs node in PATH)."""
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("turn-flow")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def run(events: list[dict]) -> list[dict]:
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps(events), capture_output=True,
                              text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return run


def ev(type_: str, **payload) -> dict:
    return {"type": type_, "payload": payload}


def kinds(blocks: list[dict]) -> list[str]:
    return [b["kind"] for b in blocks]


# --- the point of the whole thing -------------------------------------------
def test_blocks_follow_the_order_of_the_events(turn_blocks):
    """think → text → tool → think → text, and not "all thinking / all text / all tools"."""
    blocks = turn_blocks([
        ev("reasoning", text="First I will look around."),
        ev("message.delta", text="Looking"),
        ev("message.delta", text=" around…"),
        ev("tool.call", call_id="c1", tool="Bash", input={"command": "ls"}),
        ev("tool.result", call_id="c1", text="app  tests"),
        ev("reasoning", text="I know enough, time to answer."),
        ev("message.delta", text="Here is the answer."),
    ])
    assert kinds(blocks) == ["think", "text", "tools", "think", "text"]
    assert blocks[1]["text"] == "Looking around…"        # deltas of one block stay together
    assert blocks[2]["cards"][0]["tool"] == "Bash"
    assert blocks[2]["cards"][0]["result"] == "app  tests"   # the result fills the card in place
    assert len(blocks[2]["cards"]) == 1
    assert blocks[4]["text"] == "Here is the answer."


def test_a_run_of_tools_stays_one_stack(turn_blocks):
    """The CLI reports a batch of calls at once — they belong to a single stack."""
    blocks = turn_blocks([
        ev("tool.call", call_id="c1", tool="Read", input={}),
        ev("tool.call", call_id="c2", tool="Grep", input={}),
        ev("tool.result", call_id="c1", text="one"),
        ev("tool.result", call_id="c2", text="two"),
    ])
    assert kinds(blocks) == ["tools"]
    assert [c["tool"] for c in blocks[0]["cards"]] == ["Read", "Grep"]
    assert [c["result"] for c in blocks[0]["cards"]] == ["one", "two"]


# --- the two shapes of the text ---------------------------------------------
def test_the_deltas_win_over_the_whole_message(turn_blocks):
    """Claude Code sends the answer twice; the second copy must not show up."""
    blocks = turn_blocks([
        ev("message.delta", text="Hello"),
        ev("message.delta", text=" world"),
        ev("message", role="assistant", text="Hello world"),
    ])
    assert kinds(blocks) == ["text"]
    assert blocks[0]["text"] == "Hello world"


def test_a_message_without_deltas_is_a_block_of_its_own(turn_blocks):
    """Codex has no partial stream — every assistant message is one text block."""
    blocks = turn_blocks([
        ev("reasoning", text="Thinking…"),
        ev("message", role="assistant", text="First part."),
        ev("tool.call", call_id="i1", tool="shell", input={"command": "pwd"}),
        ev("tool.result", call_id="i1", text="/repo"),
        ev("message", role="assistant", text="Second part."),
    ])
    assert kinds(blocks) == ["think", "text", "tools", "text"]
    assert [b["text"] for b in blocks if b["kind"] == "text"] == ["First part.", "Second part."]


# --- the rest of the stream --------------------------------------------------
def test_notices_and_file_changes_keep_their_place(turn_blocks):
    blocks = turn_blocks([
        ev("message.delta", text="Working…"),
        ev("info", message="a warning", level="warning"),
        ev("file.change", changes=[{"path": "a.md"}]),
        ev("message.delta", text="Done."),
        ev("turn.failed", message="the turn failed"),
    ])
    assert kinds(blocks) == ["text", "notice", "text", "notice"]
    assert blocks[1]["tone"] == "warn"
    assert blocks[3]["tone"] == "err"


def test_noise_and_orphan_results(turn_blocks):
    """An event with no place on the timeline is skipped; a result with no call gets a card."""
    blocks = turn_blocks([
        ev("session.init", session_id="s"),
        ev("tool.result", call_id="lost", text="nothing called it"),
        ev("plan.update", steps=[]),
        ev("turn.completed", subtype="success"),
    ])
    assert kinds(blocks) == ["tools"]
    assert blocks[0]["cards"] == [{"tool": "result", "input": None,
                                   "result": "nothing called it", "isError": False}]
