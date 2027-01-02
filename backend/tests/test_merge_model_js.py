"""The merge resolver's decisions, checked through node.

Runs `static/js/views/merge-model.js` — the part that turns a human's line
picks into the file that gets saved. Like `test_reorder_js.py`, the browser
module is copied next to a small harness and executed by node.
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
import * as model from './js/views/merge-model.js';

const { text, steps } = JSON.parse(readFileSync(0, 'utf8'));
const blocks = model.parseHunks(text);
let picks = {};
const out = { blocks, hunks: model.countHunks(blocks), results: [] };
for (const step of steps || []) {
  if (step.reset) { picks = {}; }
  if (step.pick) {
    const block = blocks.filter((b) => b.type === 'conflict')[step.pick.hunk];
    picks[step.pick.hunk] = model.pickFor(block, step.pick.choice);
  }
  if (step.line) {
    const block = blocks.filter((b) => b.type === 'conflict')[step.line.hunk];
    picks[step.line.hunk] = model.toggleLine(block, picks[step.line.hunk],
      step.line.side, step.line.index);
  }
  if (step.side) {
    const block = blocks.filter((b) => b.type === 'conflict')[step.side.hunk];
    picks[step.side.hunk] = model.toggleSide(block, picks[step.side.hunk],
      step.side.side);
  }
  if (step.move) {
    const block = blocks.filter((b) => b.type === 'conflict')[step.move.hunk];
    picks[step.move.hunk] = model.moveResultLine(block, picks[step.move.hunk],
      step.move.index, step.move.delta);
  }
  if (step.remove) {
    const block = blocks.filter((b) => b.type === 'conflict')[step.remove.hunk];
    picks[step.remove.hunk] = model.removeResultLine(block, picks[step.remove.hunk],
      step.remove.index);
  }
  if (step.manual !== undefined) {
    picks[step.manual.hunk] = model.setManualHunk(step.manual.text);
  }
  const built = model.buildResult(blocks, picks);
  const states = blocks.filter((b) => b.type === 'conflict')
    .map((b, i) => model.describePick(b, picks[i]));
  out.results.push({ text: built.text, open: built.open, states });
}
out.final = model.buildResult(blocks, picks);
out.diff = model.lineDiff('a\\nb\\nc', 'a\\nX\\nc\\nY');
out.wordDiff = model.diffWords('return {"mode": "zażółć", "n": 1}', 'return {"mode": "gęślą", "n": 2}');
out.wordDiffUnrelated = model.diffWords('import os', 'completely different sentence here');
out.sbs = model.buildSideBySideDiff('a\\nb\\n', 'a\\nB\\nc\\n');
out.far = (() => {
  // Two changes far apart in a long file, in a stretch too long to compare line with line.
  const a = Array.from({ length: 5000 }, (_, i) => (i % 3 ? `line ${i}` : '}'));
  const b = [...a]; b.splice(4000, 0, 'new'); b[16] = 'changed';
  const ops = model.diffLines(a, b);
  const side = (drop, key) => ops.filter((o) => o.type !== drop).map((o) => o[key]);
  const counts = (ops2) => ops2.filter((o) => o.type !== 'eq').length;
  const shuffled = [...a.slice(2500), ...a.slice(0, 2500)];
  const moved = model.diffLines(a, shuffled);
  return { changed: counts(ops), a: side('add', 'aIdx').every((x, i) => x === i), b: side('del', 'bIdx').every((x, i) => x === i),
    same: ops.filter((o) => o.type === 'eq').every((o) => a[o.aIdx] === b[o.bIdx]),
    moved: counts(moved) <= 5000 && moved.filter((o) => o.type !== 'del').map((o) => o.bIdx).every((x, i) => x === i),
    nothing: model.diffLines(Array(900).fill('x'), Array(900).fill('y')).length };
})();
out.forLines = (() => {
  const block = { type: 'conflict', ours: ['a'], theirs: ['b'], base: null };
  return [['a'], ['b'], ['a', 'b'], ['a b'], []].map((lines) => {
    const pick = model.pickForLines(block, lines);
    return [model.isDecided(pick), model.describePick(block, pick), model.hunkResult(block, pick)];
  });
})();
out.enriched = model.enrichHunkBases(blocks, 'top\\nbase line\\nmiddle\\nbase two\\nbottom\\n');
process.stdout.write(JSON.stringify(out));
"""

MERGE = """top
<<<<<<< HEAD
ours one
ours two
=======
theirs one
>>>>>>> feat/run
middle
<<<<<<< HEAD
only ours
=======
only theirs
>>>>>>> feat/run
bottom
"""

