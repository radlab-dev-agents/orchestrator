"""Settings of this computer: the app's value wins over .env, and can be taken back."""
from __future__ import annotations

import subprocess

import pytest
from app import db as db_mod
from app.config import settings
from app.services import handover, this_computer
from app.services.transfer import _import_settings, build_export, section_counts
from app_harness import app_env_fixture, run_app  # noqa: F401
from test_decide_links import client


@pytest.fixture(autouse=True)
def _as_before(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "auth_token", "")
    yield
    this_computer.apply({})


def _from_env(monkeypatch, **values):
    for name, value in values.items():
        monkeypatch.setitem(this_computer._env, name, value)
        if name in this_computer.FIELDS and isinstance(value, str):
            monkeypatch.setenv(this_computer.FIELDS[name], value)
    this_computer.apply({})


def test_a_folder_saved_in_the_app_wins_until_it_is_taken_back(app_env, monkeypatch):
    env, mine = app_env / "env", app_env / "mine"
    env.mkdir()
    mine.mkdir()
    _from_env(monkeypatch, global_workdir=str(env))

    async def scenario(_queue, _supervisor):
        async with client() as http:
            async def workdir(answer):
                assert answer.status_code == 200, answer.text
                row = answer.json()["global_workdir"]
                assert row["value"] == settings.global_workdir
                return row["value"], row["source"]

            assert await workdir(await http.get("/api/system/folders")) == (str(env), "env")
            saved = await http.patch("/api/system/folders", json={"global_workdir": str(mine)})
            assert await workdir(saved) == (str(mine), "app")
            # a restart reads it back from the database
            this_computer.apply({})
            async with db_mod.session_scope() as db:
                await this_computer.load(db)
            assert settings.global_workdir == str(mine)
            back = await http.patch("/api/system/folders", json={"global_workdir": ""})
            assert await workdir(back) == (str(env), "env")

    run_app(monkeypatch, scenario)


def test_a_new_folder_for_copies_is_made_and_the_old_one_stays_known(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        before = settings.worktrees_dir
        target = app_env / "big disk" / "copies"
        async with client() as http:
            answer = await http.patch("/api/system/folders", json={"worktrees_dir": str(target)})
            assert answer.status_code == 200, answer.text
            assert settings.worktrees_dir == target and target.is_dir()
            assert str(before) in settings.old_worktrees
            assert settings.global_workdir == ""                     # left out = left alone
            # files of a copy in the old folder are not taken for a change of the project
            assert handover._own_data(str(before.parent), before.name)
            await http.patch("/api/system/folders", json={"worktrees_dir": None})
            assert settings.worktrees_dir == before
            assert str(target) in settings.old_worktrees

    run_app(monkeypatch, scenario)


def test_a_folder_that_cannot_serve_is_refused_with_a_reason(app_env, monkeypatch):
    repo = app_env / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (app_env / "a-file").write_text("x", encoding="utf-8")

    async def scenario(_queue, _supervisor):
        async with client() as http:
            for field, path, why in (
                    ("worktrees_dir", repo / "deep" / "copies", "git repository"),
                    ("worktrees_dir", "copies", "whole path"),
                    ("worktrees_dir", app_env / "a-file", "could not make"),
                    ("global_workdir", app_env / "no-such", "no such folder"),
                    ("global_workdir", "work", "whole path")):
                answer = await http.patch("/api/system/folders", json={field: str(path)})
                assert answer.status_code == 422 and why in answer.json()["detail"], answer.text
            assert not (repo / "deep").exists() and not (app_env / "no-such").exists()
            assert (await http.get("/api/system/folders")).json()["worktrees_dir"]["source"] == "default"

    run_app(monkeypatch, scenario)


def test_copies_inside_a_repository_set_in_env_are_warned_about(app_env, monkeypatch):
    repo = app_env / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _from_env(monkeypatch, worktrees_root=str(repo / "copies"))
    assert "git repository" in this_computer.folders()["worktrees_dir"]["problem"]


def test_a_backup_neither_carries_nor_brings_the_settings_of_a_computer(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        async with db_mod.session_scope() as db:
            await this_computer.store(db, {"global_workdir": "/here"})
            document = await build_export(db)
            assert (await section_counts(db))["settings"] == 0
            assert this_computer.KEY not in {row["key"] for row in document["sections"]["settings"]}
            brought = {"key": this_computer.KEY, "value": {"global_workdir": "/elsewhere"}}
            assert (await _import_settings(db, brought, "update", {}))[0] == "skipped"
            assert await this_computer.store(db, {}) == {"global_workdir": "/here"}

    run_app(monkeypatch, scenario)
