"""From a run to a pull request: what is proposed, pushed and opened."""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest
from app import db as db_mod
from app.api.routes import flows as flows_routes
from app.api.routes.schemas import FlowRunIn, PullRequestIn
from app.models import FlowRun, Project
from app.services import pull_requests
from app_harness import app_env_fixture, make_agent, make_flow, run_app, wait_for_runs  # noqa: F401
from fastapi import HTTPException

GRAPH = {"nodes": [
    {"key": "edit", "kind": "script", "label": "Edit", "command": "echo two > new.txt"},
    {"key": "test", "kind": "script", "label": "Run the tests", "command": "test -f new.txt"}],
    "edges": [{"from": "edit", "to": "test"}]}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture()
def repo(app_env, monkeypatch):
    """The project with one commit and a bare repository as its remote."""
    project = app_env / "project"
    git(project, "init", "-qb", "main")
    git(project, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
        "--allow-empty", "-m", "start")
    git(app_env, "init", "-q", "--bare", "remote.git")
    git(project, "remote", "add", "origin", str(app_env / "remote.git"))
    git(project, "push", "-q", "origin", "main")
    monkeypatch.setattr(pull_requests.shutil, "which", lambda name: None)
    return project


async def finished(graph: dict, **run) -> str:
    flow_id = await make_flow("Add a file", graph)
    started = await flows_routes.run_flow(flow_id, FlowRunIn(
        isolate=run.pop("isolate", True), inputs={"task": "Add new.txt\nwith two"}))
    await wait_for_runs([started["id"]])
    while True:                         # the diff is stored a moment after the status
        view = await flows_routes.get_flow_run(started["id"])
        if "result" in view["flow_run"]["context"]:
            return started["id"]
        await asyncio.sleep(0.05)


def test_a_run_is_pushed_and_can_be_pushed_again(app_env, repo, monkeypatch):
    async def scenario(_queue, _supervisor):
        await make_agent(app_env, "A")
        run_id = await finished(GRAPH)
        plan = await flows_routes.propose_pull_request(run_id)
        assert (plan["title"], plan["base"], plan["gh"]) == ("Add new.txt", "main", False)
        assert "with two" in plan["body"] and "✅ Run the tests" in plan["body"]
        assert "new.txt" in plan["body"]
        assert plan["branch"] == f"syqenza/add-new-txt-{run_id[:8]}"
        assert not git(app_env / "remote.git", "branch", "--list", "syqenza/*")   # only shown
        done = await flows_routes.create_pull_request(run_id, PullRequestIn(title="My title"))
        assert done["created"] is False and done["note"] == "gh is not installed"
        shown = git(app_env / "remote.git", "show", "--name-only", "--format=%s", done["branch"])
        assert shown.split("\n") == ["My title", "", "new.txt"]
        assert git(repo, "status", "--short") == ""          # the checkout is not touched
        # the changes stay visible after the commit, and a second push is harmless
        again = await flows_routes.create_pull_request(run_id, PullRequestIn())
        assert again["branch"] == done["branch"]

    run_app(monkeypatch, scenario)


def test_gh_opens_the_request(app_env, repo, monkeypatch):
    bin_dir = app_env / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(
        f'#!/bin/sh\necho "$@" >> {app_env}/gh.args\ncat > {app_env}/gh.body\n'
        'echo https://github.com/o/r/pull/7\n')
    (bin_dir / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setattr(pull_requests.shutil, "which", lambda name: str(bin_dir / name))
    monkeypatch.setattr(pull_requests, "web_address", lambda url: "https://github.com/o/r")

    async def scenario(_queue, _supervisor):
        agent = await make_agent(app_env, "A")
        graph = {"nodes": [*GRAPH["nodes"],
                           {"key": "say", "kind": "agent", "agent_id": agent, "prompt": "sum up"},
                           {"key": "pr", "kind": "pull_request", "draft": True,
                            "message": "PR: {{ inputs.task.split('\\n')[0] }}"}],
                 "edges": [*GRAPH["edges"], {"from": "test", "to": "say"},
                           {"from": "say", "to": "pr"}]}
        run_id = await finished(graph)
        view = await flows_routes.get_flow_run(run_id)
        node = next(n for n in view["node_runs"] if n["node_key"] == "pr")
        assert (node["status"], node["error"]) == ("succeeded", "")
        assert node["outputs"]["text"] == "https://github.com/o/r/pull/7"
        ctx = view["flow_run"]["context"]
        assert ctx["pull_request"]["created"] is True
        # the step committed everything, and the run still shows what it changed
        assert "new.txt" in ctx["diff_stat"]
        assert view["flow_run"]["git_status"] == "ready-to-merge"
        args = (app_env / "gh.args").read_text()
        assert "--base main --title PR: Add new.txt --body-file - --draft" in args
        assert "1 agent step" in (app_env / "gh.body").read_text()
        # pushing again does not open a second one
        await flows_routes.create_pull_request(run_id, PullRequestIn())
        assert (app_env / "gh.args").read_text() == args

    run_app(monkeypatch, scenario)


def test_a_run_merged_here_goes_on_to_the_main_branch(app_env, repo, monkeypatch):
    async def scenario(_queue, _supervisor):
        await make_agent(app_env, "A")
        git(repo, "checkout", "-qb", "feature")
        run_id = await finished(GRAPH)
        async with db_mod.session_scope() as s:       # as an older version left it
            run = await s.get(FlowRun, run_id)
            ctx = {k: v for k, v in run.context.items() if k not in ("fork_commit", "base_commit")}
            run.context = {**ctx, "target_branch": "feature", "diff_stat": ""}
        tree, branch = ctx["worktree_path"], ctx["worktree_branch"]
        git(Path(tree), "add", "-A")
        git(Path(tree), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "work")
        assert (await flows_routes.propose_pull_request(run_id))["base"] == "feature"
        git(repo, "merge", "-q", branch)
        git(repo, "remote", "set-head", "origin", "main")
        plan = await flows_routes.propose_pull_request(run_id)
        assert plan["base"] == "main" and "new.txt" in plan["body"]
        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "-q", branch)
        with pytest.raises(HTTPException) as caught:
            await flows_routes.propose_pull_request(run_id)
        assert "already in “main”" in caught.value.detail

    run_app(monkeypatch, scenario)


