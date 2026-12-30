"""The coloured diff (`static/js/diff-view.js`): no line lost, none misread."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

HARNESS = """
import { readFileSync } from 'node:fs';
import { parsePatch, patchHtml, statHtml } from './js/diff-view.js';
const text = readFileSync(0, 'utf8');
process.stdout.write(JSON.stringify(
  { files: parsePatch(text), patch: patchHtml(text), stat: statHtml(text) }));
"""


@pytest.fixture(scope="module")
def view(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("diff_view")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def call(text):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")], input=text,
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def test_lines_are_numbered_and_changed_words_marked(view):
    out = view("diff --git a/x.py b/x.py\nindex 1..2 100644\n--- a/x.py\n+++ b/x.py\n"
               "@@ -19,3 +19,4 @@ def f():\n a\n-from .common import _log\n"
               "+from .common import _log, more\n+new\n b\n")
    (file,) = out["files"]
    assert (file["path"], file["status"], file["add"], file["del"]) == ("x.py", "modified", 2, 1)
    assert [(r["kind"], r.get("old"), r.get("no")) for r in file["rows"]] == [
        ("hunk", None, None), ("ctx", 19, 19), ("del", 20, None), ("add", None, 20),
        ("add", None, 21), ("ctx", 21, 22)]
    assert "dv-add-word" in out["patch"]


def test_removed_line_that_looks_like_a_header_stays_a_line(view):
    out = view("diff --git a/q.sql b/q.sql\n--- a/q.sql\n+++ b/q.sql\n"
               "@@ -1,2 +1,2 @@\n--- old comment\n-x\n+++ counter\n+y\n")
    (file,) = out["files"]
    assert [r["text"] for r in file["rows"][1:]] == ["-- old comment", "x", "++ counter", "y"]


@pytest.mark.parametrize("glue", ["\n", ""])
def test_untracked_files_without_hunks(view, glue):
    """Patches stored earlier have the next file glued to the last line."""
    out = view("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n"
               f"--- /dev/null\n+++ b/n1\n+one\n+two{glue}--- /dev/null\n+++ b/n2\n+three")
    assert [(f["path"], f["status"], f["add"], f["del"]) for f in out["files"]] == [
        ("x", "modified", 1, 1), ("n1", "added", 2, 0), ("n2", "added", 1, 0)]


def test_new_deleted_renamed_and_binary(view):
    out = view("diff --git a/n b/n\nnew file mode 100644\nindex 0..1\n--- /dev/null\n+++ b/n\n"
               "@@ -0,0 +1 @@\n+a\n\\ No newline at end of file\n"
               "diff --git a/d b/d\ndeleted file mode 100644\n--- a/d\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\n"
               "diff --git a/o b/r\nsimilarity index 100%\nrename from o\nrename to r\n"
               "diff --git a/i.png b/i.png\nindex 1..2 100644\nBinary files a/i.png and b/i.png differ\n")
    assert [(f["path"], f["status"]) for f in out["files"]] == [
        ("n", "added"), ("d", "deleted"), ("r", "renamed"), ("i.png", "modified")]
    assert "Binary files" in out["patch"]


def test_html_in_the_code_is_escaped(view):
    text = ("diff --git a/<b>x b/<b>x\n--- a/<b>x\n+++ b/<b>x\n@@ -1 +1 @@ <script>\n"
            "-<img src=x> one\n+<img src=x> two\n")
    out = view(text)
    for html in (out["patch"], out["stat"]):
        assert "<img" not in html and "<script" not in html and "<b>x" not in html


def test_merge_summary(view):
    html = view("Merge made by the 'ort' strategy.\n a/x.py | 22 ++++--\n a/new.py | 3 +++\n"
                " i.png | Bin 0 -> 12 bytes\n"
                " 2 files changed, 7 insertions(+), 2 deletions(-)\n create mode 100644 a/new.py\n")["stat"]
    assert '<span class="dv-plus">++++</span><span class="dv-minus">--</span>' in html
    assert html.count('is-added">a/new.py') == 2
    assert '<span class="dv-minus">2 deletions(-)</span>' in html
