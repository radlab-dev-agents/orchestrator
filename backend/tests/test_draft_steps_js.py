"""The list of steps on a draft card (`static/js/views/draft-steps.js`) through node:
the order, the groups, and the words a condition is shown with."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
DRAFTS = Path(__file__).resolve().parent / "fixtures" / "drafts"

HARNESS = """
import { readFileSync } from 'node:fs';
globalThis.document = { addEventListener() {}, documentElement: { dataset: {} } };
globalThis.window = { addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }) };
globalThis.localStorage = { getItem: () => null, setItem() {} };
const { conditionWords, runOrder, stepProblems, stepSections, stepsHtml, newFolds } = await import('./js/views/draft-steps.js');
const input = JSON.parse(readFileSync(0, 'utf8'));
let result;
if (input.op === 'words') result = input.list.map(([c, from]) => conditionWords(c, from));
else {
  const run = runOrder(input.draft);
  result = {
    order: run.order, back: [...run.back].map((e) => [e.from, e.to]),
    edges: run.edges.map((e) => [e.from, e.to]),
    sections: stepSections(run.order, input.draft.groups).map(({ name, keys }) => [name, keys]),
    html: stepsHtml({ run, groups: input.draft.groups, folds: newFolds(run.order.length),
      problems: stepProblems(run.order, input.messages || []), labelOf: (k) => k, refOf: () => 'Claude',
      metaOf: () => ({ icon: 'agent', color: 'red', kind: 'agent' }), bodyOf: () => '' }),
  };
}
process.stdout.write(JSON.stringify(result));
"""


@pytest.fixture(scope="module")
def steps_js(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("draft-steps")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def call(payload: dict):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")], input=json.dumps(payload),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def draft(edges, groups=None):
    """Repairs are declared before their checks, as models like to write them."""
    keys = []
    for start, end, *_ in edges:
        keys += [key for key in (start, end) if key not in keys]
    return {"nodes": [{"key": key, "kind": "agent"} for key in sorted(keys)], "groups": groups or [],
            "edges": [{"from": e[0], "to": e[1], "condition": e[2] if len(e) > 2 else "on_success"} for e in edges]}


LOOPS = draft([
    ("start", "a_make"), ("start", "b_make"),
    ("a_make", "a_verify"), ("a_fix", "a_verify"), ("a_verify", "tests", "ok"), ("a_verify", "a_fix", "bad"),
    ("b_make", "b_verify"), ("b_fix", "b_verify"), ("b_verify", "tests", "ok"), ("b_verify", "b_fix", "bad"),
    ("tests", "review"), ("tests", "repair", "on_failure"), ("repair", "tests"),
    ("review", "commit", "ok"), ("review", "repair", "bad"),
], groups=[{"name": "Branch A", "nodes": ["a_make", "a_verify", "a_fix"]}])


def test_steps_are_listed_as_they_run(steps_js):
    result = steps_js({"draft": LOOPS})
    assert result["order"] == ["start", "a_make", "a_verify", "a_fix", "b_make", "b_verify", "b_fix",
                               "tests", "review", "repair", "commit"]
    assert sorted(result["back"]) == [["a_fix", "a_verify"], ["b_fix", "b_verify"], ["repair", "tests"]]
    assert result["sections"][:3] == [["", ["start"]], ["Branch A", ["a_make", "a_verify", "a_fix"]],
                                      ["", ["b_make", "b_verify", "b_fix", "tests", "review", "repair", "commit"]]]


@pytest.mark.parametrize("path", sorted(DRAFTS.glob("*.json")), ids=lambda p: p.stem)
def test_nothing_is_listed_before_what_it_waits_for(steps_js, path):
    data = json.loads(path.read_text(encoding="utf-8"))
    data = data.get("draft", data)
    result = steps_js({"draft": data})
    order = result["order"]
    steps = {str(n["key"]) for n in data["nodes"] if n.get("kind") != "note" and n.get("key")}
    assert steps <= set(order) and len(order) == len(set(order))
    for edge in result["edges"]:
        assert edge in result["back"] or order.index(edge[0]) < order.index(edge[1]), edge


def test_a_loop_nothing_leads_to_is_listed(steps_js):
    assert steps_js({"draft": draft([("a", "b"), ("b", "a", "bad")])})["order"] == ["a", "b"]


def test_conditions_in_plain_words(steps_js):
    cases = {
        ("", "v"): "", ("always", "v"): "", ("on_success", "v"): "if done", ("on_failure", "v"): "if failed",
        ("default", "v"): "otherwise",
        ("nodes.v.output.passed == True", "v"): "if passed",
        ("nodes.v.output.passed == False", "v"): "if not passed",
        ("nodes.v.output.passed != true", "v"): "if not passed",
        ("nodes.v.output.needs_work", "v"): "if needs work",
        ("not nodes.v.output.passed", "v"): "if not passed",
        ("nodes.v.output.verdict == 'fix'", "v"): "if verdict is fix",
        ("nodes.v.output.score >= 7", "v"): "if score >= 7",
    }
    # Somebody else's result, or more than one check: as typed, nothing is left out.
    for typed in ("nodes.other.output.passed == True", "nodes.v.output.passed == True and nodes.v.output.score > 3",
                  "not nodes.v.output.score > 3", "approved"):
        cases[(typed, "v")] = typed
    assert steps_js({"op": "words", "list": [list(key) for key in cases]}) == list(cases.values())


def test_a_long_list_starts_folded_and_marks_the_steps_with_a_problem(steps_js):
    html = steps_js({"draft": LOOPS, "messages": ["node 'a_fix': no agent assigned"]})["html"]
    assert 'class="draft-list folded"' in html
    assert html.count("draft-row has-issue") == 1 and html.count("draft-group has-issue") == 1
    assert "no agent assigned" in html
    short = steps_js({"draft": draft([("a", "b")])})["html"]
    assert "folded" not in short and "has-issue" not in short
