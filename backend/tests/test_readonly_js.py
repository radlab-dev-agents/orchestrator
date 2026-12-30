"""Read-only definitions in the frontend: the marks menu and the locked surfaces.

Runs the browser module (`static/js/marks.js`) through node, like `test_history_js.py`,
and checks the locking hooks the four definition views and the flow canvas carry.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

HARNESS = """
import { markItems, READONLY_TYPES, isReadonlyType } from './js/marks.js';
const row = (over = {}) => ({ id: '1', pinned: false, archived: false, readonly: false, ...over });
const labels = (type, over) => markItems(type, row(over)).map((item) => item.label);
process.stdout.write(JSON.stringify({
  readonlyTypes: READONLY_TYPES,
  agentOff: labels('agent'),
  agentOn: labels('agent', { readonly: true }),
  flowOn: labels('flow', { readonly: true, pinned: true }),
  commandOff: labels('command'),
  promptOff: labels('prompt'),
  run: labels('run'),
  session: labels('session'),
  project: labels('project'),
  attrs: markItems('flow', row({ readonly: true }))[1],
  isReadonlyType: [isReadonlyType('agent'), isReadonlyType('run')],
}));
"""


@pytest.fixture(scope="module")
def marks(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("readonly")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_readonly_sits_directly_above_archive_for_definitions(marks):
    assert marks["readonlyTypes"] == ["agent", "command", "flow", "prompt"]
    for key in ("agentOff", "commandOff", "promptOff", "flowOn"):
        labels = marks[key]
        assert labels[0] in ("Pin", "Unpin")
        assert labels[1] in ("Read-only", "Make editable")
        assert labels[2] == "Archive"
        assert len(labels) == 3


def test_readonly_label_flips_with_the_flag(marks):
    assert marks["agentOff"][1] == "Read-only"
    assert marks["agentOn"][1] == "Make editable"
    assert marks["flowOn"][0] == "Unpin"          # pinned state still shows
    assert marks["attrs"]["attrs"].startswith('data-mark="readonly"')
    assert 'data-mark-on="true"' in marks["attrs"]["attrs"]


def test_only_the_four_definitions_get_the_entry(marks):
    for key in ("run", "session", "project"):
        assert marks[key] == ["Pin", "Archive"]
    assert marks["isReadonlyType"] == [True, False]


def _source(*parts: str) -> str:
    return (JS_DIR / Path(*parts)).read_text(encoding="utf-8")


def test_forms_lock_but_stay_previewable():
    for view, kind in (("views/agents.js", "agent"), ("views/commands.js", "command"),
                       ("views/prompts.js", "prompt")):
        src = _source(*view.split("/"))
        assert "lockModalForm" in src, view
        assert f"readonly) throw new Error('This {kind} is read-only" in src, view
    # The lock badge lives in the agent templates, in the other two views.
    assert "readonlyBadge" in _source("templates", "agents.js")
    assert "readonlyBadge" in _source("views", "commands.js")
    assert "readonlyBadge" in _source("views", "prompts.js")


def test_flow_editor_is_view_only_and_the_canvas_guards_edits():
    flows = _source("views", "flows.js")
    assert "readonly," in flows and "!!flow.readonly" in flows
    assert "const autosave" in flows and "readonly" in flows.split("const autosave")[1][:200]
    canvas = _source("views", "flow-canvas.js")
    for guard in ("function addNode", "function deleteSelection", "function travel",
                  "function applyLayout", "function pastePayload", "function dropFlow"):
        assert guard in canvas
    assert canvas.count("isReadonly()") >= 15
    assert "lockInspector" in canvas


def test_edge_drag_is_blocked_when_readonly():
    canvas = _source("views", "flow-canvas.js")
    # The edge-body entry point must not start a drag in read-only mode (a click
    # still selects the arrow for preview, like a node drag does).
    handler = canvas.index("edgeLayer.querySelectorAll('[data-edge]')")
    segment = canvas[handler:handler + 800]
    assert "startEdgeDrag(event, index" in segment
    assert segment.index("isReadonly()") < segment.index("startEdgeDrag(event, index")
    # Defence in depth: neither the drag nor the mutation it ends in may run
    # when read-only, whichever entry point reached them.
    drag = canvas.index("function startEdgeDrag")
    assert "if (isReadonly())" in canvas[drag:drag + 200]
    move = canvas.index("function moveArrow")
    assert "if (isReadonly()) return;" in canvas[move:move + 200]


def test_toggling_readonly_refreshes_the_surface():
    marks_js = _source("marks.js")
    assert "if (which === 'readonly') { location.reload(); return; }" in marks_js
    assert "'Read-only', 'Make editable', 'lock'" in marks_js
