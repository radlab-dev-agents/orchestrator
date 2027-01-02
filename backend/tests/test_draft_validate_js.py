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
import { applyLayout, autoFixDraft, droppedDraftItems,
         draftExecutionOrder, layoutMetrics, repairWarnings, validateDraft }
  from './js/views/draft-validate.js';

const input = JSON.parse(readFileSync(0, 'utf8'));
const out = {};
if (input.op === 'validate') out.result = validateDraft(input.draft);
if (input.op === 'autofix') out.result = autoFixDraft(input.draft);
if (input.op === 'repairWarnings') out.result = repairWarnings(input.warnings);
if (input.op === 'dropped') out.result = droppedDraftItems(input.draft);
if (input.op === 'order') out.result = draftExecutionOrder(input.draft);
if (input.op === 'layout') {
  const placed = applyLayout(input.nodes, input.edges, { groups: input.groups });
  out.result = { strategy: placed.strategy, metrics: placed.metrics,
                 positions: placed.positions, ports: placed.ports };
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


def test_a_chain_runs_straight_down(draft_js):
    nodes = [agent(f"s{i}") for i in range(10)]
    edges = [{"from": f"s{i}", "to": f"s{i + 1}"} for i in range(9)]
    result = draft_js({"op": "layout", "nodes": nodes, "edges": edges})
    assert result["strategy"]["strategy"] == "autolayout"
    assert len({p["x"] for p in result["positions"].values()}) == 1
    ys = [result["positions"][f"s{i}"]["y"] for i in range(10)]
    assert ys == sorted(set(ys))
    assert result["ports"] == [{"from_port": "bottom", "to_port": "top"}] * 9


def test_branches_stand_in_one_row_around_their_fork(draft_js):
    nodes = [agent("start"), *[agent(f"b{i}") for i in range(4)], agent("merge")]
    edges = ([{"from": "start", "to": f"b{i}"} for i in range(4)]
             + [{"from": f"b{i}", "to": "merge"} for i in range(4)])
    result = draft_js({"op": "layout", "nodes": nodes, "edges": edges})
    along, across = ("y", "x") if result["strategy"]["direction"] == "tb" else ("x", "y")
    at = result["positions"]
    assert len({at[f"b{i}"][along] for i in range(4)}) == 1
    middle = sum(at[f"b{i}"][across] for i in range(4)) / 4
    assert abs(at["start"][across] - middle) <= 1
    assert result["metrics"]["crossings"] == 0


def test_the_way_back_of_a_loop_goes_round_the_steps(draft_js):
    nodes = [agent("fix"), agent("check"), agent("gate")]
    edges = [{"from": "fix", "to": "check"}, {"from": "check", "to": "gate"},
             {"from": "gate", "to": "fix", "condition": "on_failure"}]
    result = draft_js({"op": "layout", "nodes": nodes, "edges": edges})
    ys = [result["positions"][key]["y"] for key in ("fix", "check", "gate")]
    assert ys == sorted(set(ys))
    back = result["ports"][2]
    assert back["from_port"] == back["to_port"] and back["from_port"] in ("left", "right")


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


def test_js_semantic_checks_decision_when_against_output_schema(draft_js):
    scan = agent("scan", output_schema={"type": "object",
                                        "properties": {"critical": {"type": "integer"}}})
    gate = {"key": "gate", "kind": "decision", "label": "Gate",
            "cases": [{"label": "clean", "when": "nodes.scan.output.critical == 0"}]}
    draft = {"nodes": [scan, gate, agent("report")],
             "edges": [{"from": "scan", "to": "gate"},
                       {"from": "gate", "to": "report", "condition": "clean"},
                       {"from": "gate", "to": "report", "condition": "default"}]}
    assert draft_js({"op": "validate", "draft": draft})["errors"] == []
    bad = {"nodes": [scan, {**gate, "cases": [
        {"label": "clean", "when": "nodes.scan.output.mystery == 0"}]}, agent("report")],
        "edges": draft["edges"]}
    assert any("field 'mystery' is not declared" in e
               for e in draft_js({"op": "validate", "draft": bad})["errors"])
    ghost = {"nodes": [scan, {**gate, "cases": [
        {"label": "clean", "when": "nodes.nope.output.critical == 0"}]}, agent("report")],
        "edges": draft["edges"]}
    assert any("references unknown node 'nope'" in e
               for e in draft_js({"op": "validate", "draft": ghost})["errors"])


def test_js_warns_about_undeclared_inputs_even_when_none_are_declared(draft_js):
    result = draft_js({"op": "validate", "draft": {
        "nodes": [agent("a", prompt="Scan {{ inputs.target }}")], "edges": []}})
    assert any("input 'target' is used" in w for w in result["warnings"])


def test_js_autofix_declares_inputs_bounds_cycles_and_clamps(draft_js):
    fixed = draft_js({"op": "autofix", "draft": {
        "nodes": [agent("fix", prompt="Fix {{ inputs.change }}", max_parallel=99),
                  agent("test", max_iterations=500)],
        "edges": [{"from": "fix", "to": "test"},
                  {"from": "test", "to": "fix", "condition": "nodes.fix.output.ok == false"}]}})
    assert fixed["inputs"] == [{"name": "change"}]
    assert fixed["nodes"][0]["max_parallel"] == 10
    assert fixed["nodes"][1]["max_iterations"] == 100
    assert draft_js({"op": "validate", "draft": fixed})["errors"] == []


def test_js_repair_warnings_cover_semantic_and_layout_warnings(draft_js):
    warnings = [
        "decision node 'gate' case 'clean': field 'x' is not declared in the "
        "output_schema of node 'scan'",
        "input 'target' is used in a prompt but not declared in the draft's inputs",
        "group 'g1': unknown node 'ghost'",
        "the layout has 4 edge crossings — add groups",
        "the layout only fits at 40% zoom — add groups",
        "node 'a': label 'one two three four five six' has more than 5 words",
    ]
    assert draft_js({"op": "repairWarnings", "warnings": warnings}) == warnings[:-1]


def test_js_warns_about_always_after_work_as_the_server_does(draft_js):
    from app.flows.validate import lint_graph

    draft = {"nodes": [agent("impl"), agent("scan", output_schema={"type": "object"}),
                       agent("end")],
             "edges": [{"from": "impl", "to": "end", "condition": "always"},
                       {"from": "impl", "to": "scan", "condition": "on_success"},
                       {"from": "scan", "to": "end", "condition": "always"}]}
    flagged = [w for w in draft_js({"op": "validate", "draft": draft})["warnings"]
               if "goes on even when" in w]
    assert flagged == [w for w in lint_graph(draft) if "goes on even when" in w]
    assert len(flagged) == 1 and "impl -> end" in flagged[0]
