"""Auto-merge of a finished run into its target branch (`merge_on_finish`).

The happy path runs a script-only flow in an isolated worktree and checks the
change landed on the target branch; the gate test moves the target tip under
the run and checks the merge is refused, not silently rebased.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import sqlalchemy as sa

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app.models import FlowRun, Project
from app.services import worktrees
from app_harness import app_env_fixture, make_agent, make_flow, run_app, wait_for_runs  # noqa: F401


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _init_repo(project: Path) -> None:
    git("init", "-q", "-b", "main", cwd=project)
    git("config", "user.email", "t@local", cwd=project)
    git("config", "user.name", "t", cwd=project)
    git("commit", "-q", "--allow-empty", "-m", "init", cwd=project)


def test_auto_merge_lands_script_changes_on_target(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        await make_agent(app_env, "Solo")          # creates the project
        _init_repo(app_env / "project")
        flow_id = await make_flow("auto", {"nodes": [
            {"key": "s1", "kind": "script", "command": "echo hello > auto.txt"}],
            "edges": []})
        async with db_mod.session_scope() as s:
            run = FlowRun(flow_id=flow_id, project_id=(await s.execute(
                sa.select(Project))).scalars().first().id, status="pending",
                          inputs={}, context={"isolate": True, "target_branch": "main",
                                              "merge_on_finish": True})
            s.add(run)
            await s.flush()
            run_id = run.id
        supervisor.launch(run_id)
        seen = await wait_for_runs([run_id])
        # `succeeded` is set before the diff and the auto-merge run — poll
        # until the merge outcome is recorded in the context.
        for _ in range(200):
            async with db_mod.session_scope() as s:
                seen["context"] = (await s.get(FlowRun, run_id)).context
            if "merged" in seen["context"] or "merge_error" in seen["context"]:
                break
            await asyncio.sleep(0.05)
        return seen

    seen = run_app(monkeypatch, scenario)
    assert seen["final"] == ["succeeded"]
    assert (app_env / "project" / "auto.txt").read_text(encoding="utf-8").startswith("hello")
    assert seen["context"].get("merged") is True
    assert seen["context"].get("merged_into") == "main"


def test_auto_merge_refuses_when_target_moved(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        await make_agent(app_env, "Solo")
        project = app_env / "project"
        _init_repo(project)
        flow_id = await make_flow("auto", {"nodes": [], "edges": []})
        async with db_mod.session_scope() as s:
            run = FlowRun(flow_id=flow_id, status="succeeded", inputs={}, context={})
            s.add(run)
            await s.flush()
            run_id = run.id
        base_commit = await worktrees.resolve_ref(str(project), "main")
        wt = await worktrees.create_worktree(str(project), run_id, prefix="flow",
                                             base_ref="main")
        (Path(wt.path) / "from_run.txt").write_text("run work\n", encoding="utf-8")
        await worktrees.commit_all(wt.path, "run work")
        # The target moves under the run before the merge is attempted.
        (project / "someone_else.txt").write_text("else\n", encoding="utf-8")
        git("add", "-A", cwd=project)
        git("commit", "-q", "-m", "someone else", cwd=project)
        await supervisor._auto_merge(run_id, {
            "worktree_path": wt.path, "worktree_branch": wt.branch,
            "base_root": str(project), "target_branch": "main",
            "base_commit": base_commit})
        async with db_mod.session_scope() as s:
            return (await s.get(FlowRun, run_id)).context

    context = run_app(monkeypatch, scenario)
    assert "moved" in context.get("merge_error", "")
    assert "merged" not in context
    assert not (app_env / "project" / "from_run.txt").exists()
