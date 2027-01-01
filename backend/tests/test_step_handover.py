"""The next step of a flow finds the work of the one before it, or the run stops and says why."""
from __future__ import annotations

import asyncio
import itertools
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from app import db as db_mod
from app.config import Settings, settings
from app.engines.base import TurnRequest
from app.engines.claude import ClaudeEngine
from app.engines.demo import DemoEngine
from app.flows.engine import apply_rerun
from app.models import FlowRun, NodeRun, Turn
from app.services import handover, worktrees
from app_harness import app_env_fixture, make_agent, make_flow, run_app, wait_for_runs  # noqa: F401


def sh(command: str, cwd: Path) -> str:
    return subprocess.run(command, shell=True, cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


@pytest.fixture(name="project")
def project_fixture(app_env, monkeypatch):
    script = str(Path(__file__).with_name("scripted_agent.py"))
    monkeypatch.setattr(DemoEngine, "build_command",
                        lambda _self, req: [sys.executable, script, req.user_prompt])
    repo = app_env / "project"
    sh("git init -qb main && git config user.name t && git config user.email t@t && "
       "echo one > app.py && echo '*.secret' > .gitignore && git add -A && git commit -qm init", repo)
    return repo


def chain(agent: str, *steps: dict) -> dict:
    nodes = [{"key": f"s{n}", "kind": "agent", "agent_id": agent, **step}
             for n, step in enumerate(steps, 1)]
    for node in nodes:
        if node["kind"] == "script":
            node.pop("agent_id")
    return {"nodes": nodes,
            "edges": [{"from": a["key"], "to": b["key"], "condition": "on_success"}
                      for a, b in itertools.pairwise(nodes)]}


def play(app_env, monkeypatch, *steps: dict, context: dict | None = None, then=None):
    """Run the steps one after another: (run status, rows by key, prompts by key)."""
    async def scenario(_queue, supervisor):
        agent = await make_agent(app_env, "Ann")
        flow = await make_flow("F", chain(agent, *steps))
        async with db_mod.session_scope() as s:
            row = FlowRun(flow_id=flow, status="pending", context=(
                {"isolate": True, "isolate_agents": True} if context is None else context))
            s.add(row)
            await s.flush()
            run = row.id
        supervisor.launch(run)
        await wait_for_runs([run])
        if then:
            await then(run)
            await wait_for_runs([run])
        async with db_mod.session_scope() as s:
            rows = {r.node_key: r for r in (await s.execute(sa.select(NodeRun).where(
                NodeRun.flow_run_id == run))).scalars()}
            return (await s.get(FlowRun, run)), rows
    return run_app(monkeypatch, scenario)


def test_the_next_step_has_the_work_and_is_told_what_it_is(app_env, project, monkeypatch):
    run, rows = play(app_env, monkeypatch,
                     {"prompt": "DO: echo two > new.py; echo x > key.secret"},
                     {"prompt": "DO: cat new.py > seen.txt"})
    assert run.status == "succeeded", rows["s1"].error or rows["s2"].error
    tree = Path(run.context["worktree_path"])
    assert (tree / "seen.txt").read_text() == "two\n"
    assert not (project / "new.py").exists()
    prompt = rows["s2"].outputs["prompt"]
    assert "s1: new.py" in prompt and "commit " in prompt
    assert "git ignores them: key.secret" in prompt
    assert f"{settings.worktrees_dir}/node-" in prompt
    assert "earlier steps" not in rows["s1"].outputs["prompt"]


@pytest.mark.parametrize("how", ["EDIT: {main}/app.py", "DO: echo two > {main}/app.py"])
def test_work_in_the_main_folder_stops_the_run(app_env, project, monkeypatch, how):
    """What happened for real: 22 edits in the main checkout, an empty copy, "succeeded"."""
    run, rows = play(app_env, monkeypatch, {"prompt": how.format(main=project)},
                     {"prompt": "DO: touch never"})
    assert (run.status, rows["s1"].status) == ("failed", "failed")
    assert "main folder" in rows["s1"].error and "app.py" in rows["s1"].error
    assert rows["s2"].status == "skipped"
    assert (project / "app.py").read_text() != "one\n"           # left for the user to decide


def test_the_same_holds_when_the_steps_share_the_copy_of_the_run(app_env, project, monkeypatch):
    run, rows = play(app_env, monkeypatch, {"prompt": f"DO: echo two > {project}/app.py"},
                     {"prompt": "DO: touch never"}, context={"isolate": True})
    assert run.status == "failed" and "main folder" in rows["s1"].error


def test_the_user_may_work_in_the_main_folder_meanwhile(app_env, project, monkeypatch):
    (project / "touch.sh").write_text("cd ../project && echo mine > app.py\n")
    sh("git add -A && git commit -qm script", project)
    # the change is there, but nothing the agent did names that folder
    run, rows = play(app_env, monkeypatch, {"prompt": f"DO: cd {app_env}/data && sh ../project/touch.sh"})
    assert run.status == "succeeded", rows["s1"].error
    assert (project / "app.py").read_text() == "mine\n"


def test_a_refused_commit_is_no_success_and_keeps_the_work(app_env, project, monkeypatch):
    hook = project / ".git/hooks/pre-commit"
    hook.write_text("#!/bin/sh\necho no way >&2\nexit 1\n")
    hook.chmod(0o755)

    async def again(run):
        hook.unlink()
        await apply_rerun(run, "s1")
    run, rows = play(app_env, monkeypatch, {"prompt": "DO: date +%N > new.py"}, {"prompt": "x"},
                     then=again)
    assert run.status == "succeeded", rows["s1"].error
    # the copy whose commit was refused was not overwritten by the second try
    copies = [p for p in settings.worktrees_dir.glob("node-*") if (p / "new.py").exists()]
    assert len(copies) == 1


def test_a_refused_commit_says_why(app_env, project, monkeypatch):
    hook = project / ".git/hooks/pre-commit"
    hook.write_text("#!/bin/sh\necho no way >&2\nexit 1\n")
    hook.chmod(0o755)
    run, rows = play(app_env, monkeypatch, {"prompt": "DO: echo two > new.py"}, {"prompt": "x"})
    assert run.status == "failed" and "no way" in rows["s1"].error


def test_commits_on_a_branch_the_agent_made_get_into_the_run(app_env, project, monkeypatch):
    run, _ = play(app_env, monkeypatch, {
        "prompt": "DO: git checkout -qb mine && echo two > new.py && git add -A && git commit -qm mine"},
        {"prompt": "DO: cat new.py > seen.txt"})
    assert run.status == "succeeded"
    assert (Path(run.context["worktree_path"]) / "seen.txt").read_text() == "two\n"


def test_a_step_with_its_own_copy_sees_what_shared_steps_did(app_env, project, monkeypatch):
    run, rows = play(app_env, monkeypatch,
                     {"prompt": "DO: echo two > new.py"},
                     {"kind": "script", "command": "echo three > built.txt"},
                     {"prompt": "DO: cat new.py built.txt > seen.txt", "isolate": True},
                     context={"isolate": True})
    assert run.status == "succeeded", [r.error for r in rows.values()]
    assert (Path(run.context["worktree_path"]) / "seen.txt").read_text() == "two\nthree\n"
    assert "s1: new.py" in rows["s3"].outputs["prompt"]          # looked up past the script


def test_a_run_in_the_main_folder_is_left_alone(app_env, project, monkeypatch):
    run, rows = play(app_env, monkeypatch, {"prompt": "DO: echo two > app.py"}, context={})
    assert run.status == "succeeded"
    assert "Where you work" not in rows["s1"].outputs["prompt"]


def test_who_changed_the_main_folder():
    def blame(*events):
        return handover.blame(list(events), "/p/app", "/p/app/data/worktrees/x", ["a.py"])

    def call(tool, **data):
        return "tool.call", {"tool": tool, "input": data}
    assert blame() == ([], ["a.py"])                         # an engine that reports nothing
    assert blame(call("Read", file_path="/p/app/a.py")) == ([], [])
    assert blame(call("Edit", file_path="/p/app/data/worktrees/x/a.py")) == ([], [])
    assert blame(call("Edit", file_path="/p/app/a.py")) == (["a.py"], ["a.py"])
    assert blame(call("Bash", command="cd /p/app && make")) == ([], ["a.py"])
    assert blame(call("Bash", command="cd /p/app-two && make")) == ([], [])


def test_claude_gets_a_rule_against_edits_in_the_main_folder(tmp_path):
    def argv(cwd, preset="autonomous"):
        (tmp_path / cwd).mkdir(parents=True, exist_ok=True)
        return ClaudeEngine().build_command(TurnRequest(
            turn_id="t", prompt="p", user_prompt="p", cwd=str(tmp_path / cwd), allow_dangerous=True,
            permission_preset=preset, engine_opts={"keep_out_of": str(tmp_path / "main")}))
    rule = f"Edit(/{tmp_path}/main/**)"
    assert rule in argv("copy") and rule in argv("copy", "safe-edit")
    assert rule not in argv("main/data/worktrees/x")         # it would block the work itself


def test_copies_are_never_inside_a_repository(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SYQENZA_WORKTREES_DIR", raising=False)
    (tmp_path / "app/.git").mkdir(parents=True)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "app/backend/data"))
    first = Settings().worktrees_dir
    assert first.parent == tmp_path / "home/.syqenza/worktrees"
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "elsewhere"))
    assert Settings().worktrees_dir == tmp_path / "elsewhere/worktrees"
    monkeypatch.setenv("SYQENZA_WORKTREES_DIR", str(tmp_path / "big-disk"))
    assert Settings().worktrees_dir == tmp_path / "big-disk"


def test_an_old_copy_is_still_found(app_env, project):
    async def scenario():
        old = await worktrees.create_worktree(str(project), "run-1", prefix="flow",
                                              dest=settings.data_dir / "worktrees" / "run-1")
        object.__setattr__(settings, "worktrees_root", str(app_env / "new-place"))
        try:
            return old.path, await worktrees.locate({
                "worktree_branch": old.branch, "base_root": str(project),
                "worktree_path": "/moved/away/run-1"})
        finally:
            object.__setattr__(settings, "worktrees_root", "")
    path, (_repo, found) = asyncio.run(scenario())
    assert found == path


def test_the_report_of_a_turn_survives_its_end(app_env, project, monkeypatch):
    _run, rows = play(app_env, monkeypatch, {"prompt": "DO: echo two > new.py"})

    async def read():
        async with db_mod.session_scope() as s:
            return (await s.get(Turn, rows["s1"].turn_id)).output["handover"]["changed"]
    assert asyncio.run(read()) == ["new.py"]
