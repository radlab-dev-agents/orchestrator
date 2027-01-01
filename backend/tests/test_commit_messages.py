"""Automated commits: descriptive step messages, merge messages, git identity,
and the strictly opt-in helper that may rewrite the subject line.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app.api.routes import copilot as copilot_routes
from app.api.routes import projects as projects_routes
from app.api.routes.schemas import CopilotSettingsIn, ProjectIn, ProjectPatchIn
from app.flows.engine import FlowSupervisor
from app.models import ChatSession, FlowRun, ModelProvider, NodeRun, Turn
from app.services import commit_msg, copilot, worktrees
from app_harness import app_env_fixture, make_agent, make_flow, run_app  # noqa: F401


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git("init", "-q", "-b", "main", cwd=root)
    git("config", "user.name", "Ada Lovelace", cwd=root)
    git("config", "user.email", "ada@example.com", cwd=root)
    git("commit", "-q", "--allow-empty", "-m", "init", cwd=root)
    return root


def _step():
    return {"flow_name": "My Flow", "node_label": "Repair tests",
            "node_key": "repair_tests", "agent_name": "Claude Code",
            "files": ["backend/app/x.py", "tests/test_x.py"],
            "summary": "I fixed the failing assertion.\nThen ran the suite.",
            "run_id": "3834d963-1234-5678-9abc-def012345678"}


# --------------------------------------------------------------------------- #
#  Template
# --------------------------------------------------------------------------- #
def test_step_message_is_descriptive_with_trailers():
    msg = commit_msg.step_message(**_step())
    assert msg.splitlines()[0] == "My Flow: Repair tests (Claude Code)"
    assert "Files: backend/app/x.py, tests/test_x.py" in msg
    assert "I fixed the failing assertion." in msg
    for trailer in ("Syqenza-Agent: Claude Code", "Syqenza-Flow: My Flow",
                    "Syqenza-Node: repair_tests", "Syqenza-Run: 3834d963",
                    "Co-authored-by: Syqenza (Claude Code) <syqenza@local>"):
        assert trailer in msg, trailer
    assert "orchestrator@local" not in msg
    assert "flow 3834d963 / repair_tests" not in msg


def test_step_message_limits_files_and_ignores_bad_template():
    msg = commit_msg.step_message(files=[f"f{i}.py" for i in range(15)], **{
        k: v for k, v in _step().items() if k != "files"})
    assert "f9.py" in msg and "f10.py" not in msg
    assert "(+5 more)" in msg
    weird = commit_msg.step_message(template="{flow}/{node} {unknown}", **_step())
    assert weird.splitlines()[0] == "My Flow/Repair tests {unknown}"
    assert "Syqenza-Run: 3834d963" in weird


def test_merge_message_is_a_merge_commit_not_a_step():
    msg = commit_msg.merge_message(flow_name="My Flow", run_id="3834d963-abc",
                                   branch="syqenza/run-1", target="main")
    assert msg.splitlines()[0] == "Merge branch 'syqenza/run-1' into main (My Flow)"
    assert "Syqenza-Flow: My Flow" in msg and "Syqenza-Run: 3834d963" in msg
    assert "Co-authored-by" not in msg and "Syqenza-Agent" not in msg
    assert "Files:" not in msg
    assert commit_msg.merge_message() != commit_msg.step_message()


def test_clean_ai_message_strips_fences_and_preamble():
    assert commit_msg.clean_ai_message("```\nFix the failing tests\n\nBody here\n```") \
        == "Fix the failing tests\n\nBody here"
    assert commit_msg.clean_ai_message("Commit message: Fix the helper") == "Fix the helper"
    assert commit_msg.clean_ai_message("x") == ""
    assert commit_msg.clean_ai_message("") == ""


# --------------------------------------------------------------------------- #
#  Identity
# --------------------------------------------------------------------------- #
def test_resolve_author_override_repo_config_then_syqenza(repo, tmp_path):
    async def scenario():
        assert await worktrees.git_config_user(str(repo)) == ("Ada Lovelace", "ada@example.com")
        assert await worktrees.resolve_author(str(repo)) == ("Ada Lovelace", "ada@example.com")
        assert await worktrees.resolve_author(str(repo), {
            "git_user_name": "Project Owner", "git_user_email": "owner@example.org"}) \
            == ("Project Owner", "owner@example.org")
        assert await worktrees.resolve_author(str(repo), {"git_user_name": "Only Name"}) \
            == ("Only Name", "ada@example.com")     # half an override is completed
        assert await worktrees.resolve_author(str(tmp_path / "nowhere")) \
            == worktrees.SYQENZA_IDENTITY
    asyncio.run(scenario())


def test_commit_all_author_is_the_repo_user_and_committer_is_syqenza(repo):
    async def scenario():
        (repo / "new.txt").write_text("agent work\n", encoding="utf-8")
        assert await worktrees.changed_files(str(repo)) == ["new.txt"]
        message = commit_msg.step_message(**_step())
        sha = await worktrees.commit_all(str(repo), message)
        assert sha
        overridden = await worktrees.resolve_author(
            str(repo), {"git_user_name": "Owner", "git_user_email": "owner@example.org"})
        (repo / "second.txt").write_text("more work\n", encoding="utf-8")
        await worktrees.commit_all(str(repo), "Owned change", author=overridden)
    asyncio.run(scenario())
    identity = git("show", "-s", "--format=%an <%ae>%n%cn <%ce>", "HEAD", cwd=repo)
    assert "Owner <owner@example.org>" in identity
    assert "Syqenza <syqenza@local>" in identity
    head = git("log", "-1", "--format=%B", cwd=repo)
    assert "Owned change" in head
    first = git("log", "-2", "--format=%B%n---", cwd=repo)
    assert "My Flow: Repair tests (Claude Code)" in first
    assert "Syqenza-Run: 3834d963" in first
    assert git("show", "-s", "--format=%an <%ae>%n%cn <%ce>", "HEAD~1", cwd=repo).splitlines() \
        == ["Ada Lovelace <ada@example.com>", "Syqenza <syqenza@local>"]
    assert "orchestrator@local" not in git("log", "--format=%ae%n%ce%n%B", cwd=repo)


def test_merge_commit_uses_syqenza_committer(repo):
    async def scenario():
        branch = "feature"
        await worktrees._git("checkout", "-q", "-b", branch, cwd=str(repo))
        (repo / "feature.txt").write_text("x", encoding="utf-8")
        await worktrees.commit_all(str(repo), "feature work")
        await worktrees._git("checkout", "-q", "main", cwd=str(repo))
        await worktrees.merge_branch(str(repo), branch,
                                     commit_msg.merge_message(branch=branch, target="main"))
    asyncio.run(scenario())
    identity = git("show", "-s", "--format=%an <%ae>%n%cn <%ce>", "HEAD", cwd=repo)
    assert identity.splitlines() == ["Ada Lovelace <ada@example.com>",
                                    "Syqenza <syqenza@local>"]
    assert git("log", "-1", "--format=%s", cwd=repo).startswith("Merge branch 'feature'")


# --------------------------------------------------------------------------- #
#  AI opt-in
# --------------------------------------------------------------------------- #
def test_ai_subject_only_with_helper_and_toggle(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        async with db_mod.session_scope() as db:
            assert (await copilot.get_settings(db))["commit_messages"] is False
            provider = ModelProvider(name="Fake", kind="ollama", base_url="http://h:11434")
            db.add(provider)
            await db.flush()
            pid = provider.id
        calls = []

        async def fake_complete(db, kind, data):
            calls.append((kind, data))
            return "```\nFix the failing tests\n\nBecause the assertion was wrong\n```"

        monkeypatch.setattr(copilot, "complete_text", fake_complete)
        args = _step()
        args["prompt"] = "Make the tests pass"
        template = commit_msg.step_message(**{k: v for k, v in args.items()
                                              if k != "prompt"})
        async with db_mod.session_scope() as db:
            assert await commit_msg.build_step_message(db, **args) == template
        assert calls == []                        # toggle off = no model call

        saved = await copilot_routes.save_copilot_settings(CopilotSettingsIn(
            provider_id=pid, model="fakemodel", commit_messages=True))
        assert saved["commit_messages"] is True
        async with db_mod.session_scope() as db:
            with_ai = await commit_msg.build_step_message(db, **args)
        assert with_ai.startswith("Fix the failing tests\n")
        assert "Syqenza-Run: 3834d963" in with_ai and "Files:" in with_ai
        assert calls[0][0] == "commit_message"
        assert calls[0][1]["flow"] == "My Flow" and calls[0][1]["node"] == "Repair tests"

        # A broken helper never breaks a commit.
        async def broken(db, kind, data):
            raise RuntimeError("provider down")

        monkeypatch.setattr(copilot, "complete_text", broken)
        async with db_mod.session_scope() as db:
            assert await commit_msg.build_step_message(db, **args) == template

        # A slow helper is cut off by the timeout, still falling back.
        monkeypatch.setattr(commit_msg, "AI_TIMEOUT_S", 0.01)

        async def slow(db, kind, data):
            await asyncio.sleep(1)
            return "Never arrives"

        monkeypatch.setattr(copilot, "complete_text", slow)
        async with db_mod.session_scope() as db:
            assert await commit_msg.build_step_message(db, **args) == template

        # Toggle on but helper not configured: no call at all.
        await copilot_routes.save_copilot_settings(CopilotSettingsIn(
            provider_id=None, model="", commit_messages=True))
        monkeypatch.setattr(copilot, "complete_text", fake_complete)
        before = len(calls)
        async with db_mod.session_scope() as db:
            assert await commit_msg.build_step_message(db, **args) == template
        assert len(calls) == before

    run_app(monkeypatch, scenario)


# --------------------------------------------------------------------------- #
#  Project options and the engine's step commit
# --------------------------------------------------------------------------- #
def test_project_git_identity_and_overrides(app_env, monkeypatch):
    project = app_env / "project"
    git("init", "-q", "-b", "main", cwd=project)
    git("config", "user.name", "Repo User", cwd=project)
    git("config", "user.email", "repo@example.org", cwd=project)

    async def scenario(_queue, _supervisor):
        found = await projects_routes.git_identity(path=str(project))
        assert (found["name"], found["email"]) == ("Repo User", "repo@example.org")
        assert found["is_git"] and found["exists"]
        assert ".git/config" in found["name_from"]
        created = await projects_routes.create_project(ProjectIn(
            name="P", root_path=str(project),
            git_user_name="Project Owner", git_user_email="owner@example.org",
            commit_template="{flow}: {node} — {summary}"))
        assert created["git_detected_name"] == "Repo User"
        assert created["git_detected_email"] == "repo@example.org"
        assert created["git_author_name"] == "Project Owner"
        assert created["git_author_email"] == "owner@example.org"
        assert created["commit_template"].startswith("{flow}:")
        cleared = await projects_routes.update_project(
            created["id"], ProjectPatchIn(git_user_name="", git_user_email=""))
        assert cleared["git_author_name"] == "Repo User"
        assert cleared["git_author_email"] == "repo@example.org"

    run_app(monkeypatch, scenario)


def test_engine_step_commit_uses_flow_node_and_agent(app_env, monkeypatch):
    project = app_env / "project"
    git("init", "-q", "-b", "main", cwd=project)
    git("config", "user.name", "Repo User", cwd=project)
    git("config", "user.email", "repo@example.org", cwd=project)
    git("commit", "-q", "--allow-empty", "-m", "init", cwd=project)

    async def scenario(_queue, _supervisor):
        agent_id = await make_agent(app_env, "Solo")
        flow_id = await make_flow("Ship it", {"nodes": [
            {"key": "repair_tests", "kind": "agent", "agent_id": agent_id,
             "label": "Repair tests", "prompt": "Fix the tests"}], "edges": []})
        async with db_mod.session_scope() as s:
            run = FlowRun(flow_id=flow_id, status="running", inputs={},
                          context={"base_root": str(project)})
            s.add(run)
            await s.flush()
            run_id = run.id
            node_run = NodeRun(flow_run_id=run_id, node_key="repair_tests",
                               status="running", attempt=1)
            s.add(node_run)
            await s.flush()
            session = ChatSession(agent_id=agent_id, origin="flow", title="step")
            s.add(session)
            await s.flush()
            turn = Turn(session_id=session.id, seq=1, prompt="Fix the tests",
                        status="succeeded", result_text="Fixed the assertion.",
                        node_run_id=node_run.id)
            s.add(turn)
            await s.flush()
            node_run.turn_id = turn.id
            node_run.outputs = {"prompt": "Fix the tests", "text": "Fixed the assertion."}
        wt = await worktrees.create_worktree(str(project), run_id)
        (Path(wt.path) / "fixed.txt").write_text("fixed", encoding="utf-8")
        supervisor = FlowSupervisor()
        # No agent name passed: it must come from the turn's chat session.
        message, author = await supervisor._step_commit(run_id, "repair_tests", wt.path)
        await worktrees.commit_all(wt.path, message, author=author)
        return wt.path, author

    path, author = run_app(monkeypatch, scenario)
    assert author == ("Repo User", "repo@example.org")
    body = git("log", "-1", "--format=%B", cwd=Path(path))
    assert body.splitlines()[0] == "Ship it: Repair tests (Solo)"
    assert "Files: fixed.txt" in body
    assert "Fixed the assertion." in body
    assert "Syqenza-Flow: Ship it" in body
    assert "Syqenza-Node: repair_tests" in body
    assert "Co-authored-by: Syqenza (Solo) <syqenza@local>" in body
    identity = git("show", "-s", "--format=%an <%ae>%n%cn <%ce>", "HEAD", cwd=Path(path))
    assert identity.splitlines() == ["Repo User <repo@example.org>",
                                    "Syqenza <syqenza@local>"]


def test_git_identity_reads_global_config_not_home_dot_git(tmp_path, monkeypatch):
    """A git repo needs no `~/.git`: `git config` also reads ~/.gitconfig.

    The form's diagnostics must tell a repo without any user.* apart from a
    folder that is not a repository at all.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    repo = tmp_path / "repo"
    repo.mkdir()
    git("init", "-q", "-b", "main", cwd=repo)

    async def scenario():
        empty = await projects_routes.git_identity(path=str(repo))
        assert (empty["name"], empty["email"]) == ("", "")
        assert empty["is_git"] and empty["exists"]
        assert not empty["name_from"]

        (home / ".gitconfig").write_text(
            "[user]\n\tname = Global Dev\n\temail = global@example.com\n", encoding="utf-8")
        found = await projects_routes.git_identity(path=str(repo))
        assert (found["name"], found["email"]) == ("Global Dev", "global@example.com")
        assert found["is_git"] and ".gitconfig" in found["name_from"]
        assert (await worktrees.resolve_author(str(repo))) == ("Global Dev", "global@example.com")

        plain = tmp_path / "plain"
        plain.mkdir()
        plain_found = await projects_routes.git_identity(path=str(plain))
        assert not plain_found["is_git"] and plain_found["exists"]
        assert plain_found["name"] == "Global Dev"      # global config still applies
        missing = await projects_routes.git_identity(path=str(tmp_path / "nope"))
        assert missing == {"name": "", "email": "", "exists": False, "is_git": False,
                           "name_from": "", "email_from": ""}

    asyncio.run(scenario())
