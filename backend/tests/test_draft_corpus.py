"""The draft corpus (`tests/fixtures/drafts/`) — the baseline from plan §5.1.

Every fixture is a shape the Draft-flow contract must handle (chain, deep
chain, decision, repair loop, fan-out, branching, approval, subflow, note,
definitions, groups) or a deliberate failure. Python pins the blocking
errors / warnings; node pins the layout (no overlaps, no unconditional
back-edges, every node placed) through the same `applyLayout` the card
preview and the save use.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.flows.validate import validate_draft

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "drafts"
JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

# fixture -> (error substrings that must appear, warning substrings that must appear)
EXPECTED = {
    "approval-gate": ([], []),
    "bad-condition-expression": (["invalid condition '_secret == 1'"], []),
    "bad-decision-conditions": (["invalid condition", "not a case label"], []),
    "bad-unconditional-cycle": (["no conditional edge"], ["max_iterations"]),
    "bad-unknown-reference": (["no agent assigned", "unknown node"], []),
    "chain-3": ([], []),
    "chain-deep-10": ([], []),
    "decision-gate": ([], []),
    "definitions-agent": ([], []),
    "engine-fields": ([], []),
    "fan-out": ([], []),
    "grouped-flow": ([], []),
    "note-annotation": ([], []),
    "parallel-4": ([], []),
    "parallel-features": ([], []),
    "repair-loop": ([], []),
    "single-step": ([], []),
    "subflow-call": ([], []),
    "warning-only": ([], ["more than 5 words", "'default' outgoing edge",
                          "no output_schema"]),
}

CLEAN = [name for name, (errors, _w) in EXPECTED.items() if not errors]


def _load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def test_corpus_covers_at_least_fifteen_drafts():
    assert len(EXPECTED) >= 15
    assert sorted(p.stem for p in FIXTURES.glob("*.json")) == sorted(EXPECTED)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_corpus_validation_matches_expectation(name):
    errors_wanted, warnings_wanted = EXPECTED[name]
    result = validate_draft(_load(name))
    for wanted in errors_wanted:
        assert any(wanted in e for e in result["errors"]), \
            f"{name}: expected an error containing {wanted!r}, got {result['errors']}"
    for wanted in warnings_wanted:
        assert any(wanted in w for w in result["warnings"]), \
            f"{name}: expected a warning containing {wanted!r}, got {result['warnings']}"
    if not errors_wanted:
        assert result["errors"] == [], f"{name} should be clean: {result['errors']}"


HARNESS = """
import { readFileSync } from 'node:fs';
import { applyLayout, pickBestDraft, validateDraft }
  from './js/views/draft-validate.js';

const input = JSON.parse(readFileSync(0, 'utf8'));
if (input.op === 'layout') {
  const placed = applyLayout(input.draft.nodes, input.draft.edges, { groups: input.draft.groups });
  process.stdout.write(JSON.stringify({ strategy: placed.strategy,
                                        metrics: placed.metrics,
                                        positions: placed.positions }));
} else if (input.op === 'validate') {
  process.stdout.write(JSON.stringify(validateDraft(input.draft)));
} else if (input.op === 'best') {
  process.stdout.write(JSON.stringify(pickBestDraft(input.candidates)));
}
"""


@pytest.fixture(scope="module")
def corpus_js(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("draft-corpus")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def call(payload: dict):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps(payload), capture_output=True,
                              text=True, timeout=120)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


@pytest.mark.parametrize("name", CLEAN)
def test_corpus_layout_places_every_node_without_overlaps(corpus_js, name):
    result = corpus_js({"op": "layout", "draft": _load(name)})
    draft = _load(name)
    assert set(result["positions"]) == {n["key"] for n in draft["nodes"]}
    assert result["metrics"]["overlaps"] == 0
    assert result["metrics"]["unconditionalBackEdges"] == 0
    assert result["metrics"]["fitZoom"] > 0


def test_groups_do_not_overlap_and_parallel_ones_stand_side_by_side(corpus_js):
    draft = _load("parallel-features")
    at = corpus_js({"op": "layout", "draft": draft})["positions"]
    frames = {}
    for group in draft["groups"]:
        xs = [at[key]["x"] for key in group["nodes"]]
        ys = [at[key]["y"] for key in group["nodes"]]
        frames[group["id"]] = (min(xs) - 16, min(ys) - 30, max(xs) + 210 + 16, max(ys) + 78 + 14)
    boxes = list(frames.values())
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]
    features = [frames[key] for key in ("delete", "terminal", "merge", "archive")]
    assert len({box[1] for box in features}) == 1
    assert frames["start"][3] < frames["helper"][1] < features[0][1] < frames["final"][1]


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_corpus_js_validation_agrees_with_python(corpus_js, name):
    # L0-L3 + L5 must block on the same drafts in the card as on the server.
    result = corpus_js({"op": "validate", "draft": _load(name)})
    errors_wanted, _ = EXPECTED[name]
    assert bool(result["errors"]) == bool(errors_wanted), \
        f"{name}: JS errors {result['errors']} vs expected {errors_wanted}"


def test_pick_best_draft_prefers_fewest_errors_then_latest(corpus_js):
    candidates = [
        {"uid": "t1:0", "errors": 2, "warnings": 0},
        {"uid": "t2:0", "errors": 1, "warnings": 3},
        {"uid": "t3:0", "errors": 1, "warnings": 1},
        {"uid": "t4:0", "errors": 1, "warnings": 1},
    ]
    assert corpus_js({"op": "best", "candidates": candidates}) == "t4:0"
    assert corpus_js({"op": "best", "candidates": []}) is None
