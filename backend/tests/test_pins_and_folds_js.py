"""The pin that is always in sight and the folded parts of "All chats", run through node."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

HARNESS = """
const store = new Map();
globalThis.localStorage = {
  getItem: (key) => (store.has(key) ? store.get(key) : null),
  setItem: (key, value) => store.set(key, String(value)),
};
const { thingMenu } = await import('./js/marks.js');
const { foldedSections } = await import('./js/views/chat-list.js');
const KEY = 'orch_chat_sections_folded';
const out = {
  plain: thingMenu('flow', { id: 'f1', pinned: false }, []),
  pinned: thingMenu('flow', { id: 'f1', pinned: true }, []),
  without: thingMenu('flow', { id: 'f1', pinned: true }, [], { pin: false }),
  first: foldedSections(),
};
store.set(KEY, '{"flow": false, "chats": true}');
out.saved = foldedSections();
store.set(KEY, '{broken');
out.broken = foldedSections();
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("pins_and_folds")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_the_pin_is_there_before_anything_is_pinned(out):
    assert "pin-toggle" in out["plain"]
    assert "is-pinned" not in out["plain"]
    assert 'aria-pressed="false"' in out["plain"]
    assert "pin-toggle small is-pinned" in out["pinned"]
    assert "pin-toggle" not in out["without"]


def test_sections_come_back_the_way_they_were_left(out):
    assert out["first"] == {"flow": True}
    assert out["saved"] == {"flow": False, "chats": True}
    assert out["broken"] == {"flow": True}
