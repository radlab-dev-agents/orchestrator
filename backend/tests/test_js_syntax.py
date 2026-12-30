"""Every client module must parse and find its imports.

Regression: `getElementById(…)?.onclick = …` in flows.js is a syntax error, and one
broken module stops the whole app: the page stayed at "loading…".
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

# Linking checks the syntax and the imported names without running browser code.
HARNESS = """
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import vm from 'node:vm';
const cache = new Map();
const load = (path) => {
  if (!cache.has(path)) {
    cache.set(path, new vm.SourceTextModule(readFileSync(path, 'utf8'), {
      identifier: path, importModuleDynamically: () => {} }));
  }
  return cache.get(path);
};
for (const path of process.argv.slice(2)) {
  const module = load(path);
  if (module.status === 'unlinked') {
    await module.link((name, from) => load(resolve(dirname(from.identifier), name)));
  }
}
"""


def test_all_modules_link(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    harness = tmp_path / "link.mjs"
    harness.write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run(
        ["node", "--experimental-vm-modules", str(harness),
         *(str(path) for path in sorted(JS_DIR.rglob("*.js")))],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
