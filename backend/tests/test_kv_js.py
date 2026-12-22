"""One field per variable instead of JSON: which fields a flow asks for, what they give.

Runs the browser module (`static/js/kv.js`) through node, like `test_turn_flow.py`.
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
import { collect, inputKeys, kvEditor, promptKeys } from './js/kv.js';
import { foldName } from './js/ui.js';

const { call, args } = JSON.parse(readFileSync(0, 'utf8'));
const fns = { collect, inputKeys, kvEditor, promptKeys, foldName };
try {
  process.stdout.write(JSON.stringify({ ok: fns[call](...args) }));
} catch (err) {
  process.stdout.write(JSON.stringify({ error: err.message }));
}
"""


@pytest.fixture(scope="module")
def js(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("kv")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    def run(call: str, *args):
        proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                              input=json.dumps({"call": call, "args": args}),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        if "error" in out:
            raise ValueError(out["error"])
        return out["ok"]

    return run


def test_the_fields_are_the_inputs_the_templates_read(js):
    graph = {
        "nodes": [
            {"prompt": "Do {{ inputs.task }} for {{inputs['client name']}}. See inputs.json."},
            {"command_id": "c1"},
            {"kind": "foreach", "items": "inputs.orders",
             "inputs": {"id": "{{ item }}", "env": "{% if inputs.get('env') %}x{% endif %}"}},
            {"prompt": "{{ nodes.inputs.output }} {{ inputs.upstream.status }} {{ inputs.items() }}"},
        ],
        "edges": [{"condition": "inputs.count > 3"}],
    }
    commands = [{"id": "c1", "command": "deploy {{ inputs.target }}"}]
    assert js("inputKeys", graph, commands) == [
        "task", "client name", "target", "env", "orders", "count"]


def test_text_the_engine_does_not_render_asks_for_nothing(js):
    graph = {"nodes": [
        {"kind": "script", "command": "echo {{ inputs.inline }}"},     # run as written
        {"kind": "approval", "message": "ship {{ inputs.gate }}?"},    # shown as written
        # a command the caller's list lacks: the copy kept on the node answers
        {"kind": "script", "command_id": "gone", "command": "make {{ inputs.goal }}"},
    ]}
    assert js("inputKeys", graph, []) == ["goal"]


def _row(name, text, fixed=False):
    return {"name": name, "text": text, "fixed": fixed}


def test_typed_fields_pass_json_values_and_keep_the_rest_as_text(js):
    rows = [_row("list", '["a", "b"]'), _row("n", "42"), _row("flag", "true"),
            _row("version", "1.50"), _row("code", "007"), _row("tpl", "{{ item }}"),
            _row("text", "two\nlines"), _row("empty", "", fixed=True), _row("", "")]
    assert js("collect", rows, {}, {"typed": True}) == {
        "list": ["a", "b"], "n": 42, "flag": True, "version": "1.50", "code": "007",
        "tpl": "{{ item }}", "text": "two\nlines"}


def test_an_untouched_value_keeps_its_type_and_a_cleared_one_goes(js):
    stored = {"n": "5", "obj": {"a": 1}, "gone": "x", "blank": ""}
    rows = [_row("n", "5", True), _row("obj", '{"a":1}'), _row("gone", "", True),
            _row("blank", "", True)]
    assert js("collect", rows, stored, {"typed": True}) == {
        "n": "5", "obj": {"a": 1}, "blank": ""}


def test_variable_values_stay_text_and_names_are_checked(js):
    assert js("collect", [_row("KEY", "[1]")], {}) == {"KEY": "[1]"}
    for rows, reason in (([_row("bad name", "x")], "letters"),
                         ([_row("A", "1"), _row("A", "2")], "twice"),
                         ([_row("", "value")], "name")):
        with pytest.raises(ValueError, match=reason):
            js("collect", rows, {})


def test_names_with_letters_of_any_alphabet(js):
    graph = {"nodes": [{"prompt": "{{ inputs.język }} {{inputs.żółć_2}} {{ moje_inputs.x }}"},
                       {"prompt": "{{ łinputs.x }} {{ inputs['nazwa klienta'] }}"}]}
    assert js("inputKeys", graph) == ["język", "żółć_2", "nazwa klienta"]
    assert js("promptKeys", "[[JĘZYK]] [[PR]] [[PR]] [[a b]] [[x-y]] [ [z] ]") == ["JĘZYK", "PR"]
    rows = [{"name": "źródło", "text": "a", "fixed": False}]
    assert js("collect", rows) == {"źródło": "a"}


def test_a_run_window_offers_no_new_fields(js):
    assert "data-kv-add" not in js("kvEditor", "x", {"keys": ["a"], "add": False})
    assert "data-kv-add" in js("kvEditor", "x", {"keys": ["a"]})


def test_name_filter_ignores_case_and_polish_accents(js):
    assert js("foldName", "Zażółć GĘŚL Łódź") == "zazolc gesl lodz"
