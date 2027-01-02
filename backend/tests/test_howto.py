"""How-to docs: manifest validation, allowlisted serving, traversal safety.

The routes never join user input into a path — a slug is resolved against
`docs/howto/manifest.json` only, and only the manifest's own `file` name
is read. A broken manifest or a missing file must fail loudly.
"""
import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest
from app.api.routes import howto
from app.main import app
from app_harness import app_env_fixture  # noqa: F401


def _get(path):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            return await client.get(path)

    return asyncio.run(scenario())


def test_manifest_loads_and_engine_entries_are_complete(app_env):
    response = _get("/api/howto")
    assert response.status_code == 200, response.text
    entries = response.json()["entries"]
    assert entries, "manifest is empty"
    assert [e["order"] for e in entries] == sorted(e["order"] for e in entries)
    assert {e["kind"] for e in entries} <= {"feature", "guide", "gateway", "setup", "engine"}
    for entry in entries:
        for key in ("slug", "file", "title", "kind", "order"):
            assert key in entry, f"{entry} missing {key}"
        assert entry["file"].endswith(".md")
        assert Path(entry["file"]).name == entry["file"], "file must be a bare name"
        if entry["kind"] == "engine":
            for key in ("engine", "verdict", "verified_cli_version", "verified_on"):
                assert key in entry, f"{entry['slug']} missing {key}"
            assert entry["verdict"] in ("local", "local-via-gateway", "hybrid-only")
        if entry["kind"] == "setup":
            for key in ("os", "verified_on"):
                assert key in entry, f"{entry['slug']} missing {key}"
            assert entry["os"] in ("ubuntu", "windows", "macos")
    # All six probed engines have a recipe.
    assert {e["engine"] for e in entries if e["kind"] == "engine"} == \
        {"claude", "codex", "copilot", "qwen", "opencode", "gemini"}
    # All three OS machine-setup guides are present and readable.
    setup = {e["os"]: e["slug"] for e in entries if e["kind"] == "setup"}
    assert setup == {
        "ubuntu": "install-ubuntu",
        "windows": "install-windows",
        "macos": "install-macos",
    }
    for slug in setup.values():
        assert _get(f"/api/howto/{slug}").status_code == 200


def test_every_help_link_of_the_app_and_the_articles_leads_somewhere(app_env):
    entries = _get("/api/howto").json()["entries"]
    slugs = {e["slug"] for e in entries}
    scripts = Path(howto.__file__).resolve().parents[2] / "static" / "js"
    used = {slug for path in scripts.rglob("*.js")
            for slug in re.findall(r"helpLink\('([^']+)'", path.read_text(encoding="utf-8"))}
    assert {"helper", "merge-conflicts"} <= used <= slugs
    for entry in entries:
        if entry["kind"] == "feature":
            text = (howto.HOWTO_DIR / entry["file"]).read_text(encoding="utf-8")
            assert set(re.findall(r"\]\(([\w-]+)\.md\)", text)) <= slugs, entry["slug"]


def test_feature_entry_says_what_it_is_about(app_env, tmp_path, monkeypatch):
    monkeypatch.setattr(howto, "HOWTO_DIR", tmp_path)
    entry = {"slug": "x", "file": "x.md", "title": "X", "kind": "feature", "order": 1}
    (tmp_path / "manifest.json").write_text(json.dumps([entry]), encoding="utf-8")
    assert _get("/api/howto").status_code == 500
    (tmp_path / "manifest.json").write_text(json.dumps([{**entry, "about": "What it is."}]), encoding="utf-8")
    assert _get("/api/howto").status_code == 200


def test_article_returns_the_docs_bytes(app_env):
    response = _get("/api/howto/claude")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["slug"] == "claude"
    assert body["title"]
    expected = (howto.HOWTO_DIR / "claude.md").read_text(encoding="utf-8")
    assert body["markdown"] == expected


def test_unknown_slug_is_404(app_env):
    assert _get("/api/howto/nope").status_code == 404
    assert _get("/api/howto/manifest.json").status_code == 404


@pytest.mark.parametrize("slug", [
    "../manifest.json", "..%2fmanifest.json", "%2e%2e%2fmanifest.json",
    "..%2f..%2fetc%2fpasswd", "%2fetc%2fpasswd", "claude.md",
])
def test_traversal_style_slugs_never_serve_files(app_env, slug):
    response = _get(f"/api/howto/{slug}")
    assert response.status_code == 404, (slug, response.text)
    assert "manifest" not in response.text.lower() or "unknown" in response.text


def test_manifest_entry_with_non_md_or_missing_file_fails_loudly(app_env, tmp_path, monkeypatch):
    monkeypatch.setattr(howto, "HOWTO_DIR", tmp_path)
    base = {"slug": "bad", "file": "bad.txt", "title": "Bad", "kind": "guide",
            "engine": None, "verdict": None, "verified_cli_version": None,
            "verified_on": "2026-12-25", "order": 1}
    (tmp_path / "bad.txt").write_text("secret", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(json.dumps([base]), encoding="utf-8")
    assert _get("/api/howto").status_code == 500
    assert _get("/api/howto/bad").status_code == 500

    base["file"] = "missing.md"
    (tmp_path / "manifest.json").write_text(json.dumps([base]), encoding="utf-8")
    assert _get("/api/howto").status_code == 200              # manifest itself is valid
    assert _get("/api/howto/bad").status_code == 500          # file missing → loud


def test_engine_entry_without_verification_fields_fails_loudly(app_env, tmp_path, monkeypatch):
    monkeypatch.setattr(howto, "HOWTO_DIR", tmp_path)
    entry = {"slug": "claude", "file": "claude.md", "title": "Claude",
             "kind": "engine", "order": 1}
    (tmp_path / "claude.md").write_text("# Claude", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(json.dumps([entry]), encoding="utf-8")
    assert _get("/api/howto").status_code == 500


def test_setup_entry_without_valid_os_fails_loudly(app_env, tmp_path, monkeypatch):
    monkeypatch.setattr(howto, "HOWTO_DIR", tmp_path)
    (tmp_path / "install.md").write_text("# Install", encoding="utf-8")
    missing_os = {"slug": "install", "file": "install.md", "title": "Install",
                  "kind": "setup", "verified_on": "2026-12-28", "order": 1}
    (tmp_path / "manifest.json").write_text(json.dumps([missing_os]), encoding="utf-8")
    assert _get("/api/howto").status_code == 500

    bad_os = {**missing_os, "os": "freebsd"}
    (tmp_path / "manifest.json").write_text(json.dumps([bad_os]), encoding="utf-8")
    assert _get("/api/howto").status_code == 500
