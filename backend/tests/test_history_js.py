"""Undo and redo of the canvas: which states a step back and forward go through.

Runs the browser module (`static/js/views/history.js`) through node, like `test_md_js.py`.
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
import { createHistory } from './js/views/history.js';

const { calls, limit } = JSON.parse(readFileSync(0, 'utf8'));
const history = createHistory(limit ? { limit } : {});
const out = calls.map(([name, ...args]) => history[name](...args) ?? null);
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("history")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def call(*calls, limit=None):
        """Run the calls on a history that starts at "a"; the answers of each, in order."""
        payload = {"calls": [["reset", "a"], *calls], "limit": limit}
        proc = subprocess.run(["node", str(workdir / "harness.mjs")], input=json.dumps(payload),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)[1:]

    return call


UNDO, REDO = ["undo"], ["redo"]


def push(state, merge=None):
    return ["push", state, merge]


def test_steps_back_and_forward_again(run):
    out = run(push("b"), push("c"), UNDO, UNDO, UNDO, REDO, REDO, REDO)

    assert out[2:] == ["b", "a", None, "b", "c", None]


def test_an_edit_after_an_undo_drops_what_could_be_redone(run):
    out = run(push("b"), UNDO, push("c"), ["canRedo"], UNDO)

    assert out[3:] == [False, "a"]


def test_a_change_that_changes_nothing_is_no_step(run):
    out = run(push("a"), ["canUndo"], push("b"), UNDO, push("a"), ["canRedo"])

    assert out[1] is False
    assert out[-1] is True            # …and it does not drop the redo either


def test_keystrokes_in_one_field_are_one_step(run):
    out = run(push("b", "name"), push("bc", "name"), push("bcd", "name"), UNDO, REDO)

    assert out[-2:] == ["a", "bcd"]


def test_leaving_the_field_ends_the_step(run):
    out = run(push("b", "name"), ["close"], push("bc", "name"), UNDO, UNDO)

    assert out[-2:] == ["b", "a"]


def test_typed_and_taken_back_leaves_no_step(run):
    out = run(push("b", "name"), push("a", "name"), ["canUndo"], push("c", "name"), UNDO)

    assert out[2] is False
    assert out[-1] == "a"


def test_the_oldest_steps_go_past_the_limit(run):
    out = run(push("b"), push("c"), push("d"), UNDO, UNDO, UNDO, limit=2)

    assert out[-3:] == ["c", "b", None]


def test_an_amended_present_is_not_a_step(run):
    out = run(["amend", "a+"], ["canUndo"], push("b"), UNDO)

    assert out[1] is False
    assert out[-1] == "a+"


def test_a_reset_forgets_the_past(run):
    out = run(push("b"), ["reset", "c"], ["canUndo"], ["canRedo"])

    assert out[-2:] == [False, False]
