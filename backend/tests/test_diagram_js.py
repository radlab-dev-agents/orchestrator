"""The Planned preview: plans are shown the way they were drawn, frames apart.

Runs the browser module (`static/js/views/flow-diagram.js`) through node, like `test_md_js.py`.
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
import { frameBox, planLayout } from './js/views/flow-diagram.js';

const { keys, edges, chains } = JSON.parse(readFileSync(0, 'utf8'));
const positions = planLayout(keys.map((key) => ({ key })), edges, chains);
const frames = chains.map((chain) => frameBox(chain.steps.map((s) => positions[s.flow_id])));
process.stdout.write(JSON.stringify({ positions, frames }));
"""


@pytest.fixture(scope="module")
def layout(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("diagram")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def call(keys: str, *chains: list, edges: list[str] = ()):
        payload = {"keys": list(keys), "edges": [{"from": a, "to": b} for a, b in edges],
                   "chains": [{"id": str(i), "steps": steps} for i, steps in enumerate(chains)]}
        proc = subprocess.run(["node", str(workdir / "harness.mjs")], input=json.dumps(payload),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def step(key: str, x: int | None = None, y: int | None = None) -> dict:
    return {"flow_id": key, "position": None if x is None else {"x": x, "y": y}}


def offsets(result: dict, keys: str) -> list[tuple[int, int]]:
    first = result["positions"][keys[0]]
    return [(result["positions"][k]["x"] - first["x"], result["positions"][k]["y"] - first["y"])
            for k in keys]


def apart(a: dict, b: dict) -> bool:
    return (a["right"] <= b["left"] or b["right"] <= a["left"]
            or a["bottom"] <= b["top"] or b["bottom"] <= a["top"])


def test_a_plan_keeps_the_shape_it_was_drawn_in(layout):
    result = layout("abc", [step("a", 60, 200), step("b", 100, 370), step("c", 540, 70)],
                    edges=["ab", "bc"])
    assert offsets(result, "abc") == [(0, 0), (40, 170), (480, -130)]


def test_plans_drawn_on_top_of_each_other_get_apart(layout):
    # Each plan is drawn on its own canvas, so two of them easily use the same spot.
    result = layout("abcd", [step("a", 60, 60), step("b", 350, 60)],
                    [step("c", 60, 60), step("d", 60, 200)], edges=["ab", "cd"])
    assert apart(*result["frames"])
    assert offsets(result, "ab") == [(0, 0), (290, 0)]
    assert offsets(result, "cd") == [(0, 0), (0, 140)]


FIND_HARNESS = """
import { readFileSync } from 'node:fs';
import { findAgentNode } from './js/views/flow-diagram.js';

const { nodes, target } = JSON.parse(readFileSync(0, 'utf8'));
const found = findAgentNode(nodes, target);
process.stdout.write(JSON.stringify(found ? found.key : null));
"""


@pytest.fixture(scope="module")
def agent_lookup(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("diagram-find")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(FIND_HARNESS, encoding="utf-8")

    def call(nodes: list, target: dict):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps({"nodes": nodes, "target": target}),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def test_the_exact_node_key_wins_when_the_agent_sits_on_two_nodes(agent_lookup):
    nodes = [{"key": "plan", "agent_id": "a1"}, {"key": "review", "agent_id": "a1"}]
    assert agent_lookup(nodes, {"key": "review", "agent_id": "a1"}) == "review"


def test_the_agent_id_finds_the_node_when_the_key_was_renamed(agent_lookup):
    nodes = [{"key": "plan", "agent_id": "a1"}, {"key": "review", "agent_id": "a2"}]
    assert agent_lookup(nodes, {"key": "old_key", "agent_id": "a2"}) == "review"


def test_no_match_when_neither_key_nor_agent_survives(agent_lookup):
    nodes = [{"key": "plan", "agent_id": "a1"}]
    assert agent_lookup(nodes, {"key": "gone", "agent_id": "a9"}) is None
    assert agent_lookup(nodes, {}) is None
    assert agent_lookup([], {"key": "plan", "agent_id": "a1"}) is None


PICK_HARNESS = """
import { readFileSync } from 'node:fs';
import { nodeDoublePickTarget } from './js/views/flow-diagram.js';

const { nodes, nodeRuns, key } = JSON.parse(readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(nodeDoublePickTarget(nodes, nodeRuns, key)));
"""


@pytest.fixture(scope="module")
def pick_target(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("diagram-pick")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(PICK_HARNESS, encoding="utf-8")

    def call(nodes: list, node_runs: list, key: str):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps({"nodes": nodes, "nodeRuns": node_runs,
                                                "key": key}),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def test_double_click_opens_the_run_of_the_picked_flow(pick_target):
    # The run1 -> run2 -> run3 chain: each flow node carries its own latest run.
    nodes = [{"key": "run1"}, {"key": "run2"}, {"key": "run3"}]
    runs = [{"node_key": "run1", "run_id": "r-1"}, {"node_key": "run2", "run_id": "r-2"},
            {"node_key": "run3", "run_id": "r-3"}]
    assert pick_target(nodes, runs, "run1") == {"kind": "run", "id": "r-1"}
    assert pick_target(nodes, runs, "run2") == {"kind": "run", "id": "r-2"}
    assert pick_target(nodes, runs, "run3") == {"kind": "run", "id": "r-3"}


def test_double_click_opens_the_flow_when_it_has_not_run_yet(pick_target):
    nodes = [{"key": "run1"}, {"key": "run2"}]
    assert pick_target(nodes, [{"node_key": "run1", "run_id": "r-1"}], "run2") == {
        "kind": "flow", "id": "run2"}
    # A run entry without a valid id is no run at all — the flow opens instead.
    assert pick_target(nodes, [{"node_key": "run2", "status": "pending"}], "run2") == {
        "kind": "flow", "id": "run2"}


def test_double_click_on_an_unknown_key_has_no_target(pick_target):
    assert pick_target([{"key": "run1"}], [{"node_key": "run1", "run_id": "r-1"}], "gone") is None
    assert pick_target([], [], "run1") is None


def test_undrawn_steps_follow_their_source_and_loose_flows_stay_clear(layout):
    result = layout("abxyz", [step("a"), step("b")], edges=["ab", "bx", "yz"])
    positions, frame = result["positions"], result["frames"][0]
    assert positions["b"]["x"] > positions["a"]["x"]
    assert positions["b"]["y"] == positions["a"]["y"]
    for key in "xyz":                                       # none inside the plan's frame
        assert positions[key]["y"] >= frame["bottom"]
    assert positions["x"]["x"] > positions["b"]["x"]        # right of what starts it
    assert positions["z"]["x"] > positions["y"]["x"]
    spots = [(p["x"], p["y"]) for p in positions.values()]
    assert len(set(spots)) == len(spots)


EXPORT_HARNESS = """
import { readFileSync } from 'node:fs';
import { exportDiagramSvg, exportDiagramText } from './js/views/flow-diagram.js';

const { graph, agents } = JSON.parse(readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify({
  svg: exportDiagramSvg(graph, { agents: agents || [] }),
  text: exportDiagramText(graph, { agents: agents || [] }),
}));
"""


@pytest.fixture(scope="module")
def diagram_export(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("diagram-export")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(EXPORT_HARNESS, encoding="utf-8")

    def call(graph: dict, agents: list | None = None):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps({"graph": graph, "agents": agents or []}),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def test_export_svg_renders_the_stored_positions_and_ports(diagram_export):
    graph = {"nodes": [
        {"key": "scan", "kind": "agent", "label": "Scan", "agent_id": "a1",
         "position": {"x": 0, "y": 0}},
        {"key": "report", "kind": "agent", "label": "Report", "agent_id": "a2",
         "position": {"x": 400, "y": 10}},
    ], "edges": [{"from": "scan", "to": "report", "from_port": "right", "to_port": "left"}]}
    svg = diagram_export(graph, agents=[{"id": "a1", "name": "Scanner", "emoji": "🔍"},
                                        {"id": "a2", "name": "Writer"}])["svg"]
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert "var(--" not in svg                       # standalone: no app chrome
    # Stored corners, padded by 20 px so nothing sits on the file's edge.
    assert 'transform="translate(20 20)"' in svg
    assert 'transform="translate(420 30)"' in svg
    assert ">Scan<" in svg and ">Report<" in svg and ">scan<" in svg
    # The arrow leaves the right side of the first card (230, 59) and enters
    # the left side of the second (420, 69) — the stored ports, not a guess.
    assert "M 230 59" in svg and "420 69" in svg
    assert "🔍 Scanner" in svg


def test_export_svg_falls_back_to_the_facing_side_without_ports(diagram_export):
    graph = {"nodes": [
        {"key": "scan", "kind": "agent", "label": "Scan", "position": {"x": 0, "y": 0}},
        {"key": "report", "kind": "agent", "label": "Report", "position": {"x": 0, "y": 200}},
    ], "edges": [{"from": "scan", "to": "report"}]}
    svg = diagram_export(graph)["svg"]
    # Stacked cards (padded by 20): the arrow leaves through the bottom
    # (125, 98) and enters through the top of the lower card (125, 220).
    assert "M 125 98" in svg and "125 220" in svg


def test_export_svg_lays_out_when_nothing_was_stored(diagram_export):
    graph = {"nodes": [
        {"key": "scan", "kind": "agent", "label": "Scan"},
        {"key": "report", "kind": "agent", "label": "Report"},
    ], "edges": [{"from": "scan", "to": "report"}]}
    svg = diagram_export(graph)["svg"]
    assert svg.startswith('<svg ')
    # Two cards (each with its icon group), one arrow between them.
    assert svg.count('transform="translate(') == 4
    assert ">scan<" in svg and ">report<" in svg and "M " in svg


def test_export_svg_escapes_labels_and_draws_group_frames(diagram_export):
    graph = {"nodes": [
        {"key": "scan", "kind": "agent", "label": "<script> & co",
         "position": {"x": 0, "y": 0}},
    ], "edges": [], "groups": [{"name": "Phase 1", "nodes": ["scan"]}]}
    svg = diagram_export(graph)["svg"]
    assert "&lt;script&gt; &amp; co" in svg
    assert ">Phase 1<" in svg


def test_export_text_lists_cards_corners_and_arrow_sides(diagram_export):
    graph = {"nodes": [
        {"key": "scan", "kind": "agent", "label": "Scan", "position": {"x": 0, "y": 0}},
        {"key": "gate", "kind": "decision", "label": "Gate", "position": {"x": 300, "y": 0}},
        {"key": "report", "kind": "agent", "label": "Report", "position": {"x": 600, "y": 10}},
    ], "edges": [
        {"from": "scan", "to": "gate", "from_port": "right", "to_port": "left"},
        {"from": "gate", "to": "report", "condition": "clean"},
    ]}
    text = diagram_export(graph)["text"]
    assert "agent        scan — Scan (x=0, y=0)" in text
    assert "decision     gate — Gate (x=300, y=0)" in text
    assert "scan -> gate  (right -> left)" in text
    # No stored ports: the sides facing each other, and the condition rides along.
    assert "gate -> report  (right -> left)  (clean)" in text


def test_mount_offers_svg_and_text_export():
    source = _source("static/js/views/flow-diagram.js")
    assert 'data-export="svg"' in source
    assert 'data-export="text"' in source
    assert "downloadDiagram(" in source
    assert "exportDiagramSvg(graph, { agents, positions })" in source
    assert "exportDiagramText(graph, { agents, positions })" in source


# --- refreshing a stale agent from the run diagram ----------------------------- #
# The diagram is drawn by the browser, so these are source assertions: the
# button, its guards and the run view's wiring must not drift apart.
def _source(relative: str) -> str:
    return (Path(__file__).resolve().parent.parent / "app" / relative).read_text(
        encoding="utf-8")


def test_diagram_renders_a_refresh_button_for_stale_agents_only():
    source = _source("static/js/views/flow-diagram.js")
    # the callback and the staleness set arrive as mount options
    assert "onRefreshAgent = null, staleAgents = new Set()" in source
    # only agent nodes, only stale ones, only when the caller wired the refresh
    assert "const canRefresh = Boolean(onRefreshAgent)" in source
    assert "staleAgents.has(node.agent_id)" in source
    assert 'class="fd-refresh" data-refresh-agent=' in source
    # the click reaches the handler, not the node pick
    assert "host.querySelectorAll('[data-refresh-agent]')" in source
    assert "onRefreshAgent?.(btn.dataset.refreshAgent, btn.dataset.refreshNode)" in source
    # pan and double-click never start from the button
    assert "event.target.closest('.fd-rerun, .fd-refresh')" in source
    assert source.count("event.target.closest('.fd-rerun, .fd-refresh')") == 2


def test_diagram_rerun_matches_backend_is_runnable():
    source = _source("static/js/views/flow-diagram.js")
    # everything except a note, like flows/order.py is_runnable — no 3-kind allowlist
    assert "RERUNNABLE" not in source
    assert "const NOT_RUNNABLE = new Set(['note'])" in source
    assert "const canRerun = Boolean(onRerun) && !NOT_RUNNABLE.has(node.kind || 'agent')" in source


def test_run_view_wires_refresh_to_the_same_handler():
    source = _source("static/js/views/runs.js")
    # one handler for the timeline buttons and the diagram, node key included
    assert "onRefreshAgent: terminal ? (agent_id, node_key) => refreshAgent(agent_id, node_key) : null" in source
    assert "async function refreshAgent(agent_id, node_key)" in source
    assert "btn.onclick = () => refreshAgent(btn.dataset.refreshAgent, btn.dataset.refreshNode)" in source
    # a successful refresh chains into a rerun from the refreshed node
    assert "await rerunFrom(target)" in source
    assert "downstreamOf(graph, target, data.execution_order || []).length" in source
    # an empty rerun plan surfaces feedback instead of silently returning
    assert "if (!keys.length) {" in source
    assert "has nothing to rerun" in source
    # downstreamOf drops note edges before traversal, like flow_edges
    assert "if (!isExecutable(kindOf[edge.from]) || !isExecutable(kindOf[edge.to])) return;" in source
    assert "staleAgents: new Set(staleEntries.map((entry) => entry.entity_id))" in source
    assert "data-refresh-agent" in source
    assert "id=\"update-all-agents\"" in source
    assert "api.post(`/api/flow-runs/${runId}/agents/${agent_id}/refresh`)" in source
    assert "api.post(`/api/flow-runs/${runId}/agents/refresh-all`)" in source
    # a stale chip says so, like the flow version chip does
    assert "${agentDef.stale ? ', changed since' : ''}" in source


def test_refresh_button_has_diagram_styles():
    css = _source("static/css/style.css")
    assert ".fd-refresh {" in css
    assert ".fd-node:hover .fd-refresh" in css
