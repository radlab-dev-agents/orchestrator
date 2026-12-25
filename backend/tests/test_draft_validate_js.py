"""The draft card's client core (`static/js/views/draft-validate.js`) through
node — validation, layout strategy and L4 metrics, like `test_diagram_js.py`.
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
import { applyLayout, chooseLayoutStrategy, droppedDraftItems,
         draftExecutionOrder, layoutMetrics, validateDraft }
  from './js/views/draft-validate.js';

const input = JSON.parse(readFileSync(0, 'utf8'));
const out = {};
if (input.op === 'validate') out.result = validateDraft(input.draft);
if (input.op === 'dropped') out.result = droppedDraftItems(input.draft);
if (input.op === 'order') out.result = draftExecutionOrder(input.draft);
if (input.op === 'strategy') out.result = chooseLayoutStrategy(input.nodes, input.edges);
if (input.op === 'layout') {
  const placed = applyLayout(input.nodes, input.edges);
  out.result = { strategy: placed.strategy, metrics: placed.metrics,
                 positions: placed.positions };
}
if (input.op === 'metrics') out.result = layoutMetrics(input.nodes, input.edges, input.positions);
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def draft_js(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("draft-validate")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def call(payload: dict):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps(payload), capture_output=True,
                              text=True, timeout=120)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)["result"]

    return call


def agent(key, **extra):
    return {"key": key, "kind": "agent", "label": extra.pop("label", key),
            "agent_id": "a1", "prompt": "do it", **extra}


def test_js_validation_blocks_missing_agent(draft_js):
    result = draft_js({"op": "validate", "draft": {
        "nodes": [{"key": "x", "kind": "agent", "label": "X", "prompt": "p"}],
        "edges": []}})
    assert any("no agent assigned" in e for e in result["errors"])


def test_js_validation_warns_on_consumed_result_without_schema(draft_js):
    result = draft_js({"op": "validate", "draft": {
        "nodes": [agent("a"), agent("b", prompt="Use {{ nodes.a.output.x }}")],
        "edges": [{"from": "a", "to": "b"}]}})
    assert result["errors"] == []
    assert any("output_schema" in w for w in result["warnings"])


def test_js_validation_blocks_unconditional_cycle(draft_js):
    result = draft_js({"op": "validate", "draft": {
        "nodes": [agent("fix"), agent("test")],
        "edges": [{"from": "fix", "to": "test"}, {"from": "test", "to": "fix"}]}})
    assert any("no conditional edge" in e for e in result["errors"])


def test_js_dropped_items_reports_bad_edges(draft_js):
    result = draft_js({"op": "dropped", "draft": {
        "nodes": [agent("a")], "edges": [{"from": "a", "to": "ghost"}]}})
    assert result == ["edge a -> ghost: unknown node — dropped"]


def test_execution_order_excludes_notes_and_flags_cycles(draft_js):
    result = draft_js({"op": "order", "draft": {
        "nodes": [agent("a"), {"key": "n", "kind": "note", "label": "N", "note": "hi"},
                  agent("b")],
        "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "a"}]}})
    assert sorted(result["order"]) == ["a", "b"]  # both, in some order: a cycle has none
    assert result["hasCycle"] is True


def test_deep_chain_uses_serpentine_bands(draft_js):
    nodes = [agent(f"s{i}") for i in range(10)]
    edges = [{"from": f"s{i}", "to": f"s{i + 1}"} for i in range(9)]
    result = draft_js({"op": "strategy", "nodes": nodes, "edges": edges})
    assert result["strategy"] == "layered" and result["bands"] == "auto"


def test_wide_branching_uses_autolayout(draft_js):
    nodes = [agent("start"), *[agent(f"b{i}") for i in range(4)], agent("merge")]
    edges = ([{"from": "start", "to": f"b{i}"} for i in range(4)]
             + [{"from": f"b{i}", "to": "merge"} for i in range(4)])
    result = draft_js({"op": "strategy", "nodes": nodes, "edges": edges})
    assert result["strategy"] == "autolayout"


def test_small_chain_stays_layered_and_clean(draft_js):
    nodes = [agent("a"), agent("b"), agent("c")]
    edges = [{"from": "a", "to": "b"}, {"from": "b", "to": "c"}]
    result = draft_js({"op": "layout", "nodes": nodes, "edges": edges})
    assert result["strategy"]["strategy"] == "layered"
    assert result["metrics"]["overlaps"] == 0
    assert set(result["positions"]) == {"a", "b", "c"}


def test_layout_metrics_count_overlaps_and_crossings(draft_js):
    nodes = [agent("a"), agent("b"), agent("c"), agent("d")]
    # a->c and b->d drawn as crossing diagonals; a and c on top of each other
    # in the second drawing.
    positions = {"a": {"x": 0, "y": 0}, "b": {"x": 400, "y": 0},
                 "c": {"x": 400, "y": 300}, "d": {"x": 0, "y": 300}}
    result = draft_js({"op": "metrics", "nodes": nodes,
                       "edges": [{"from": "a", "to": "c"}, {"from": "b", "to": "d"}],
                       "positions": positions})
    assert result["crossings"] == 1
    assert result["overlaps"] == 0
    assert result["fitZoom"] <= 1
    stacked = draft_js({"op": "metrics", "nodes": nodes,
                        "edges": [{"from": "a", "to": "c"}],
                        "positions": {**positions, "c": {"x": 0, "y": 0}}})
    assert stacked["overlaps"] == 1
