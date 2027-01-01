"""What a chat shows of an agent's work (`views/turn-work.js`, `patch.js`) through node."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

HARNESS = """
import { readFileSync } from 'node:fs';
globalThis.document = { addEventListener() {}, documentElement: { dataset: {} } };
globalThis.window = { addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }) };
globalThis.localStorage = { getItem: () => null, setItem() {} };
const work = await import('./js/views/turn-work.js');
const input = JSON.parse(readFileSync(0, 'utf8'));
const opened = new Set(input.opened || []);
const out = {
  describe: (i) => i.cards.map((c) => { const d = work.describeTool(c, i.roots); return [d.verb, d.text, d.more]; }),
  summary: (i) => work.workSummary(i.parts, i.roots),
  group: (i) => work.groupWork(i.flow).map((x) => (x.kind === 'work' ? x.parts.map((p) => p.key) : x.kind)),
  html: (i) => work.workHtml(i.parts.map((p, n) => ({ ...p, key: `${p.think ? 'r' : 't'}${n}` })),
    { isOpen: (k, usual = false) => opened.has(k) || usual, roots: [], live: i.live, thinkHtml: (t) => `[${t.text}]` }),
  now: (i) => work.nowHtml(i.flow),
  clock: (i) => i.ms.map((ms) => work.clock(0, ms)),
}[input.op](input);
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("turn-work")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def call(op: str, **payload):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")], input=json.dumps({"op": op, **payload}),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return call


def tool(name, given=None, result="ok", **extra):
    return {"tool": name, "input": given, "result": result, "isError": False, **extra}


COPY = "/home/me/.syqenza/worktrees/0b8d49d4/01f694bc-bf7c-46a7-81c6-210d6e095b3c"


def test_calls_of_every_engine_in_words(work):
    cards = [
        tool("Bash", {"command": "git status", "description": "See what changed"}),
        tool("shell", {"command": ["bash", "-lc", "ls"]}),                          # Codex
        tool("run_shell_command", {"command": "ls"}),                               # Gemini, Qwen
        tool("Read", {"file_path": f"{COPY}/app/a.py", "offset": 300, "limit": 20}),
        tool("read_file", {"absolute_path": "/p/app/b.py"}),
        tool("Edit", {"file_path": "/elsewhere/c.py"}),
        tool("Grep", {"pattern": "def x", "path": "/p/app"}),
        tool("mcp__github__list_issues", {"repo": "r"}),
        tool("TodoWrite", {"todos": []}), tool("strange"), tool(None, "just text"),
    ]
    assert work("describe", cards=cards, roots=["/p", None, ""]) == [
        ["Ran", "See what changed", "git status"], ["Ran", "bash -lc ls", ""], ["Ran", "ls", ""],
        ["Read", "app/a.py", "lines 300\u2013319"], ["Read", "app/b.py", ""], ["Changed", "/elsewhere/c.py", ""],
        ["Searched", "def x", "in app"], ["Used", "github: list_issues", "r"],
        ["Updated its plan", "", ""], ["Used", "strange", ""], ["Used", "tool", "just text"]]


def test_summary_counts_files_once(work):
    cards = [tool("Bash", {"command": "a"}), tool("Read", {"file_path": "x"}),
             tool("Read", {"file_path": "x", "offset": 9}), tool("Bash", {"command": "b"})]
    parts = [{"card": card} for card in cards]
    assert work("summary", parts=parts) == "Ran 2 commands, read 1 file"
    assert work("summary", parts=[{"think": {}}, *parts]) == "Thought, ran 2 commands, read 1 file"


def test_all_between_two_texts_is_one_group(work):
    call = {"kind": "tool", "card": tool("Bash")}
    flow = [{"kind": "text"}, call, call, {"kind": "think", "step": 0}, call, {"kind": "text"},
            {"kind": "notice"}, call]
    assert work("group", flow=flow) == ["text", ["t0", "t1", "r0", "t2"], "text", "notice", ["t3"]]


def test_a_group_shows_failures_and_keeps_what_was_opened(work):
    cards = [tool("Bash", {"command": "a <b>"}), tool("Bash", {"command": "pytest"}, "boom", isError=True)]
    parts = [{"card": cards[0]}, {"card": cards[1]}, {"think": {"text": "hm"}}]
    html = work("html", parts=parts, opened=["t1"])
    assert "1 failed" in html and html.count(">failed<") == 1
    assert 'data-fold="w-t0" open' in html and 'data-fold="t1" open' in html and 'data-fold="t0">' in html
    assert "$ a &lt;b&gt;" in html and "[hm]" in html and "{" not in html
    assert 'data-fold="w-t0">' in work("html", parts=parts, live=True)         # folded while it grows
    assert "w-t0" not in work("html", parts=parts[:1])                    # one call needs no group


def test_the_line_about_what_happens_now(work):
    at = "2027-01-01T10:00:00+00:00"
    running = [{"kind": "tool", "card": tool("Bash", {"command": "pytest"}, None, at=at)}]
    html = work("now", flow=running)
    assert "Running pytest" in html and "data-since=" in html
    assert "Working…" in work("now", flow=[{"kind": "tool", "card": tool("Bash")}])
    thought = work("now", flow=[{"kind": "think", "text": "a < b"}])
    assert "Thinking…" in thought and "a &lt; b" in thought
    assert work("now", flow=[{"kind": "text"}]) == ""
    assert work("clock", ms=[-5000, 42_000, 3_725_000]) == ["0:00", "0:42", "62:05"]
