"""Exercise the shared browser upload client and its error diagnostics."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def upload_client(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    workdir = tmp_path_factory.mktemp("upload-js")
    source = Path(__file__).resolve().parent.parent / "app/static/js/api.js"
    shutil.copy(source, workdir / "api.mjs")
    harness = workdir / "harness.mjs"
    harness.write_text("""
import { readFileSync } from 'node:fs';
import { upload } from './api.mjs';
const config = JSON.parse(readFileSync(0, 'utf8'));
globalThis.localStorage = { getItem: () => 'secret-token' };
const logs = [];
console.error = (...args) => logs.push(args);
globalThis.fetch = async (path, options) => {
  if (config.networkError) throw new TypeError('network failed');
  return new Response(config.body, {status: config.status, headers: {'Content-Type': config.type}});
};
try {
  const result = await upload('/api/agent-files', new Blob(['private content']), {batch: 'att-123'});
  process.stdout.write(JSON.stringify({result, logs}));
} catch (error) {
  process.stdout.write(JSON.stringify({message: error.message, status: error.status, logs}));
}
""", encoding="utf-8")

    def run(**config):
        proc = subprocess.run(["node", str(harness)], input=json.dumps(config),
                              capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    return run


def test_plain_text_upload_failure_is_visible(upload_client):
    result = upload_client(status=500, type="text/plain", body="proxy storage unavailable")
    assert "proxy storage unavailable" in result["message"]
    assert result["status"] == 500
    assert result["logs"]
    assert "secret-token" not in str(result["logs"])
    assert "private content" not in str(result["logs"])


def test_json_and_html_upload_failures(upload_client):
    result = upload_client(status=413, type="application/json", body='{"detail":"too large"}')
    assert result["message"] == "too large"
    result = upload_client(status=502, type="text/html", body="<html>proxy failure</html>")
    assert "<html>" not in result["message"]
    assert "502" in str(result["logs"])


def test_network_failure_is_logged(upload_client):
    result = upload_client(networkError=True)
    assert result["message"] == "network failed"
    assert result["logs"]


def test_success_does_not_log(upload_client):
    result = upload_client(status=200, type="application/json", body='{"path":"file.txt"}')
    assert result == {"result": {"path": "file.txt"}, "logs": []}