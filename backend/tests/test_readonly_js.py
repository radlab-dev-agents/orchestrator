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


def _between(src: str, start: str, end: str) -> str:
    return src[src.index(start):src.index(end, src.index(start))]


def _lines_with(segment: str, needle: str) -> list[str]:
    return [line for line in segment.splitlines() if needle in line]


def test_canvas_menu_gates_mutating_entries_on_readonly():
    segment = _between(_source("views", "flow-canvas.js"),
                       "function openCanvasMenu", "function openChainCanvasMenu")
    assert "const ro = isReadonly();" in segment
    for label in ("Add step by description…", "Add agent", "Add approval",
                  "Add script", "Add another flow", "Add repeat for each",
                  "Add pull request", "Add decision", "Add note",
                  "Arrange the steps"):
        assert any("disabled: ro" in line for line in _lines_with(segment, label)), label
    # Entries that already had a condition keep it, gated on `ro` first.
    assert "disabled: ro || !groups" in segment
    assert "disabled: ro || !count, onClick: groupSelectionInteractive" in segment
    assert "disabled: ro || !count, onClick: saveSelectionAsGroup" in segment
    assert "disabled: ro || !count, onClick: shareSelectionGlobally" in segment
    assert "disabled: ro || !CLIPBOARD, onClick: () => pasteClipboard(point)" in segment
    # Selection / navigation stay available in read-only mode.
    for label in ("'Select all'", "'Show everything'"):
        assert _lines_with(segment, label) and not any(
            "disabled" in line for line in _lines_with(segment, label)), label


def test_node_menu_gates_mutating_entries_on_readonly():
    canvas = _source("views", "flow-canvas.js")
    segment = _between(canvas, "function openNodeMenu", "function reverseEdge")
    assert "const ro = isReadonly();" in segment
    for needle in ("Add step by description after this…",
                   "Add step by description before this…",
                   "Group this node…", "Save selection as a group…",
                   "Share selection globally…", "Take out of",
                   "'Duplicate', hint: 'Ctrl+D', disabled: ro",
                   "'Disconnect edges', disabled: ro",
                   "'Disconnect all edges', disabled: ro"):
        assert any("disabled: ro" in line for line in _lines_with(segment, needle)), needle
    # Both delete branches (planned and regular) are gated.
    assert segment.count("disabled: ro, onClick: deleteSelection") == 2
    # 'Copy' stays enabled.
    assert _lines_with(segment, "'Copy'") and not any(
        "disabled" in line for line in _lines_with(segment, "'Copy'"))
    # moveEntries, shared by both node-menu branches, gates Move earlier/later.
    moves = _between(canvas, "function moveEntries", "function startLinking")
    assert "{ label: 'Move earlier', disabled: isReadonly() || at === 0" in moves
    assert "{ label: 'Move later', disabled: isReadonly() || at === line.length - 1" in moves


def test_edge_menu_gates_mutating_entries_on_readonly():
    segment = _between(_source("views", "flow-canvas.js"),
                       "function openEdgeMenu", "function openChainArrowMenu")
    assert "const ro = isReadonly();" in segment
    for needle in ("Insert step by description here…", "'expression…',",
                   "'Reverse direction', disabled: ro",
                   "'Delete transition', danger: true, disabled: ro",
                   "'Delete the link', danger: true, disabled: ro"):
        assert any("disabled: ro" in line for line in _lines_with(segment, needle)), needle
    # Every condition item (decision cases and the always/success/failure set) is gated.
    assert "icon: mark(l), disabled: ro, onClick: () => setCondition(l)" in segment
    for label in ("'always'", "'when the previous one succeeded'",
                  "'when the previous one failed'"):
        assert any("disabled: ro" in line for line in _lines_with(segment, label)), label


def test_group_menu_gates_mutating_entries_on_readonly():
    segment = _between(_source("views", "flow-canvas.js"),
                       "function openGroupMenu", "function startMarquee")
    assert "const ro = isReadonly();" in segment
    for needle in ("group.collapsed ? 'Expand' : 'Collapse', disabled: ro",
                   "'Rename…', disabled: ro",
                   "to the group library`, disabled: ro",
                   "Remove the frame (keep", "'Delete the group and its nodes'"):
        assert any("disabled: ro" in line for line in _lines_with(segment, needle)), needle
    assert "disabled: ro || alreadyGlobal" in segment
    # Selecting the group's nodes stays available in read-only mode.
    assert _lines_with(segment, "'Select its nodes'") and not any(
        "disabled" in line for line in _lines_with(segment, "'Select its nodes'"))


def test_readonly_node_click_selects_without_keep_inspector():
    canvas = _source("views", "flow-canvas.js")
    segment = _between(canvas, "function startDrag", "function dropPlan")
    readonly = "if (isReadonly()) { select({ type: 'node', key: node.key }); return; }"
    assert readonly in segment
    assert "keepInspector" not in readonly
    # The read-only branch comes first, so the drag below never starts; the
    # editable path still keeps the inspector open while dragging.
    assert segment.index(readonly) < segment.index(
        "select({ type: 'node', key: node.key }, { keepInspector: true })")
    # Without keepInspector, select() renders the inspector, which locks it.
    assert "if (!opts.keepInspector && !inspectorHeld) renderInspector();" in canvas
    assert "renderInspector = () => { renderInspectorView(); if (isReadonly()) lockInspector(); };" in canvas


def test_duplicate_selection_returns_early_when_readonly():
    segment = _between(_source("views", "flow-canvas.js"),
                       "function duplicateSelection()", "function insertTemplate")
    assert segment.splitlines()[1].strip() == "if (isReadonly()) return;"
    assert segment.index("if (isReadonly()) return;") < segment.index("payloadFromKeys")


def test_toggling_readonly_refreshes_the_surface():
    marks_js = _source("marks.js")
    assert "if (which === 'readonly') { location.reload(); return; }" in marks_js
    assert "'Read-only', 'Make editable', 'lock'" in marks_js
