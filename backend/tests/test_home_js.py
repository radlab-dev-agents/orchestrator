"""The words and the arithmetic behind Home and the Dashboard, run through node."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

HARNESS = """
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
const words = await import('./js/schedule-words.js');
const model = await import('./js/dashboard-model.js');
const { runProgress } = await import('./js/work-rows.js');
const ids = (tiles) => tiles.map((t) => t.id).join(' ');
const now = new Date(2026, 4, 4, 10, 0).getTime();          // a Monday
const later = (minutes) => words.untilWords(new Date(now + minutes * 60000).toISOString(), now);
const t = [{ id: 'a', type: 'note', size: 1, options: {} }, { id: 'b', type: 'runs', size: 1, options: {} },
  { id: 'c', type: 'cost', size: 1, options: {} }];
const step = (label, status) => ({ label, status });
const out = {
  cron: ['0 2 * * *', '30 16 * * 5', '0 9 * * 1-5', '0 8 * * 1,4', '0 7 * * 0', '0 6 1 * *', '*/15 * * * *', '*/7 * * * *',
    '5 * * * *', '0 * * * *', '* * * * *', '0 0 1 1 *', '0 9 1 * 1', '0 9-17 * * *', 'junk'].map((c) => words.cronWords(c)),
  zone: words.cronWords('0 2 * * *', 'Europe/Warsaw'),
  until: [0.5, 12, 59.5, 90, 300, 16 * 60, 3 * 24 * 60, 30 * 24 * 60].map(later),
  start: words.startWords({ kind: 'flow_run', source_flow_name: 'Build', source_outcome: 'failed' }),
  defaults: ids(model.defaultTiles()),
  defaultsAreKnown: model.defaultTiles().every((x) => model.TILES[x.type]),
  clean: model.cleanTiles([{ id: 'x', type: 'gone', size: 1 }, { id: 'a', type: 'note', size: 9 }, { id: 'a', type: 'note' },
    { id: 'c1', type: 'cost' }, { id: 'c2', type: 'cost' }, null, { id: 'n2', type: 'note', size: 2, options: { text: 'hi' } }]),
  cleanNothing: ids(model.cleanTiles(null)) === ids(model.defaultTiles()),
  cleanEmpty: model.cleanTiles([]).length,
  moved: [model.moveTile(t, 'c', 'a'), model.moveTile(t, 'a', null), model.moveTile(t, 'a', 'c'), model.moveTile(t, 'x', 'a')].map(ids),
  nudged: [model.nudgeTile(t, 'b', -1), model.nudgeTile(t, 'a', -1), model.nudgeTile(t, 'b', 1)].map(ids),
  added: [model.addTile(t, 'note', 'b', 'n'), model.addTile(t, 'cost', null, 'n'), model.addTile(t, 'flow', null, 'n')].map(ids),
  addable: model.addable(t).includes('note') && !model.addable(t).includes('cost'),
  resized: model.changeTile(t, 'b', { size: '3' })[1].size,
  untouched: ids(t),
  progress: runProgress({ status: 'running', steps: [step('A', 'succeeded'), step('<B>', 'running'), step('C', 'waiting'), step('D', 'pending')] }),
  queued: runProgress({ status: 'pending', steps: [] }),
  long: runProgress({ status: 'running', steps: Array.from({ length: 30 }, () => step('x', 'pending')) }).bars,
};
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("home")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_a_schedule_in_plain_words(out):
    assert out["cron"] == [
        "Every day at 02:00", "Every Friday at 16:30", "Monday to Friday at 09:00",
        "Every Monday, Thursday at 08:00", "Every Sunday at 07:00", "On day 1 of the month at 06:00",
        "Every 15 minutes", "Schedule */7 * * * *", "Every hour at :05", "Every hour", "Every minute",
        # What has no short name stays as typed, never a wrong sentence.
        "Schedule 0 0 1 1 *", "Schedule 0 9 1 * 1", "Schedule 0 9-17 * * *", "Schedule junk"]
    assert out["zone"] == "Every day at 02:00 (Europe/Warsaw)"
    assert out["start"] == "When Build fails"


def test_how_long_until_it_starts(out):
    assert out["until"] == ["in a minute", "in 12 min", "in 1 h", "in 2 h", "in 5 h",
                            "Tue 02:00", "Thu 10:00", "Jun 3 10:00"]


def test_saved_tiles_are_read_with_care(out):
    assert [(t["id"], t["size"]) for t in out["clean"]] == [("a", 3), ("c1", 1), ("n2", 2)]
    assert out["clean"][2]["options"] == {"text": "hi"}
    assert out["defaultsAreKnown"] and out["cleanNothing"]
    assert out["cleanEmpty"] == 0                     # emptied on purpose


def test_tiles_are_moved_added_and_resized(out):
    assert out["moved"] == ["c a b", "b c a", "b a c", "a b c"]
    assert out["nudged"] == ["b a c", "a b c", "a c b"]
    assert out["added"] == ["a n b c", "a b c", "a b c n"]        # the cost is there already
    assert out["addable"] and out["resized"] == 3
    assert out["untouched"] == "a b c"


def test_how_far_a_run_got(out):
    assert out["progress"]["words"] == "Step 2 of 4 · <B> · C waits for you"
    assert out["progress"]["waits"] is True
    assert "&lt;B&gt;" in out["progress"]["bars"] and "<B>" not in out["progress"]["bars"]
    assert out["queued"]["words"] == "waits for its turn"
    assert out["long"] == ""                          # too many steps for bars
