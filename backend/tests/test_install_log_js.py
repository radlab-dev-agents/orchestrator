"""The install log in the machine panel must never lose what it already showed.

Regression: the panel replaced its log with the poll's `progress[]` on every
update. The finish frame carries no `progress` at all, so the last thing the user
saw before "failed" — the installer's own output and the reason — was wiped, and
the panel went blank right when the error mattered.

Runs `mergeInstallProgress` from `static/js/views/machines.js` through node, like
`test_history_js.py` does for the other client-side helpers.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

HARNESS = """
import { mergeInstallProgress } from './js/views/machines.js';
const { current, incoming } = JSON.parse(readFileSync(0, 'utf8'));
const merged = mergeInstallProgress(current, incoming);
process.stdout.write(JSON.stringify(merged.map((step) => [step.phase, step.message])));
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("install_log")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(
        "import { readFileSync } from 'node:fs';\n" + HARNESS, encoding="utf-8")

    def call(current, incoming):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps({"current": current, "incoming": incoming}),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def step(phase, message, at="1"):
    return {"engine": "claude", "phase": phase, "message": message, "at": at}


def test_a_live_tail_survives_the_next_poll(run):
    assert run([step("checking", "c", "1"), step("output", "live", "2")],
               [step("checking", "c", "1")]) == [["checking", "c"], ["output", "live"]]


def test_the_poll_never_duplicates_what_is_already_there(run):
    assert run([step("checking", "c", "1")],
               [step("checking", "c", "1"), step("output", "x", "2")]) == [
        ["checking", "c"], ["output", "x"]]


def test_the_finish_frame_keeps_the_whole_log(run):
    """The finish frame carries no `progress` — the log must not become empty."""
    log = [step("installing", "curl … | sh", "1"), step("output", "boom", "2"),
           step("error", "exit code 1: boom", "3")]
    assert run(log, []) == [["installing", "curl … | sh"], ["output", "boom"],
                            ["error", "exit code 1: boom"]]


def test_a_panel_that_opened_late_starts_from_the_server(run):
    assert run([], [step("checking", "c", "1"), step("done", "installed", "2")]) == [
        ["checking", "c"], ["done", "installed"]]


def test_two_lines_that_differ_only_by_message_are_both_kept(run):
    assert run([step("output", "a", "1")], [step("output", "a", "1"),
                                            step("output", "b", "1")]) == [
        ["output", "a"], ["output", "b"]]