DIFF3 = """<<<<<<< HEAD
ours line
||||||| merged common ancestor
base line
=======
theirs line
>>>>>>> feat/run
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("merge_model")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def call(**payload):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps(payload), capture_output=True,
                              text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def test_parses_plain_text_and_hunks_in_order(run):
    out = run(text=MERGE)
    kinds = [b["type"] for b in out["blocks"]]
    assert kinds == ["text", "conflict", "text", "conflict", "text"]
    assert out["hunks"] == 2
    first = out["blocks"][1]
    assert first["ours"] == ["ours one", "ours two"]
    assert first["theirs"] == ["theirs one"]
    assert first["oursLabel"] == "HEAD"
    assert first["theirsLabel"] == "feat/run"


def test_diff3_base_section_is_not_mistaken_for_a_side(run):
    out = run(text=DIFF3)
    hunk = out["blocks"][0]
    assert hunk["ours"] == ["ours line"]
    assert hunk["base"] == ["base line"]
    assert hunk["theirs"] == ["theirs line"]


def test_crlf_markers_are_recognised(run):
    out = run(text="<<<<<<< HEAD\r\na\r\n=======\r\nb\r\n>>>>>>> run\r\n")
    assert out["hunks"] == 1
    assert out["blocks"][0]["theirs"] == ["b\r"]


def test_unclosed_hunk_keeps_its_markers_so_saving_is_refused(run):
    out = run(text="before\n<<<<<<< HEAD\nours\n=======\ntheirs\n")
    assert out["hunks"] == 0
    assert "<<<<<<< HEAD" in out["final"]["text"]


def test_open_hunks_block_the_result_until_decided(run):
    out = run(text=MERGE, steps=[{}])
    assert out["results"][0]["open"] == 2
    assert out["final"]["open"] == 2


def test_whole_side_choices(run):
    out = run(text=MERGE, steps=[
        {"pick": {"hunk": 0, "choice": "ours"}},
        {"pick": {"hunk": 1, "choice": "theirs"}},
    ])
    assert out["final"]["open"] == 0
    assert out["final"]["text"].rstrip("\n") == "top\nours one\nours two\nmiddle\nonly theirs\nbottom"


def test_both_keeps_ours_then_theirs(run):
    out = run(text=MERGE, steps=[
        {"pick": {"hunk": 0, "choice": "both"}},
        {"pick": {"hunk": 1, "choice": "both"}},
    ])
    assert out["final"]["text"].rstrip("\n") == (
        "top\nours one\nours two\ntheirs one\nmiddle\nonly ours\nonly theirs\nbottom")


def test_none_is_a_deliberate_decision_not_an_open_hunk(run):
    out = run(text=MERGE, steps=[
        {"pick": {"hunk": 0, "choice": "none"}},
        {"pick": {"hunk": 1, "choice": "ours"}},
    ])
    assert out["final"]["open"] == 0
    assert out["final"]["text"].rstrip("\n") == "top\nmiddle\nonly ours\nbottom"


def test_line_ticks_build_a_custom_selection(run):
    out = run(text=MERGE, steps=[
        {"line": {"hunk": 0, "side": "ours", "index": 1}},
        {"line": {"hunk": 0, "side": "theirs", "index": 0}},
        {"line": {"hunk": 1, "side": "ours", "index": 0}},
        {"line": {"hunk": 1, "side": "ours", "index": 0}},  # untick again
    ])
    # One tick decides a hunk; hunk 0 is decided after its first tick.
    assert out["results"][0]["open"] == 1
    # Hunk 0 keeps only the ticked lines: "ours two" from ours, "theirs one" from theirs.
    assert out["results"][2]["text"].startswith("top\nours two\ntheirs one\nmiddle")
    # Hunk 1 was ticked and unticked: decided on purpose, with nothing left.
    assert out["final"]["open"] == 0
    assert out["final"]["text"].rstrip("\n") == "top\nours two\ntheirs one\nmiddle\nbottom"


def test_unticking_every_line_is_a_decision_that_removes_the_hunk(run):
    out = run(text=MERGE, steps=[
        {"line": {"hunk": 1, "side": "ours", "index": 0}},
        {"line": {"hunk": 1, "side": "ours", "index": 0}},
    ])
    # Hunk 0 is still open, so it contributes nothing yet; hunk 1 is gone.
    assert out["final"]["open"] == 1
    assert out["final"]["text"].rstrip("\n") == "top\nmiddle\nbottom"


def test_reset_reopens_every_hunk(run):
    out = run(text=MERGE, steps=[
        {"pick": {"hunk": 0, "choice": "ours"}},
        {"reset": True},
    ])
    assert out["final"]["open"] == 2


def test_result_never_contains_markers_when_all_decided(run):
    out = run(text=MERGE, steps=[
        {"pick": {"hunk": 0, "choice": "both"}},
        {"pick": {"hunk": 1, "choice": "both"}},
    ])
    assert "<<<<<<<" not in out["final"]["text"]
    assert ">>>>>>>" not in out["final"]["text"]


def test_text_without_hunks_round_trips_exactly(run):
    out = run(text="a\nb\n\n", steps=[])
    assert out["final"]["text"] == "a\nb\n\n"


def test_line_diff_counts_added_and_removed_lines(run):
    out = run(text="")
    assert out["diff"] == {"added": 2, "removed": 1}


def test_toggle_side_preserves_insertion_order_and_toggles_off(run):
    out = run(text=MERGE, steps=[
        {"side": {"hunk": 0, "side": "theirs"}},
        {"side": {"hunk": 0, "side": "ours"}},
        {"side": {"hunk": 0, "side": "theirs"}},
    ])
    assert out["results"][0]["states"][0] == "theirs"
    assert out["results"][1]["states"][0] == "both-reverse"
    assert out["results"][1]["text"].startswith("top\ntheirs one\nours one\nours two\nmiddle")
    assert out["results"][2]["states"][0] == "ours"
    assert out["results"][2]["text"].startswith("top\nours one\nours two\nmiddle")


def test_move_and_remove_result_lines(run):
    out = run(text=MERGE, steps=[
        {"pick": {"hunk": 0, "choice": "both"}},
        {"move": {"hunk": 0, "index": 2, "delta": -1}},
        {"remove": {"hunk": 0, "index": 0}},
    ])
    assert out["results"][1]["text"].startswith("top\nours one\ntheirs one\nours two\nmiddle")
    assert out["results"][2]["text"].startswith("top\ntheirs one\nours two\nmiddle")
    assert out["results"][2]["states"][0] == "custom"


def test_manual_hunk_edit_and_empty_removal(run):
    out = run(text=MERGE, steps=[
        {"manual": {"hunk": 0, "text": "custom A\ncustom B"}},
        {"manual": {"hunk": 1, "text": ""}},
    ])
    assert out["final"]["open"] == 0
    assert out["final"]["text"].rstrip("\n") == "top\ncustom A\ncustom B\nmiddle\nbottom"
    assert out["results"][1]["states"] == ["manual", "manual"]


def test_pick_base_reverts_diff3_hunk(run):
    out = run(text=DIFF3, steps=[{"pick": {"hunk": 0, "choice": "base"}}])
    assert out["results"][0]["states"][0] == "base"
    assert out["final"]["text"].rstrip("\n") == "base line"


def test_word_diff_handles_unicode_and_unrelated_cutoff(run):
    out = run(text="")
    changed_a = [p["text"] for p in out["wordDiff"]["aParts"] if p["changed"]]
    changed_b = [p["text"] for p in out["wordDiff"]["bParts"] if p["changed"]]
    assert changed_a == ["zażółć", "1"]
    assert changed_b == ["gęślą", "2"]
    assert out["wordDiffUnrelated"]["similar"] is False


def test_enrich_hunk_bases_derives_stage1_ancestor(run):
    out = run(text=MERGE)
    hunks = [b for b in out["enriched"] if b["type"] == "conflict"]
    assert hunks[0]["base"] == ["base line"]
    assert hunks[0]["baseStart"] == 2
    assert hunks[0]["derivedBase"] is True
    assert hunks[1]["base"] == ["base two"]
    assert hunks[1]["baseStart"] == 4


def test_side_by_side_diff_drops_trailing_newline_phantom_row(run):
    out = run(text="")
    assert out["sbs"]["added"] == 2
    assert out["sbs"]["removed"] == 1
    assert len(out["sbs"]["rows"]) == 3


def test_build_file_model_highlights_auto_merged_changes_and_line_numbers(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    shutil.copytree(JS_DIR, tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    script = tmp_path / "check_model.mjs"
    script.write_text("""
