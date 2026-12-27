"""Project website: create / PATCH / GET round-trip, distinct from the
repository URL in `repos`, and trimmed http(s)-or-empty validation."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import projects as projects_routes
from app.api.routes.schemas import ProjectIn, ProjectPatchIn
from app_harness import app_env_fixture, run_app  # noqa: F401


def test_website_schema_validation():
    assert ProjectIn(name="P", root_path="/tmp").website == ""
    assert ProjectIn(name="P", root_path="/tmp",
                     website="  https://example.com/ ").website == "https://example.com/"
    assert ProjectIn(name="P", root_path="/tmp", website="   ").website == ""
    with pytest.raises(ValidationError):
        ProjectIn(name="P", root_path="/tmp", website="example.com")
    with pytest.raises(ValidationError):
        ProjectIn(name="P", root_path="/tmp", website="ftp://example.com")
    assert ProjectPatchIn(website=" http://example.com ").website == "http://example.com"
    assert ProjectPatchIn(website="").website == ""
    with pytest.raises(ValidationError):
        ProjectPatchIn(website="www.example.com")


def test_website_round_trip(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        created = await projects_routes.create_project(ProjectIn(
            name="P", root_path=str(app_env / "project"),
            website=" https://example.com/docs ",
            repos=[{"url": "https://github.com/you/repo.git", "path": str(app_env / "project"),
                    "branch": "main"}]))
        assert created["website"] == "https://example.com/docs"
        assert created["repos"][0]["url"] == "https://github.com/you/repo.git"

        fetched = await projects_routes.get_project(created["id"])
        assert fetched["website"] == "https://example.com/docs"

        patched = await projects_routes.update_project(
            created["id"], ProjectPatchIn(website="https://example.org"))
        assert patched["website"] == "https://example.org"

        cleared = await projects_routes.update_project(
            created["id"], ProjectPatchIn(website=""))
        assert cleared["website"] == ""
        # A PATCH that omits website leaves it alone.
        renamed = await projects_routes.update_project(
            created["id"], ProjectPatchIn(name="P2"))
        assert renamed["website"] == "" and renamed["name"] == "P2"
        return created["id"]

    run_app(monkeypatch, scenario)
