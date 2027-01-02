"""The notification form: it saves only what differs, and says in one line what is in force."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from app.services.notifications import detect_format

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
HARNESS = """
import { readFileSync } from 'node:fs';
import { said, ruleWords, stepNotify, ruleFields } from './js/notify-rules.js';
import { kindOf } from './js/views/settings-notify.js';
const { call, args } = JSON.parse(readFileSync(0, 'utf8'));
const fns = { said, ruleWords, stepNotify, ruleFields, kindOf };
try { process.stdout.write(JSON.stringify({ ok: fns[call](...args) })); }
catch (err) { process.stdout.write(JSON.stringify({ error: err.message })); }
"""
CHANNELS = [{"id": i, "name": i.upper(), "enabled": True} for i in "abc"]
BASE = {"start": False, "end": "always", "step_start": False, "step_end": "never", "chat_end": "never"}


@pytest.fixture(scope="module")
def js(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("notify")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def run(call: str, *args):
        out = subprocess.run(["node", "harness.mjs"], cwd=workdir, text=True, capture_output=True,
                             input=json.dumps({"call": call, "args": args}), check=True).stdout
        answer = json.loads(out)
        if "error" in answer:
            raise ValueError(answer["error"])
        return answer.get("ok")
    return run


def form(**over):
    return {**{k: v for k, v in BASE.items() if k != "chat_end"}, "channels": ["a", "b", "c"],
            "step_channels": None, "decision_channels": None, **over}


def test_only_what_differs_is_saved(js):
    assert js("said", form(), BASE, CHANNELS) == {}
    assert js("said", form(start=True, channels=["b"]), BASE, CHANNELS) == {"start": True, "channels": ["b"]}
    above = {**BASE, "start": True, "channels": ["b"]}
    assert js("said", form(start=True, channels=["b"]), above, CHANNELS) == {}
    assert js("said", form(channels=["c", "b", "a"]), above, CHANNELS) == {
        "start": False, "channels": ["c", "b", "a"]}


def test_own_channels_of_steps_and_questions_can_be_taken_back(js):
    assert js("said", form(step_channels=["c"]), BASE, CHANNELS) == {"step_channels": ["c"]}
    above = {**BASE, "step_channels": ["c"], "decision_channels": ["a"]}
    assert js("said", form(channels=["b"]), above, CHANNELS) == {
        "channels": ["b"], "step_channels": ["b"], "decision_channels": ["a", "b", "c"]}


def test_telling_nobody_is_refused(js):
    with pytest.raises(ValueError, match="at least one channel"):
        js("said", form(channels=[]), BASE, CHANNELS)
    assert js("said", form(channels=[], end="never"), BASE, CHANNELS) == {"end": "never"}


def test_the_rule_in_one_line(js):
    assert js("ruleWords", BASE, CHANNELS, "run") == "end → all channels"
    assert js("ruleWords", {**BASE, "start": True, "end": "failed", "channels": ["a", "b"]},
              CHANNELS, "run") == "start, end if it fails → A, B"
    assert js("ruleWords", {**BASE, "end": "never"}, CHANNELS, "run") == "only questions"


def test_a_decision_step_has_nothing_to_tell(js):
    assert js("stepNotify", {"kind": "decision"}, CHANNELS) == ""
    assert "fc-tell-start" in js("stepNotify", {"kind": "script"}, CHANNELS)
    approval = js("stepNotify", {"kind": "approval", "notify": {"channels": ["b"]}}, CHANNELS)
    assert "fc-tell-start" not in approval and 'value="b" checked' in approval
    assert js("stepNotify", {"kind": "script"}, []) == ""


@pytest.mark.parametrize("url", [
    "https://ntfy.sh/t", "https://ntfy.home.lan/t", "https://hooks.slack.com/services/x",
    "https://discord.com/api/webhooks/1/x", "https://discord.com/x", "https://example.org/h"])
def test_the_page_recognises_an_address_like_the_server(js, url):
    assert js("kindOf", url) == detect_format(url)