import { buildFileModel } from './js/views/merge-model.js';
const base = 'a\\nb\\nchanged_o\\nc\\nchanged_t\\nd\\n';
const ours = 'a\\nb\\nchanged_o_NEW\\nc\\nchanged_t\\nd_ours\\n';
const theirs = 'a\\nb\\nchanged_o\\nc\\nchanged_t_NEW\\nd_theirs\\n';
const current = 'a\\nb\\nchanged_o_NEW\\nc\\nchanged_t_NEW\\n<<<<<<< HEAD\\nd_ours\\n=======\\nd_theirs\\n>>>>>>> run\\n';
const model = buildFileModel({ base, ours, theirs, current });
process.stdout.write(JSON.stringify(model));
""", encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    model = json.loads(proc.stdout)
    runs = model["blocks"][0]["runs"]
    changed_origins = [r["origin"] for r in runs if r["isChange"]]
    assert changed_origins == ["ours", "theirs"]
    hunk = model["blocks"][1]
    assert hunk["oursStart"] == 6
    assert hunk["theirsStart"] == 6
    assert hunk["base"] == ["d"]


def test_changes_far_apart_do_not_swallow_the_lines_between_them(run):
    far = run(text=MERGE)["far"]
    assert far == {"changed": 3, "a": True, "b": True, "same": True, "moved": True, "nothing": 1800}


def test_lines_from_the_helper_become_an_ordinary_decision(run):
    assert run(text=MERGE)["forLines"] == [
        [True, "ours", ["a"]], [True, "theirs", ["b"]], [True, "both", ["a", "b"]],
        [True, "manual", ["a b"]], [True, "none", []]]
