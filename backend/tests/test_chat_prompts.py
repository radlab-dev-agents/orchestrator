"""Predefined Draft-flow prompts: the JSON seed library, scope rules (global
vs one project) and CRUD behind the Prompts tab / chat picker."""
from __future__ import annotations

import sys
from pathlib import Path

import sqlalchemy as sa
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app.api.routes import chat_prompts as prompts_routes
from app.api.routes import projects as projects_routes
from app.api.routes.schemas import BulkDeleteIn, ChatPromptIn, ProjectIn
from app.models import ChatPrompt
from app.services.chat_prompts import seed_chat_prompts
from app_harness import app_env_fixture, run_app  # noqa: F401

STARTER_NAMES = {
    "Flow from this conversation",
    "Flow from attached artifacts",
    "Bugfix pipeline",
    "Feature implementation",
    "Code review with fix loop",
    "Repository audit",
    "Test coverage push",
    "Procedure to flow",
    "Security review",
    "Documentation from code",
}


async def _count(db) -> int:
    return (await db.execute(
        sa.select(sa.func.count()).select_from(ChatPrompt))).scalar() or 0


# --- the seed ------------------------------------------------------------------ #
def test_seed_loads_the_starter_library_once(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            assert await seed_chat_prompts(db) == 10
            assert await seed_chat_prompts(db) == 0          # never twice
            rows = (await db.execute(
                sa.select(ChatPrompt).order_by(ChatPrompt.position))).scalars().all()
        assert [r.position for r in rows] == list(range(1, 11))
        assert {r.name for r in rows} == STARTER_NAMES
        for row in rows:
            assert row.project_id is None                    # the seed is global
            assert row.description.strip()
            # detailed recipes, not one-liners
            assert len(row.body) > 800, row.name
        return rows[0].id

    run_app(monkeypatch, scenario)


def test_seed_never_overwrites_a_user_managed_library(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            assert await seed_chat_prompts(db) == 10
        # the user edits one prompt and deletes another
        listing = await prompts_routes.list_chat_prompts()
        victim, edited = listing[0], listing[1]
        await prompts_routes.update_chat_prompt(
            edited["id"], ChatPromptIn(name="Mine", description="d",
                                       body="my own recipe"))
        await prompts_routes.delete_chat_prompt(victim["id"])
        # a restart must not resurrect or overwrite anything
        async with db_mod.session_scope() as db:
            assert await seed_chat_prompts(db) == 0
            assert await _count(db) == 9
            mine = await db.get(ChatPrompt, edited["id"])
            assert mine is not None and mine.name == "Mine" and mine.body == "my own recipe"
            assert await db.get(ChatPrompt, victim["id"]) is None
        return None

    run_app(monkeypatch, scenario)


# --- scope rules ---------------------------------------------------------------- #
def test_prompt_scope_rules(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        project = await projects_routes.create_project(
            ProjectIn(name="P", root_path="/tmp"))
        pid = project["id"]
        other = await projects_routes.create_project(
            ProjectIn(name="Q", root_path="/tmp"))
        glob = await prompts_routes.create_chat_prompt(
            ChatPromptIn(name="G", description="", body="global recipe"))
        await prompts_routes.create_chat_prompt(
            ChatPromptIn(name="M", description="", body="project recipe",
                         project_id=pid))
        await prompts_routes.create_chat_prompt(
            ChatPromptIn(name="T", description="", body="other project recipe",
                         project_id=other["id"]))

        names = lambda rows: {r["name"] for r in rows}  # noqa: E731
        # loose (the picker): global + the context project's own
        assert names(await prompts_routes.list_chat_prompts(project_id=pid)) == {"G", "M"}
        assert names(await prompts_routes.list_chat_prompts(project_id="global")) == {"G"}
        # strict (the tab): only the context's own
        assert names(await prompts_routes.list_chat_prompts(
            project_id=pid, strict=True)) == {"M"}
        assert names(await prompts_routes.list_chat_prompts(strict=True)) == {"G"}
        # absent = everything
        assert names(await prompts_routes.list_chat_prompts()) == {"G", "M", "T"}
        return glob["id"]

    run_app(monkeypatch, scenario)


# --- CRUD ------------------------------------------------------------------------ #
def test_prompt_crud_and_project_validation(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        project = await projects_routes.create_project(
            ProjectIn(name="P", root_path="/tmp"))
        pid = project["id"]

        try:
            await prompts_routes.create_chat_prompt(
                ChatPromptIn(name="X", body="b", project_id="no-such-project"))
            raise AssertionError("unknown project must be refused")
        except HTTPException as exc:
            assert exc.status_code == 422

        made = await prompts_routes.create_chat_prompt(
            ChatPromptIn(name="X", description="d", body="b1", project_id=pid))
        got = await prompts_routes.get_chat_prompt(made["id"])
        assert got["name"] == "X" and got["project_id"] == pid

        # a PATCH that does not mention project_id keeps the scope
        kept = await prompts_routes.update_chat_prompt(
            made["id"], ChatPromptIn(name="X2", description="d2", body="b2"))
        assert kept["project_id"] == pid and kept["body"] == "b2"
        # ...while an explicit null moves it back to global
        moved = await prompts_routes.update_chat_prompt(
            made["id"], ChatPromptIn(name="X2", description="d2", body="b2",
                                     project_id=None))
        assert moved["project_id"] is None

        await prompts_routes.delete_chat_prompt(made["id"])
        try:
            await prompts_routes.get_chat_prompt(made["id"])
            raise AssertionError("deleted prompt must be gone")
        except HTTPException as exc:
            assert exc.status_code == 404
        return pid

    run_app(monkeypatch, scenario)


def test_bulk_delete_prompts(app_env, monkeypatch):
    """The Prompts tab's bulk bar: several at once, duplicates and unknown
    ids skipped, everything else left standing."""
    async def scenario(queue, supervisor):
        a = await prompts_routes.create_chat_prompt(
            ChatPromptIn(name="A", description="", body="a"))
        b = await prompts_routes.create_chat_prompt(
            ChatPromptIn(name="B", description="", body="b"))
        await prompts_routes.create_chat_prompt(
            ChatPromptIn(name="C", description="", body="c"))
        result = await prompts_routes.bulk_delete_chat_prompts(
            BulkDeleteIn(ids=[a["id"], b["id"], a["id"], "missing"]))
        assert result == {"ok": True, "deleted": 2}
        names = {row["name"] for row in await prompts_routes.list_chat_prompts()}
        assert "A" not in names and "B" not in names and "C" in names
        return None

    run_app(monkeypatch, scenario)
