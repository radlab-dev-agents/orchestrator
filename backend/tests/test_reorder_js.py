"""Reordering steps on the canvas: the drawing keeps its shape, the steps change places.

Runs the browser module (`static/js/views/reorder.js`) through node, like `test_md_js.py`.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from app.flows.order import execution_order

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

HARNESS = """
import { readFileSync } from 'node:fs';
import * as reorder from './js/views/reorder.js';

const { graph, drop, line, steps, order } = JSON.parse(readFileSync(0, 'utf8'));
let out;
if (drop) {
  const plan = reorder.dropOn(graph, ...drop);
  if (plan) reorder.permuteFlow(graph, plan.mapping);
  out = { kind: plan?.kind ?? null, graph, broken: reorder.brokenRefs(graph) };
} else if (line) {
  out = reorder.lineOf(graph, line);
} else {
  const after = reorder.reorderSteps(steps, order);
  out = { steps: after, notes: reorder.triggerNotes(steps, after, (s) => s.flow_id) };
}
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("reorder")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def call(**payload):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")], input=json.dumps(payload),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def graph(keys: str, edges: list[str], **fields) -> dict:
    """`graph("abc", ["ab", "bc"])` — nodes in a column, one edge per pair."""
    nodes = [{"key": key, "kind": "agent", "position": {"x": 0, "y": 100 * i},
              **fields.get(key, {})} for i, key in enumerate(keys)]
    return {"nodes": nodes, "edges": [{"from": a, "to": b, "condition": "on_success"}
                                      for a, b in edges]}


def arrows(result: dict) -> set[str]:
    return {edge["from"] + edge["to"] for edge in result["graph"]["edges"]}


def heights(result: dict) -> dict[str, int]:
    return {node["key"]: node["position"]["y"] for node in result["graph"]["nodes"]}


def test_drop_on_a_step_of_the_same_line_takes_its_place(run):
    before = graph("abcd", ["ab", "bc", "cd"])
    before["edges"][0]["condition"] = "on_failure"

    result = run(graph=before, drop=["d", "b"])

    assert result["kind"] == "move"
    assert arrows(result) == {"ad", "db", "bc"}
    assert heights(result) == {"a": 0, "d": 100, "b": 200, "c": 300}
    # the condition belongs to the arrow, not to the step it led into
    first = next(e for e in result["graph"]["edges"] if e["from"] == "a")
    assert first == {"from": "a", "to": "d", "condition": "on_failure"}
    assert execution_order(result["graph"]) == ["a", "d", "b", "c"]


def test_drop_across_branches_swaps_and_keeps_the_join_in_place(run):
    before = graph("abcde", ["ab", "ac", "bd", "cd", "de"], d={"join": "any"})

    result = run(graph=before, drop=["b", "d"])

    assert result["kind"] == "swap"
    assert arrows(result) == {"ad", "ac", "db", "cb", "be"}
    nodes = {node["key"]: node for node in result["graph"]["nodes"]}
    assert nodes["b"]["join"] == "any" and "join" not in nodes["d"]
    # ties of the run order are broken by node order — that is part of the place too
    assert execution_order(result["graph"]) == ["a", "d", "c", "b", "e"]


def test_dropping_back_restores_the_flow(run):
    before = graph("abcd", ["ab", "bc", "cd"], b={"join": "any"})
    moved = run(graph=before, drop=["a", "c"])["graph"]

    again = run(graph=moved, drop=["a", "b"])["graph"]

    assert again["edges"] == before["edges"]
    assert [n["key"] for n in again["nodes"]] == list("abcd")
    assert [n["position"] for n in again["nodes"]] == [n["position"] for n in before["nodes"]]
    assert again["nodes"][1]["join"] == "any"


@pytest.mark.parametrize("target", ["n", "x"])
def test_a_note_or_an_unconnected_card_is_just_moved(run, target):
    before = graph("abnx", ["ab", "nb"], n={"kind": "note"})

    result = run(graph=before, drop=["a", target])

    assert result["kind"] is None
    assert result["graph"] == before


def test_a_line_ends_at_a_fork_and_at_a_join(run):
    diamond = graph("abcdefg", ["ab", "bc", "bd", "ce", "de", "ef", "fg"])

    assert run(graph=diamond, line="a") == ["a", "b"]
    assert run(graph=diamond, line="c") == ["c"]
    assert run(graph=diamond, line="f") == ["e", "f", "g"]


def test_references_to_steps_that_now_run_later_are_reported(run):
    before = graph("abc", ["ab", "bc"],
                   b={"prompt": "Review {{ nodes.a.output.text }}"},
                   c={"inputs": {"id": "{{ nodes.b.output.id }}"}})
    before["edges"][1]["condition"] = "nodes.a.status == 'succeeded'"

    assert run(graph=before, drop=["c", "c"])["broken"] == []
    broken = run(graph=before, drop=["b", "a"])["broken"]

    assert {(b["reader"], b["ref"]) for b in broken} == {("b", "a")}


def step(flow: str, kind: str, **trigger) -> dict:
    return {"flow_id": flow, "trigger_id": f"t-{flow}", "from_port": "right",
            "to_port": "left", "position": {"x": 0, "y": 0},
            "trigger": {"kind": kind, "enabled": True, **trigger}}


def test_a_plan_keeps_what_starts_each_place(run):
    steps = [step("alpha", "cron", schedule="0 3 * * *", name="nightly"),
             step("beta", "flow_run", source_outcome="succeeded", inputs={"n": "1"}),
             step("gamma", "flow_run", source_outcome="failed")]
    for i, item in enumerate(steps):
        item["position"] = {"x": 0, "y": 100 * i}

    result = run(steps=steps, order=[1, 0, 2])
    first, second, third = result["steps"]

    assert (first["flow_id"], first["trigger_id"]) == ("beta", "t-beta")
    assert first["trigger"]["kind"] == "cron"
    assert first["trigger"]["schedule"] == "0 3 * * *"
    assert first["trigger"]["inputs"] == {"n": "1"}          # the flow's own inputs
    assert first["position"] == {"x": 0, "y": 0}
    assert (second["flow_id"], second["trigger"]["kind"]) == ("alpha", "flow_run")
    assert second["trigger"]["source_outcome"] == "succeeded"
    assert second["trigger"]["schedule"] == ""
    assert third == steps[2]
    assert [note["text"] for note in result["notes"]] == ["The cron schedule now starts “beta”"]


def test_a_moved_webhook_and_a_switched_off_start_are_warned_about(run):
    steps = [step("alpha", "webhook", enabled=False), step("beta", "flow_run")]
    steps[0]["trigger"]["has_secret"] = True        # saved: something may be calling its URL

    notes = run(steps=steps, order=[1, 0])["notes"]

    assert [note["warn"] for note in notes] == [True, True]
    assert "update whoever calls it" in notes[0]["text"]
    assert "the old URL stops working when you save" in notes[0]["text"]
    assert "switched off" in notes[1]["text"]


def test_two_webhooks_trading_places_keep_their_urls(run):
    steps = [step("alpha", "webhook"), step("beta", "webhook")]
    steps[0]["trigger"]["has_secret"] = True

    notes = run(steps=steps, order=[1, 0])["notes"]

    assert "the old URL stays with “alpha”" in notes[0]["text"]


def test_a_webhook_that_has_no_url_yet_moves_without_a_warning(run):
    notes = run(steps=[step("alpha", "webhook"), step("beta", "flow_run")], order=[1, 0])["notes"]

    assert notes == [{"text": "The webhook now starts “beta”", "warn": False}]
