"""Settings of this computer: the app's value wins over .env, and can be taken back."""
from __future__ import annotations

import re
import subprocess

import pytest
from app import db as db_mod
from app.config import settings
from app.models import Agent
from app.services import handover, risky, this_computer
from app.services.transfer import _import_settings, build_export, section_counts
from app_harness import app_env_fixture, make_agent, run_app  # noqa: F401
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


# --------------------------------------------------------------------------- #
#  Risky options: on only with the code from the terminal
# --------------------------------------------------------------------------- #
@pytest.fixture(name="terminal")
def _terminal(monkeypatch):
    """What the server wrote in its terminal; every test starts locked."""
    written: list[str] = []
    monkeypatch.setattr(risky, "_write", written.append)
    risky._code.clear()
    risky.lock()
    _from_env(monkeypatch, allow_yolo=False, allow_local_install=False)
    yield lambda: re.search(r"[A-Z0-9]{4}-[A-Z0-9]{4}", written[-1])[0]
    risky._code.clear()
    risky.lock()


async def _unlocked(http, terminal) -> str:
    sent = await http.post("/api/system/risky/code")
    assert terminal().replace("-", "") not in sent.text.replace("-", "")     # only the terminal has it
    answer = await http.post("/api/system/risky/unlock", json={"code": terminal().lower()})
    assert answer.status_code == 200, answer.text
    return answer.json()["key"]


def test_an_option_goes_on_only_with_the_code_from_the_terminal(app_env, monkeypatch, terminal):
    async def scenario(_queue, _supervisor):
        async with client() as http:
            async def put(**body):
                return await http.patch("/api/system/risky", json=body)

            assert (await put(allow_yolo=True)).status_code == 403
            assert (await put(allow_yolo=True, key="guess")).status_code == 403
            assert settings.allow_yolo is False
            key = await _unlocked(http, terminal)
            on = await put(allow_yolo=True, key=key)
            assert on.json()["allow_yolo"] == {"on": True, "source": "app", "env": False}
            assert settings.allow_yolo is True and settings.allow_local_install is False
            # off takes nothing, and it does not open the way back
            await http.post("/api/system/risky/lock")
            assert (await put(allow_yolo=False)).status_code == 200 and settings.allow_yolo is False
            assert (await put(allow_yolo=True, key=key)).status_code == 403

    run_app(monkeypatch, scenario)


def test_going_back_to_env_that_allows_it_is_turning_it_on(app_env, monkeypatch, terminal):
    _from_env(monkeypatch, allow_yolo=True)

    async def scenario(_queue, _supervisor):
        async with client() as http:
            assert (await http.patch("/api/system/risky", json={"allow_yolo": False})).status_code == 200
            assert (await http.patch("/api/system/risky", json={"allow_yolo": None})).status_code == 403
            assert settings.allow_yolo is False
            key = await _unlocked(http, terminal)
            assert (await http.patch("/api/system/risky", json={"allow_yolo": None, "key": key})).status_code == 200
            assert settings.allow_yolo is True

    run_app(monkeypatch, scenario)


def test_a_code_holds_for_a_while_a_few_tries_and_once(monkeypatch, terminal):
    now = [1000.0]
    monkeypatch.setattr(risky.time, "monotonic", lambda: now[0])
    risky.send_code()
    for _ in range(risky.TRIES):
        with pytest.raises(risky.Locked, match="wrong code"):
            risky.unlock("nope")
    with pytest.raises(risky.Locked, match="out of date"):
        risky.unlock(terminal())
    risky.send_code()
    now[0] += risky.CODE_FOR_S + 1
    with pytest.raises(risky.Locked, match="out of date"):
        risky.unlock(terminal())
    risky.send_code()
    key, _ = risky.unlock(terminal())
    with pytest.raises(risky.Locked):
        risky.unlock(terminal())
    risky.check({"allow_yolo": True}, key)
    now[0] += risky.UNLOCKED_FOR_S + 1
    with pytest.raises(risky.Locked):
        risky.check({"allow_yolo": True}, key)


def test_the_warning_names_every_agent_that_is_let_loose(app_env, monkeypatch, terminal):
    async def scenario(_queue, _supervisor):
        ids = {name: await make_agent(app_env, name, permission_preset=preset) for name, preset in
               (("Free", "autonomous"), ("Careful", "safe-edit"), ("Open", "readonly"), ("Gone", "autonomous"))}
        async with db_mod.session_scope() as db:
            for name, engine in (("Free", "claude"), ("Careful", "claude"), ("Open", "opencode"), ("Gone", "claude")):
                agent = await db.get(Agent, ids[name])
                agent.engine, agent.is_archived = engine, name == "Gone"
        async with client() as http:
            named = [a["name"] for a in (await http.get("/api/system/risky")).json()["agents"]]
        assert named == ["Free", "Open"]                # OpenCode drops the limits of every agent

    run_app(monkeypatch, scenario)
