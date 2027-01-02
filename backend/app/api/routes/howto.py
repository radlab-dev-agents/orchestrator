"""How-to docs: the manifest and the Markdown files it indexes.

Read-only and allowlisted. The handler never joins user input into a
path: a slug is resolved against `docs/howto/manifest.json`, and only
the manifest's own `file` name is read, under the docs directory
anchored to the repository root (never the process CWD). The directory
is not listed, and no other file type is served.
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException

router = APIRouter()

HOWTO_DIR = Path(__file__).resolve().parents[4] / "docs" / "howto"
_KINDS = {"feature", "guide", "gateway", "setup", "engine"}
_SETUP_OS = {"ubuntu", "windows", "macos"}
_REQUIRED = ("slug", "file", "title", "kind", "order")


def _load_manifest() -> list[dict]:
    """Parsed, validated manifest — a broken one fails loudly, not silently."""
    try:
        data = json.loads((HOWTO_DIR / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(500, f"howto manifest unreadable: {exc}") from exc
    if not isinstance(data, list):
        raise HTTPException(500, "howto manifest is not a list of entries")
    for entry in data:
        if not isinstance(entry, dict) or any(k not in entry for k in _REQUIRED):
            raise HTTPException(500, f"howto manifest entry missing required fields: {entry!r}")
        if entry["kind"] not in _KINDS:
            raise HTTPException(500, f"howto manifest entry {entry['slug']!r}: unknown kind "
                                     f"{entry['kind']!r}")
        if not isinstance(entry["file"], str) or Path(entry["file"]).name != entry["file"] \
                or not entry["file"].endswith(".md"):
            raise HTTPException(500, f"howto manifest entry {entry['slug']!r}: "
                                     f"file must be a bare .md name, got {entry['file']!r}")
        if entry["kind"] == "feature" and not entry.get("about"):
            raise HTTPException(500, f"howto manifest entry {entry['slug']!r}: "
                                     "feature entries need 'about'")
        if entry["kind"] == "engine":
            for key in ("engine", "verdict", "verified_cli_version", "verified_on"):
                if key not in entry:
                    raise HTTPException(500, f"howto manifest entry {entry['slug']!r}: "
                                             f"engine entries need {key!r}")
        if entry["kind"] == "setup":
            for key in ("os", "verified_on"):
                if key not in entry:
                    raise HTTPException(500, f"howto manifest entry {entry['slug']!r}: "
                                             f"setup entries need {key!r}")
            if entry["os"] not in _SETUP_OS:
                raise HTTPException(500, f"howto manifest entry {entry['slug']!r}: "
                                         f"unknown setup os {entry['os']!r}")
    return data


@router.get("/howto")
async def howto_index():
    entries = sorted(_load_manifest(), key=lambda e: e["order"])
    return {"entries": entries}


@router.get("/howto/{slug}")
async def howto_article(slug: str):
    for entry in _load_manifest():
        if entry["slug"] == slug:
            path = HOWTO_DIR / entry["file"]
            try:
                markdown = path.read_text(encoding="utf-8")
            except OSError as exc:
                raise HTTPException(500, f"howto file missing: {entry['file']} ({exc})") from exc
            return {"slug": entry["slug"], "title": entry["title"], "markdown": markdown}
    raise HTTPException(404, f"unknown howto slug: {slug}")
