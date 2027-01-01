"""Parity guard: the JS draft validator must block on exactly what the Python one does.

`static/js/views/draft-validate.js` (`validateDraft`) is the client mirror of
`app.flows.validate.validate_draft` — the card shows blocking errors before a
save, the server refuses on the same set. The two implementations are written
independently (the JS condition check is a heuristic; the Python one is a real
AST parse), so a rule added or tightened on one side drifts silently unless
something runs both over the same inputs.

This module runs both over every fixture in `tests/fixtures/drafts/` and
asserts the *blocking* error sets agree exactly — same messages, same
multiplicity, order aside. Warnings are deliberately not compared: they never
block a save and the two lint tiers are free to differ in phrasing and detail.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.flows.validate import validate_draft

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "drafts"
JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

FIXTURE_NAMES = sorted(p.stem for p in FIXTURES.glob("*.json"))

HARNESS = """
import { readFileSync } from 'node:fs';
import { validateDraft } from './js/views/draft-validate.js';
const input = JSON.parse(readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(input.drafts.map((draft) => validateDraft(draft))));
"""


def _load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def js_results(tmp_path_factory):
    """`validateDraft` results for every fixture, from one node invocation."""
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("draft-validate-parity")
    shutil.copytree(JS_DIR, workdir / "js")
    (workdir / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (workdir / "harness.mjs").write_text(HARNESS, encoding="utf-8")
    drafts = [_load(name) for name in FIXTURE_NAMES]
    proc = subprocess.run(["node", str(workdir / "harness.mjs")],
                          input=json.dumps({"drafts": drafts}), capture_output=True,
                          text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    results = json.loads(proc.stdout)
    assert len(results) == len(drafts), \
        f"JS harness returned {len(results)} results for {len(drafts)} fixtures"
    return dict(zip(FIXTURE_NAMES, results))


def test_fixture_corpus_is_present():
    # Parametrisation over an empty glob would silently test nothing.
    assert len(FIXTURE_NAMES) >= 15, \
        f"expected the draft corpus in {FIXTURES}, found {FIXTURE_NAMES}"


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_blocking_errors_agree_between_js_and_python(name, js_results):
    python_errors = validate_draft(_load(name))["errors"]
    js_errors = js_results[name]["errors"]
    assert sorted(python_errors) == sorted(js_errors), (
        f"{name}: blocking errors drifted between validate_draft and validateDraft\n"
        f"  python-only: {sorted((Counter(python_errors) - Counter(js_errors)).elements())}\n"
        f"  js-only:     {sorted((Counter(js_errors) - Counter(python_errors)).elements())}\n"
        f"  python: {python_errors}\n"
        f"  js:     {js_errors}")
