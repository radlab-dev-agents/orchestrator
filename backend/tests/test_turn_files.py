"""The files an answer names: found under the turn's directories, never outside."""
from __future__ import annotations

import pytest
from app import db as db_mod
from app.api.routes import turn_files as routes
from app.models import ChatSession, Runner, Turn
from app.services import turn_files
from app.services.turn_files import Places
from fastapi import HTTPException
from tests.app_harness import app_env_fixture, make_agent, run_app  # noqa: F401


@pytest.fixture
def repo(tmp_path):
    """repo/ (the turn's directory) next to secret.txt, which is not part of it."""
    root = tmp_path / "repo"
    for name, text in {
        "shop/PENTESTY.md": "# Plan\n",
        "shop/main/settings.py": "DEBUG = False\n",
        "shop/main/src/settings.py": "X = 1\n",
        "shop/docker/secrets/pg_password": "hunter2\n",
        "shop/logo.png": "\x89PNG fake",
        "node_modules/dep/settings.py": "",
        "README.md": "hello\n",
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "shop/blob.bin").write_bytes(b"\0\1\2")
    (tmp_path / "secret.txt").write_text("no", encoding="utf-8")
    (root / "leak").symlink_to(tmp_path / "secret.txt")
    (root / "out").symlink_to(tmp_path)
    return root.resolve()


def names(where: Places, candidate: str) -> list[str]:
    return [m["name"] for m in turn_files.resolve(where, candidate)]


def test_a_path_is_found_where_it_was_written_from(repo):
    where = Places([repo], [str(repo)])
    assert names(where, "shop/PENTESTY.md") == ["shop/PENTESTY.md"]
    assert names(where, "./README.md") == ["README.md"]
    assert names(where, str(repo / "shop/main/settings.py")) == ["shop/main/settings.py"]
    assert names(where, f"file://{repo}/README.md") == ["README.md"]
    assert names(where, "shop/docker/") == ["shop/docker/"]
    assert names(where, "README.md/") == []                 # asked for a folder


def test_a_path_from_a_subdirectory_is_found_by_its_end(repo):
    where = Places([repo], [])
    assert names(where, "PENTESTY.md") == ["shop/PENTESTY.md"]
    assert names(where, "docker/secrets/pg_password") == ["shop/docker/secrets/pg_password"]
    assert names(where, "docker/") == ["shop/docker/"]
    # two files end like this: both are offered, the shallower one first
    assert names(where, "settings.py") == ["shop/main/settings.py", "shop/main/src/settings.py"]
    assert names(where, "src/settings.py") == ["shop/main/src/settings.py"]
    assert names(where, "secrets") == []                    # a lone word is too vague
    assert names(where, "dep/settings.py") == []            # node_modules is not searched


def test_the_line_travels_with_the_match(repo):
    where = Places([repo], [])
    for text in ("README.md:12", "README.md:12-20", "README.md:12:5", "README.md#L12"):
        [match] = turn_files.resolve(where, text)
        assert (match["name"], match["line"]) == ("README.md", 12)


@pytest.mark.parametrize("candidate", [
    "../secret.txt", "shop/../../secret.txt", "leak", "out/secret.txt", "~/.bashrc",
    "/etc/passwd", "secret.txt", "", ".", "a\0b", "x" * 500, "y" * 300 + ".txt",
])
def test_nothing_outside_the_directories(repo, candidate):
    assert turn_files.resolve(Places([repo], []), candidate) == []


def test_outside_paths_are_not_served_either(repo, tmp_path):
    where = Places([repo], [])
    for path in (str(tmp_path / "secret.txt"), str(repo / "leak"), str(repo / "out/secret.txt"),
                 f"{repo}/../secret.txt", "README.md"):
        assert turn_files.locate(where, path) is None
        assert turn_files.view(where, path) is None
    listed = [e["name"] for e in turn_files.view(where, str(repo))["entries"]]
    assert "leak" not in listed and "out" not in listed


def test_the_worktree_is_gone_but_the_file_is_in_the_repo(repo, tmp_path):
    gone = str(tmp_path / "data/worktrees/t1")
    assert names(Places([repo], [gone]), f"{gone}/shop/PENTESTY.md") == ["shop/PENTESTY.md"]


def test_the_viewer(repo):
    where = Places([repo], [])
    text = turn_files.view(where, str(repo / "shop/main/settings.py"))
    assert (text["kind"], text["content"], text["truncated"]) == ("text", "DEBUG = False\n", False)
    assert text["parent"] == str(repo / "shop/main")
    assert turn_files.view(where, str(repo / "shop/logo.png"))["kind"] == "image"
    assert turn_files.view(where, str(repo / "shop/blob.bin"))["kind"] == "binary"
    listing = turn_files.view(where, str(repo / "shop"))
    assert [e["name"] for e in listing["entries"]][:2] == ["docker", "main"]   # folders first
    assert turn_files.view(where, str(repo))["parent"] is None


def test_the_routes_look_where_the_turn_worked(app_env, monkeypatch):
    project = app_env / "project"
    (project / "src").mkdir()
    (project / "src/app.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    work = app_env / "elsewhere"
    work.mkdir()
    (work / "notes.md").write_text("here", encoding="utf-8")

    async def scenario(_queue, _supervisor):
        agent = await make_agent(app_env, "A")
        async with db_mod.session_scope() as s:
            session = ChatSession(agent_id=agent)
            s.add(session)
            await s.flush()
            turn = Turn(session_id=session.id, status="succeeded", working_dir=str(work))
            s.add(turn)
            await s.flush()
            turn_id = turn.id

        asked = routes.PathsIn(paths=["notes.md", "src/app.html", "missing.md"])
        found = (await routes.resolve_turn_files(turn_id, asked))["found"]
        # where the turn worked first, then the agent's project
        assert {key: m[0]["path"] for key, m in found.items()} == {
            "notes.md": str(work / "notes.md"), "src/app.html": str(project / "src/app.html")}

        shown = await routes.view_turn_file(turn_id, found["src/app.html"][0]["path"])
        assert shown["content"].startswith("<script>")
        raw = await routes.download_turn_file(turn_id, found["src/app.html"][0]["path"])
        assert raw.media_type == "application/octet-stream"
        assert raw.headers["content-disposition"].startswith("attachment")
        assert raw.headers["x-content-type-options"] == "nosniff"
        for call in (routes.view_turn_file, routes.download_turn_file):
            with pytest.raises(HTTPException) as refused:
                await call(turn_id, "/etc/passwd")
            assert refused.value.status_code == 404

        # an agent on another machine: its files are not here
        async with db_mod.session_scope() as s:
            from app.models import Agent
            machine = Runner(name="far", secret_hash="x")
            s.add(machine)
            await s.flush()
            (await s.get(Agent, agent)).runner_id = machine.id
        assert await routes.resolve_turn_files(turn_id, asked) == {"found": {}}

    run_app(monkeypatch, scenario)