def test_a_run_whose_folders_were_moved(app_env, repo, monkeypatch):
    async def scenario(_queue, _supervisor):
        await make_agent(app_env, "A")
        run_id, merged_id = await finished(GRAPH), await finished(GRAPH)
        moved = repo.rename(app_env / "moved")
        with pytest.raises(HTTPException) as caught:
            await flows_routes.propose_pull_request(run_id)
        assert caught.value.status_code == 400 and "set the new folder" in caught.value.detail
        async with db_mod.session_scope() as s:
            run = await s.get(FlowRun, run_id)
            (await s.get(Project, run.project_id)).root_path = str(moved)
        # the copies were moved too: the recorded path is of another data folder
        for ident in (run_id, merged_id):
            async with db_mod.session_scope() as s:
                run = await s.get(FlowRun, ident)
                name = Path(run.context["worktree_path"]).name
                run.context = {**run.context, "worktree_path": f"/gone/worktrees/{name}"}
        plan = await flows_routes.propose_pull_request(run_id)
        assert "new.txt" in plan["body"]
        done = await flows_routes.create_pull_request(run_id, PullRequestIn())
        assert "new.txt" in git(app_env / "remote.git", "show", "--name-only", done["branch"])
        result = await flows_routes.merge_flow_run(merged_id)
        assert result["ok"] and (moved / "new.txt").exists()

    run_app(monkeypatch, scenario)


def test_what_cannot_be_proposed_says_why(app_env, repo, monkeypatch):
    async def refused(run_id: str) -> str:
        with pytest.raises(HTTPException) as caught:
            await flows_routes.create_pull_request(run_id, PullRequestIn())
        return caught.value.detail

    async def scenario(_queue, _supervisor):
        await make_agent(app_env, "A")
        idle = {"nodes": [{"key": "a", "kind": "script", "command": "true"}], "edges": []}
        assert "changed no files" in await refused(await finished(idle))
        assert "separate copy" in await refused(await finished(idle, isolate=False))
        run_id = await finished(GRAPH)
        with pytest.raises(HTTPException) as caught:
            await flows_routes.create_pull_request(run_id, PullRequestIn(base="--upload-pack=x"))
        assert "invalid branch name" in caught.value.detail
        git(repo, "remote", "set-url", "origin", "https://user:s3cret@127.0.0.1:9/o/r.git")
        message = await refused(run_id)
        assert "push" in message and "s3cret" not in message
        git(repo, "remote", "remove", "origin")
        assert "no remote" in await refused(run_id)

    run_app(monkeypatch, scenario)


@pytest.mark.parametrize("url,web", [
    ("git@github.com:o/r.git", "https://github.com/o/r"),
    ("https://user:tok@github.com/o/r.git", "https://github.com/o/r"),
    ("ssh://git@gitlab.example.com:2222/a/b/c.git", "https://gitlab.example.com/a/b/c"),
    ("https://github.com/o/r", "https://github.com/o/r"),
    ("/srv/git/r.git", ""), ("../r.git", "")])
def test_the_web_address_of_a_remote(url, web):
    assert pull_requests.web_address(url) == web


def test_the_form_of_each_service():
    link = pull_requests.form_link
    assert link("git@github.com:o/r.git", "main", "a/b", "T", "B").startswith(
        "https://github.com/o/r/compare/main...a/b?expand=1&title=T")
    assert "merge_request%5Bsource_branch%5D=a%2Fb" in link(
        "git@gitlab.com:o/r.git", "main", "a/b", "T", "B")
    assert "source=a%2Fb" in link("git@bitbucket.org:o/r.git", "main", "a/b", "T", "B")
    assert link("/local.git", "main", "x", "T", "B") == ""
