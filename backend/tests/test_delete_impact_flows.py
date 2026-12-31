"""Delete-impact and opt-in purge for DELETE /flows/{id} and /flow-runs/{id}."""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app.api.routes import flows as flows_routes
from app.config import settings
from app.models import Agent, ChatSession, Flow, FlowRun, NodeRun, PlanRun, Turn
from app.services import worktrees
from app_harness import app_env_fixture  # noqa: F401


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _branch_exists(repo: Path, name: str) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", f"refs/heads/{name}"],
                          cwd=repo, capture_output=True).returncode == 0


async def _seed(app_env, *, plan_shared=False):
    """A flow with a parent run and a child sub-flow run, each with a worktree."""
    repo = Path(app_env) / "repo"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    _git("-c", "user.name=t", "-c", "user.email=t@local", "commit",
         "--allow-empty", "-m", "init", cwd=repo)
    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("-c", "user.name=t", "-c", "user.email=t@local", "commit", "-m", "base", cwd=repo)
    parent_wt = await worktrees.create_worktree(str(repo), "parent-1", prefix="flow")
    child_wt = await worktrees.create_worktree(str(repo), "child-1", prefix="flow")
    patch = settings.artifacts_dir / "parent.patch"
    patch.parent.mkdir(parents=True, exist_ok=True)
    patch.write_text("patch\n", encoding="utf-8")
    ids = {}
    async with db_mod.session_scope() as db:
        agent = Agent(name="A", slug="a", engine="demo")
        flow = Flow(name="F", graph={"nodes": [], "edges": []})
        db.add_all([agent, flow])
        await db.flush()
        plan = None
        if plan_shared:
            plan = PlanRun(chain_name="line", status="succeeded", context={
                "worktree_path": parent_wt.path, "worktree_branch": parent_wt.branch,
                "base_root": str(repo)})
            db.add(plan)
            await db.flush()
        parent = FlowRun(flow_id=flow.id, status="succeeded", context={
            "worktree_path": parent_wt.path, "worktree_branch": parent_wt.branch,
            "base_root": str(repo), "diff_patch_path": str(patch)}
            | ({"plan_run_id": plan.id} if plan else {}))
        db.add(parent)
        await db.flush()
        child = FlowRun(flow_id=flow.id, status="succeeded", parent_run_id=parent.id,
                        context={"worktree_path": child_wt.path,
                                 "worktree_branch": child_wt.branch,
                                 "base_root": str(repo)})
        db.add(child)
        await db.flush()
        for run in (parent, child):
            session = ChatSession(agent_id=agent.id, title="node chat")
            db.add(session)
            await db.flush()
            node = NodeRun(flow_run_id=run.id, node_key="n1", status="succeeded",
                           session_id=session.id)
            db.add(node)
            await db.flush()
            log_path = settings.logs_dir / f"{run.id}.jsonl"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text("{}\n", encoding="utf-8")
            db.add(Turn(session_id=session.id, node_run_id=node.id, status="succeeded",
                        log_path=str(log_path)))
        ids = {"flow": flow.id, "parent": parent.id, "child": child.id,
               "parent_wt": parent_wt.path, "parent_branch": parent_wt.branch,
               "child_wt": child_wt.path, "child_branch": child_wt.branch,
               "patch": str(patch), "repo": str(repo),
               "plan": plan.id if plan else None}
    return ids


def _scenario(app_env, body, **kwargs):
    async def main():
        await db_mod.init_db()
        return await body(**kwargs)
    return asyncio.run(main())


def test_run_delete_impact_includes_child_and_db_counts(app_env):
    async def body():
        ids = await _seed(app_env)
        return ids, await flows_routes.flow_run_delete_impact(ids["parent"])
    ids, impact = _scenario(app_env, body)
    assert impact["run_ids"] == [ids["parent"], ids["child"]]
    assert impact["db"] == {"flow_runs": 2, "node_runs": 2, "turns": 2, "sessions": 2}
    assert {w["path"] for w in impact["worktrees"]} == {ids["parent_wt"], ids["child_wt"]}
    assert {b["name"] for b in impact["branches"]} == {ids["parent_branch"], ids["child_branch"]}
    assert ids["patch"] in {f["path"] for f in impact["files"]}
    assert len(impact["files"]) == 3  # the patch plus both turn logs
    assert impact["skipped"] == []


