"""Finish a run without a step: the last one failed, the work before it is good."""
from __future__ import annotations

import asyncio
import subprocess
import sys
from itertools import pairwise
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app.api.routes import flows as routes
from app.api.routes.schemas import DecisionIn, FlowRerunIn
from app.models import FlowRun, NodeRun, Project
from app_harness import app_env_fixture, make_agent, make_flow, run_app  # noqa: F401


def _repo(path: Path) -> None:
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@local"],
                 ["config", "user.name", "t"], ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", *args], cwd=path, check=True)


def _step(key, command="true", kind="script"):
    return {"key": key, "kind": kind, **({"command": command} if kind == "script" else {})}


def _line(*keys, condition="always"):
    return [{"from": a, "to": b, "condition": condition} for a, b in pairwise(keys)]


async def _start(supervisor, nodes, edges, **context):
    flow_id = await make_flow("f", {"nodes": nodes, "edges": edges})
    async with db_mod.session_scope() as s:
        project = (await s.execute(sa.select(Project))).scalars().first()
        run = FlowRun(flow_id=flow_id, project_id=project.id if project else None, status="pending",
                      inputs={}, context=context)
        s.add(run)
        await s.flush()
        run_id = run.id
    supervisor.launch(run_id)
    return run_id


async def _until(run_id, test):
    for _ in range(400):
        async with db_mod.session_scope() as s:
            run = await s.get(FlowRun, run_id)
            steps = {r.node_key: r for r in (await s.execute(sa.select(NodeRun).where(
                NodeRun.flow_run_id == run_id))).scalars()}
        if test(run, steps):
            return run, steps
        await asyncio.sleep(0.05)
    raise AssertionError(f"still {run.status}: { {k: v.status for k, v in steps.items()} }")


def _closed(run, _steps):
    return run.status in ("succeeded", "failed") and "result" in (run.context or {})


def _out(run_id, key):
    return routes.leave_out_step(run_id, FlowRerunIn(node_key=key))


def test_a_failed_pull_request_is_left_out_and_the_work_merged(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        await make_agent(app_env, "Solo")
        _repo(app_env / "project")
        run_id = await _start(supervisor, [
            _step("work", "echo hello > done.txt"), _step("ok", kind="approval"),
            _step("pr", kind="pull_request")],
            _line("work", "ok", "pr"), isolate=True, target_branch="main")
        _, steps = await _until(run_id, lambda r, s: s.get("ok") and s["ok"].status == "waiting")
        with pytest.raises(HTTPException) as early:
            await _out(run_id, "ok")                      # it asks a human, and the PR waits for it
        await routes.approve_node(steps["ok"].id, DecisionIn(decision="approved"))
        failed, _ = await _until(run_id, _closed)
        before = (failed.status, failed.git_status)
        result = await _out(run_id, "pr")
        run, steps = await _until(run_id, lambda r, s: r.git_status == "ready-to-merge")
        merged = await routes.merge_flow_run(run_id)
        return early.value, before, result, run, steps, merged

    early, before, result, run, steps, merged = run_app(monkeypatch, scenario)
    assert early.status_code == 400 and "pr" in early.detail
    assert before == ("failed", "not-merged")
    assert result["finishes"] is True
    assert (run.status, run.error) == ("succeeded", "")
    assert steps["pr"].status == "skipped" and steps["pr"].outputs["left_out"]["error"]
    assert steps["work"].attempt == 1                     # nothing ran again
    assert merged["ok"] is True
    assert (app_env / "project" / "done.txt").exists()


def test_another_failure_keeps_the_run_failed(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        run_id = await _start(supervisor, [_step("a", "exit 1"), _step("b", "exit 1")], [])
        await _until(run_id, _closed)
        first = await _out(run_id, "b")
        run, _ = await _until(run_id, _closed)
        second = await _out(run_id, "a")
        done, _ = await _until(run_id, lambda r, s: r.status == "succeeded")
        return first, run, second, done

    first, run, second, _ = run_app(monkeypatch, scenario)
    assert (first["finishes"], first["others"]) == (False, ["a"])
    assert (run.status, run.error) == ("failed", "failed nodes: a")
    assert second["finishes"] is True


def test_a_step_that_did_not_start_yet_and_taking_it_back(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        run_id = await _start(supervisor, [_step("slow", "sleep 1"), _step("last", "echo hi")],
                              _line("slow", "last"))
        await _until(run_id, lambda r, s: s.get("slow") and s["slow"].status == "running")
        with pytest.raises(HTTPException):
            await _out(run_id, "slow")                    # it works
        await _out(run_id, "last")
        _, out = await _until(run_id, _closed)
        with pytest.raises(HTTPException):
            await _out(run_id, "slow")                    # it is done
        await routes.rerun_flow_run(run_id, FlowRerunIn(node_key="last"))
        _, back = await _until(run_id, lambda r, s: s["last"].status == "succeeded")
        return out, back

    out, back = run_app(monkeypatch, scenario)
    assert out["last"].status == "skipped" and out["last"].attempt == 0
    assert "left_out" not in back["last"].outputs


def test_a_loop_does_not_bring_a_left_out_step_back(app_env, monkeypatch):
    """`last` is behind a loop that goes around again after it was left out."""
    flag = app_env / "flag"

    async def scenario(queue, supervisor):
        run_id = await _start(supervisor, [
            _step("check", f"test -e {flag}"), _step("fix", f"sleep 1; touch {flag}"),
            _step("last", "echo hi")],
            [{"from": "check", "to": "fix", "condition": "on_failure"},
             {"from": "fix", "to": "check", "condition": "on_success"},
             {"from": "check", "to": "last", "condition": "on_success"}])
        await _until(run_id, lambda r, s: s.get("fix") and s["fix"].status == "running")
        await _out(run_id, "last")
        return await _until(run_id, _closed)

    run, steps = run_app(monkeypatch, scenario)
    assert run.status == "succeeded"
    assert steps["check"].attempt == 2
    assert steps["last"].status == "skipped" and steps["last"].attempt == 0
