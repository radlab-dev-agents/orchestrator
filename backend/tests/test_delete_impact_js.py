"""The delete dialog: what it lists, and what its checkbox says it will remove.

Runs the browser module (`static/js/delete-impact.js`) through node, like `test_kv_js.py`.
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
import { impactBody, removable } from './js/delete-impact.js';

const impact = JSON.parse(readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify({ html: impactBody('Delete <it>?', impact), removable: removable(impact) }));
"""


@pytest.fixture(scope="module")
def dialog(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("delete-impact")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def run(impact: dict) -> dict:
        proc = subprocess.run(["node", str(workdir / "harness.mjs")], input=json.dumps(impact),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return run


def test_the_checkbox_counts_only_what_it_removes(dialog):
    out = dialog({
        "worktrees": [{"path": "/w/a", "exists": True}, {"path": "/w/b", "exists": False},
                      {"path": "/w/c", "exists": True, "skipped": True}],
        "branches": [{"name": "flow/a", "deletable": True}, {"name": "main", "deletable": False}],
        "files": [{"path": f"/f/{i}.png", "exists": True} for i in range(12)]})
    assert out["removable"] == {"worktrees": 1, "branches": 1, "files": 12}
    assert "1 worktree, 1 branch, 12 files" in out["html"]


def test_the_checkbox_stays_outside_the_scrolling_list(dialog):
    html = dialog({"files": [{"path": f"/f/{i}.png"} for i in range(40)]})["html"]
    assert html.index("impact-list") < html.index("</details>") < html.index("</div>") \
        < html.index("purge-artifacts")
    assert "checked" not in html
    assert "<details class=\"impact-group\">" in html        # a long list starts folded


def test_nothing_to_remove_means_no_checkbox(dialog):
    html = dialog({"worktrees": [{"path": "/w/a", "exists": True, "skipped": True}]})["html"]
    assert "purge-artifacts" not in html


def test_names_are_escaped(dialog):
    html = dialog({"files": [{"path": "/f/<img src=x>.png"}]})["html"]
    assert "<img" not in html and "Delete &lt;it&gt;?" in html
