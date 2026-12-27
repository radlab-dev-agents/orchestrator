"""Flow-tab session grouping on the frontend: groups by run, newest first.

Runs `groupFlowSessions` from `static/js/views/chat.js` through node, like
`test_history_js.py`. The backend already returns the same order; this pins
the client-side grouping the list renders, so a subflow run never merges
into its parent's group and sessions with no run stay separate (rendered
last, after every run group).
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
import { groupFlowSessions } from './js/views/chat.js';

const { sessions } = JSON.parse(readFileSync(0, 'utf8'));
const { groups, ungrouped } = groupFlowSessions(sessions);
process.stdout.write(JSON.stringify({
  groups: groups.map((g) => ({ run: g.run.flow_run_id, sessions: g.sessions.map((s) => s.id) })),
  ungrouped: ungrouped.map((s) => s.id),
}));
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("flow_sessions")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def call(sessions):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps({"sessions": sessions}),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def session(sid, run_id=None, started=None, updated="2026-01-01T00:00:00Z", **extra):
    return {"id": sid, "flow_run_id": run_id, "run_started_at": started,
            "updated_at": updated, "created_at": updated, **extra}


def test_groups_by_run_newest_first_sessions_newest_first(run):
    out = run([
        session("old-run-old", "run-old", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
        session("new-run-old", "run-new", "2026-01-03T00:00:00Z", "2026-01-02T00:00:00Z"),
        session("old-run-new", "run-old", "2026-01-01T00:00:00Z", "2026-01-04T00:00:00Z"),
        session("new-run-new", "run-new", "2026-01-03T00:00:00Z", "2026-01-05T00:00:00Z"),
    ])

    assert out["groups"] == [
        {"run": "run-new", "sessions": ["new-run-new", "new-run-old"]},
        {"run": "run-old", "sessions": ["old-run-new", "old-run-old"]},
    ]
    assert out["ungrouped"] == []


def test_subflow_run_is_its_own_group_despite_parent_run_id(run):
    out = run([
        session("parent", "run-parent", "2026-01-01T00:00:00Z"),
        session("child", "run-child", "2026-01-02T00:00:00Z",
                parent_run_id="run-parent"),
    ])

    assert [g["run"] for g in out["groups"]] == ["run-child", "run-parent"]
    assert out["groups"][0]["sessions"] == ["child"]
    assert out["groups"][1]["sessions"] == ["parent"]


def test_sessions_without_a_run_are_separate_and_newest_first(run):
    out = run([
        session("orphan-old", None, None, "2026-01-01T00:00:00Z"),
        session("in-run", "run-1", "2026-01-03T00:00:00Z", "2026-01-02T00:00:00Z"),
        session("orphan-new", "", None, "2026-01-04T00:00:00Z"),
    ])

    assert [g["run"] for g in out["groups"]] == ["run-1"]
    # Kept out of every group, so the renderer can put them below all runs.
    assert out["ungrouped"] == ["orphan-new", "orphan-old"]


def test_run_without_started_at_sorts_after_dated_runs(run):
    out = run([
        session("undated", "run-undated", None, "2026-01-05T00:00:00Z"),
        session("dated", "run-dated", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"),
    ])

    assert [g["run"] for g in out["groups"]] == ["run-dated", "run-undated"]


def test_empty_input_groups_nothing(run):
    assert run([]) == {"groups": [], "ungrouped": []}