def test_delete_run_without_purge_keeps_disk(app_env):
    async def body():
        ids = await _seed(app_env)
        result = await flows_routes.delete_flow_run(ids["parent"])
        async with db_mod.session_scope() as db:
            assert await db.get(FlowRun, ids["parent"]) is None
            assert await db.get(FlowRun, ids["child"]) is None
            assert (await db.execute(sa.select(NodeRun))).scalars().all() == []
            assert (await db.execute(sa.select(Turn))).scalars().all() == []
            assert (await db.execute(sa.select(ChatSession))).scalars().all() == []
        return ids, result
    ids, result = _scenario(app_env, body)
    assert result == {"ok": True}
    assert Path(ids["parent_wt"]).is_dir() and Path(ids["child_wt"]).is_dir()
    assert _branch_exists(Path(ids["repo"]), ids["parent_branch"])
    assert Path(ids["patch"]).exists()


def test_delete_run_with_purge_cleans_disk(app_env):
    async def body():
        ids = await _seed(app_env)
        return ids, await flows_routes.delete_flow_run(ids["parent"], purge=True)
    ids, result = _scenario(app_env, body)
    assert result["purged"] is True
    assert sorted(result["purge"]["removed_worktrees"]) == sorted([ids["parent_wt"], ids["child_wt"]])
    assert sorted(result["purge"]["removed_branches"]) == sorted([ids["parent_branch"], ids["child_branch"]])
    assert ids["patch"] in result["purge"]["removed_files"]
    assert len(result["purge"]["removed_files"]) == 3
    assert not Path(ids["parent_wt"]).exists() and not Path(ids["child_wt"]).exists()
    assert not _branch_exists(Path(ids["repo"]), ids["parent_branch"])


def test_flow_delete_impact_and_delete_removes_sessions(app_env):
    async def body():
        ids = await _seed(app_env)
        impact = await flows_routes.flow_delete_impact(ids["flow"])
        result = await flows_routes.delete_flow(ids["flow"])
        async with db_mod.session_scope() as db:
            assert await db.get(Flow, ids["flow"]) is None
            assert (await db.execute(sa.select(ChatSession))).scalars().all() == []
            assert (await db.execute(sa.select(Turn))).scalars().all() == []
        return ids, impact, result
    ids, impact, result = _scenario(app_env, body)
    assert impact["kind"] == "flow" and impact["db"]["flow_runs"] == 2
    assert result == {"ok": True}
    assert Path(ids["parent_wt"]).is_dir()  # no purge: disk untouched


def test_plan_shared_worktree_is_skipped_with_warning(app_env):
    async def body():
        ids = await _seed(app_env, plan_shared=True)
        impact = await flows_routes.flow_run_delete_impact(ids["parent"])
        result = await flows_routes.delete_flow_run(ids["parent"], purge=True)
        return ids, impact, result
    ids, impact, result = _scenario(app_env, body)
    parent_entry = next(w for w in impact["worktrees"] if w["path"] == ids["parent_wt"])
    assert parent_entry["skipped"] is True
    assert any("plan run" in w and ids["plan"] in w for w in impact["warnings"])
    assert Path(ids["parent_wt"]).is_dir()
    assert _branch_exists(Path(ids["repo"]), ids["parent_branch"])
    # The child's own worktree was still purged.
    assert not Path(ids["child_wt"]).exists()
    assert result["purge"]["removed_worktrees"] == [ids["child_wt"]]


def test_delete_impact_404s(app_env):
    async def body():
        await db_mod.init_db()
        with pytest.raises(HTTPException) as exc:
            await flows_routes.flow_run_delete_impact("missing")
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            await flows_routes.flow_delete_impact("missing")
        assert exc.value.status_code == 404
    _scenario(app_env, body)
