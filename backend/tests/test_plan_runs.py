"""Plan runs — a chain of flows executed as one unit.

The drawing half of **Planned** is tested in `test_chains.py`: dropping flows on the
canvas, every arrow becoming an ordinary trigger, the graph the view gets back. This
file is the other half — pressing *Run* on a chain:

  * the flows run in the order of the line, one after another,
  * the arrow into a step is a condition: an `on failure` arrow carries the line on when
    the flow before it failed, an `on success` arrow stops it and skips the rest,
  * the output of the flow that finished reaches the flow that comes next,
  * an isolated plan works in ONE worktree, so the second flow sees the first one's
    changes and the whole line is one branch to merge,
  * a cancelled plan stops the flow in flight and never starts the rest,
  * a restart of the process resumes a plan where it was,
  * and a plan never fires its own chain's triggers (which would run every step twice).

The flows themselves are real: the engine runs them for real, against a throwaway
database, an empty graph or a `script` node that touches a file. Nothing is mocked
beyond `session_scope` (the routes and the engines open their own sessions).
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import chains as chains_mod
from app.api.routes import flows as flows_mod
from app.api.routes.schemas import ChainStepIn, FlowChainIn, PlanRunIn
from app.config import settings
from app.db import Base
from app.flows import engine as flow_engine
from app.flows import plans
from app.models import Flow, FlowChain, FlowRun, PlanRun, PlanStepRun, Project, Trigger, utcnow
from app.services import triggers as triggers_svc


# --------------------------------------------------------------------------- #
#  The harness: one throwaway database, one throwaway DATA_DIR
# --------------------------------------------------------------------------- #
@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'plans.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(prepare())
    for module in (chains_mod, plans, flow_engine, triggers_svc, flows_mod):
        monkeypatch.setattr(module, "session_scope", scope)
    monkeypatch.setattr(plans, "POLL_S", 0.1)      # the executor's tick — tests need speed

    # worktrees / artifacts go under tmp_path, not into the repository's data dir
    data = tmp_path / "data"
    for sub in ("", "worktrees", "logs", "artifacts"):
        (data / sub).mkdir(parents=True, exist_ok=True)
    previous = settings.data_dir
    object.__setattr__(settings, "data_dir", data)
    yield factory
    object.__setattr__(settings, "data_dir", previous)
    asyncio.run(engine.dispose())


def _git_repo(path: Path) -> Path:
    """A tiny repository — the plan's shared worktree needs something to branch from."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "README.md").write_text("plan test\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(path), *args], check=True,
                       capture_output=True)
    return path


def _seed(factory, flows: list[dict], project_id: str | None = None) -> list[str]:
    """Creates the flows (name + graph) and returns their ids, in the order given.

    Flows live in a project now (plans derive theirs from the line's flows), so
    a call without a project joins a lazily created default one.
    """
    async def scenario():
        async with factory() as session:
            pid = project_id
            if pid is None:
                existing = (await session.execute(
                    sa.select(Project).order_by(Project.created_at).limit(1))
                    ).scalars().first()
                if existing is None:
                    existing = Project(name="Default", root_path="/tmp/orchestrator-test")
                    session.add(existing)
                    await session.flush()
                pid = existing.id
            for item in flows:
                session.add(Flow(name=item["name"], project_id=pid,
                                 graph=item.get("graph") or {"nodes": [], "edges": []}))
            await session.flush()
            rows = (await session.execute(
                sa.select(Flow).order_by(Flow.created_at))).scalars().all()
            ids = [row.id for row in rows]
            await session.commit()
            return ids
    return asyncio.run(scenario())


def _project(factory, root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)      # the directory the flows work in

    async def scenario():
        async with factory() as session:
            project = Project(name="Repo", root_path=str(root))
            session.add(project)
            await session.flush()
            project_id = project.id
            await session.commit()
            return project_id
    return asyncio.run(scenario())


def _chain(factory, name: str, steps: list[dict]) -> str:
    chain = asyncio.run(chains_mod.create_chain(FlowChainIn(
        name=name, steps=[ChainStepIn(**step) for step in steps])))
    return chain["id"]


async def _start(factory, chain_id: str, inputs: dict | None = None,
                 isolate: bool = False) -> str:
    """What `POST /api/flow-chains/{id}/run` does, without the HTTP layer."""
    async with factory() as session:
        chain = await session.get(FlowChain, chain_id)
        plan = await plans.create_plan_run(session, chain, inputs=inputs or {},
                                           isolate=isolate, source="test")
        plan_id = plan.id
        await session.commit()
    plans.supervisor.launch(plan_id)
    return plan_id


def _run(factory, chain_id: str, inputs: dict | None = None, isolate: bool = False,
         timeout: float = 90.0) -> dict:
    """Starts a plan and waits for it to reach a final state; returns the plan + steps.

    Starting and waiting share ONE event loop on purpose: the executor is an asyncio
    task, so a loop that closed between the two would throw the plan away.
    """
    async def scenario():
        plan_id = await _start(factory, chain_id, inputs, isolate)
        waited = 0.0
        while waited < timeout:
            await asyncio.sleep(0.1)
            waited += 0.1
            async with factory() as session:
                plan = await session.get(PlanRun, plan_id)
                if plan is not None and plan.status in plans.PLAN_DONE:
                    break
        return await chains_mod.get_plan_run(plan_id)
    return asyncio.run(scenario())


def _statuses(plan: dict) -> list[str]:
    return [step["status"] for step in plan["steps"]]


def _condition(plan: dict, position: int) -> str:
    return plan["steps"][position]["condition"]


# --------------------------------------------------------------------------- #
#  The line runs, in order
# --------------------------------------------------------------------------- #
def test_a_plan_runs_the_flows_of_the_chain_in_order(db):
    factory = db
    plan_flow, code, ship = _seed(factory, [{"name": name}
                                            for name in ("Plan", "Code", "Ship")])
    chain_id = _chain(factory, "Release", [
        {"flow_id": plan_flow, "kind": "cron", "schedule": "0 3 * * *"},
        {"flow_id": code, "source_outcome": "succeeded"},
        {"flow_id": ship, "source_outcome": "succeeded"},
    ])

    plan = _run(factory, chain_id, inputs={"task": "ship it"})

    assert plan["status"] == "succeeded"
    assert plan["total"] == 3 and plan["position"] == 2
    assert _statuses(plan) == ["succeeded", "succeeded", "succeeded"]
    assert [step["flow_name"] for step in plan["steps"]] == ["Plan", "Code", "Ship"]
    # the head has no arrow into it; the other two carry what the canvas said
    assert [_condition(plan, index) for index in range(3)] == ["any", "succeeded", "succeeded"]
    # every step really ran a flow run of its own flow, and they ran in that order
    runs = asyncio.run(_flow_runs(factory))
    assert [run.flow_id for run in runs] == [plan_flow, code, ship]
    assert [step["flow_run_id"] for step in plan["steps"]] == [run.id for run in runs]
    assert all(run.status == "succeeded" for run in runs)
    # …and every one of them knows it belongs to the plan
    assert {run.context.get("plan_run_id") for run in runs} == {plan["id"]}
    assert {run.inputs.get("task") for run in runs} == {"ship it"}


async def _flow_runs(factory) -> list[FlowRun]:
    async with factory() as session:
        return list((await session.execute(
            sa.select(FlowRun).order_by(FlowRun.created_at, FlowRun.id))).scalars().all())


def test_the_output_of_one_flow_reaches_the_next_one(db, tmp_path):
    factory = db
    project = _project(factory, tmp_path / "repo")
    first, second = _seed(factory, [
        {"name": "Plan", "graph": {"nodes": [
            {"key": "say", "kind": "script", "label": "say",
             "command": "printf 'the answer is 42'"}], "edges": []}},
        {"name": "Code"},
    ], project_id=project)
    chain_id = _chain(factory, "Handover", [
        {"flow_id": first}, {"flow_id": second, "source_outcome": "succeeded"},
    ])

    plan = _run(factory, chain_id, inputs={"task": "think"})
    assert plan["status"] == "succeeded"

    second_run = asyncio.run(_flow_run_of(factory, plan["steps"][1]["flow_run_id"]))
    upstream = second_run.inputs["upstream"]
    assert upstream["flow_name"] == "Plan"
    assert upstream["status"] == "succeeded"
    assert upstream["flow_run_id"] == plan["steps"][0]["flow_run_id"]
    # the structured result of the previous flow travels too — templates read
    # `inputs.upstream.result.nodes.say.text`
    assert "the answer is 42" in upstream["result"]["nodes"]["say"]["text"]
    assert second_run.inputs["task"] == "think"          # the plan's own inputs reach both
    # the same thing is in the run context, so the run detail can say where it came from
    assert second_run.context["upstream"]["flow_name"] == "Plan"
    assert second_run.context["plan_step"]["position"] == 1


async def _flow_run_of(factory, flow_run_id: str) -> FlowRun:
    async with factory() as session:
        return await session.get(FlowRun, flow_run_id)


# --------------------------------------------------------------------------- #
#  The arrows decide whether the line goes on
# --------------------------------------------------------------------------- #
def test_an_arrow_that_wants_success_stops_the_line_when_a_flow_fails(db, tmp_path):
    factory = db
    project = _project(factory, tmp_path / "repo")
    broken, following = _seed(factory, [
        {"name": "Build", "graph": {"nodes": [
            {"key": "boom", "kind": "script", "label": "boom",
             "command": "echo 'no compiler'; exit 3"}], "edges": []}},
        {"name": "Publish"},
    ], project_id=project)
    chain_id = _chain(factory, "Release", [
        {"flow_id": broken}, {"flow_id": following, "source_outcome": "succeeded"},
    ])

    plan = _run(factory, chain_id)

    assert plan["status"] == "failed"
    assert _statuses(plan) == ["failed", "skipped"]
    assert "Build" in plan["error"]
    # the skipped step says why it never ran, instead of just sitting there
    assert "only continues on succeeded" in plan["steps"][1]["error"]
    # nothing was started for the skipped flow
    assert plan["steps"][1]["flow_run_id"] is None


def test_an_arrow_that_wants_a_failure_carries_the_line_to_the_recovery_flow(db, tmp_path):
    factory = db
    project = _project(factory, tmp_path / "repo")
    broken, recover = _seed(factory, [
        {"name": "Build", "graph": {"nodes": [
            {"key": "boom", "kind": "script", "label": "boom", "command": "exit 2"}],
            "edges": []}},
        {"name": "Recover"},
    ], project_id=project)
    chain_id = _chain(factory, "With a fallback", [
        {"flow_id": broken}, {"flow_id": recover, "source_outcome": "failed"},
    ])

    plan = _run(factory, chain_id)

    # the failure was handled by an `on failure` arrow: the line went on and finished
    assert _statuses(plan) == ["failed", "succeeded"]
    assert plan["status"] == "succeeded"
    assert plan["steps"][1]["flow_run_id"] is not None


def test_the_last_flow_failing_makes_the_whole_plan_fail(db, tmp_path):
    factory = db
    project = _project(factory, tmp_path / "repo")
    first, second = _seed(factory, [
        {"name": "One"},
        {"name": "Two", "graph": {"nodes": [
            {"key": "boom", "kind": "script", "label": "boom",
             "command": "echo 'tests are red'; exit 1"}], "edges": []}},
    ], project_id=project)
    chain_id = _chain(factory, "Two", [{"flow_id": first}, {"flow_id": second}])

    plan = _run(factory, chain_id)

    assert plan["status"] == "failed"
    assert _statuses(plan) == ["succeeded", "failed"]
    assert "Two" in plan["error"]


def test_a_plan_with_a_single_flow_is_still_a_plan(db):
    factory = db
    only, = _seed(factory, [{"name": "Only"}])
    chain_id = _chain(factory, "Solo", [{"flow_id": only, "kind": "webhook"}])

    plan = _run(factory, chain_id)

    assert plan["status"] == "succeeded"
    assert _statuses(plan) == ["succeeded"]
    assert plan["total"] == 1


# --------------------------------------------------------------------------- #
#  One worktree for the whole line
# --------------------------------------------------------------------------- #
def test_an_isolated_plan_works_in_one_worktree_for_all_of_its_flows(db, tmp_path):
    factory = db
    repo = _git_repo(tmp_path / "repo")
    project = _project(factory, repo)
    writer, reader = _seed(factory, [
        {"name": "Write", "graph": {"nodes": [
            {"key": "w", "kind": "script", "label": "w",
             "command": "printf 'first\\n' >> shared.txt"}], "edges": []}},
        {"name": "Read", "graph": {"nodes": [
            {"key": "r", "kind": "script", "label": "r",
             "command": "cat shared.txt"}], "edges": []}},
    ], project_id=project)
    chain_id = _chain(factory, "Both", [
        {"flow_id": writer}, {"flow_id": reader, "source_outcome": "succeeded"},
    ])

    plan = _run(factory, chain_id, isolate=True)

    assert plan["status"] == "succeeded"
    tree = plan["worktree"]
    assert tree["worktree_path"], "an isolated plan must own a worktree"
    assert tree["worktree_branch"].startswith("plan/")
    # the second flow read what the first one wrote — that is the whole point of one tree
    read_run = asyncio.run(_flow_run_of(factory, plan["steps"][1]["flow_run_id"]))
    assert read_run.context["worktree_path"] == tree["worktree_path"]
    assert "first" in read_run.context["result"]["nodes"]["r"]["text"]
    # …and the plan is one branch to merge, not one per flow
    assert plan["isolated"] is True


# --------------------------------------------------------------------------- #
#  Cancelling and resuming
# --------------------------------------------------------------------------- #
def test_cancelling_a_plan_stops_the_flow_in_flight_and_the_rest(db, tmp_path):
    factory = db
    project = _project(factory, tmp_path / "repo")
    slow, after = _seed(factory, [
        {"name": "Slow", "graph": {"nodes": [
            {"key": "s", "kind": "script", "label": "s", "command": "sleep 30",
             "timeout_s": 60}], "edges": []}},
        {"name": "After"},
    ], project_id=project)
    chain_id = _chain(factory, "Long", [{"flow_id": slow}, {"flow_id": after}])

    async def scenario():
        plan_id = await _start(factory, chain_id)
        waited = 0.0
        while waited < 30:                    # wait until the first flow is in flight
            await asyncio.sleep(0.1)
            waited += 0.1
            async with factory() as session:
                steps = (await session.execute(sa.select(PlanStepRun).where(
                    PlanStepRun.plan_run_id == plan_id))).scalars().all()
                if any(step.status == "running" for step in steps):
                    break
        result = await plans.cancel_plan_run(plan_id)
        assert result["status"] == "cancelled"
        # the executor notices on its next tick and closes the books
        waited = 0.0
        while waited < 20:
            await asyncio.sleep(0.1)
            waited += 0.1
            async with factory() as session:
                plan = await session.get(PlanRun, plan_id)
                if plan.status == "cancelled" and plan.finished_at is not None:
                    break
        return await chains_mod.get_plan_run(plan_id)
    plan = asyncio.run(scenario())

    assert plan["status"] == "cancelled"
    assert _statuses(plan) == ["cancelled", "cancelled"]
    # the flow run that was in flight did not keep going
    first_run = asyncio.run(_flow_run_of(factory, plan["steps"][0]["flow_run_id"]))
    assert first_run.status == "cancelled"


def test_a_restarted_app_resumes_the_plan_where_it_stopped(db):
    factory = db
    first, second = _seed(factory, [{"name": "One"}, {"name": "Two"}])
    chain_id = _chain(factory, "Two", [{"flow_id": first}, {"flow_id": second}])

    async def scenario():
        # a plan that was running when the process died: the first step's flow run is
        # already finished (the flow engine finished it), the plan never noticed
        async with factory() as session:
            chain = await session.get(FlowChain, chain_id)
            plan = await plans.create_plan_run(session, chain, inputs={}, isolate=False)
            done = FlowRun(flow_id=first, status="succeeded", inputs={}, context={},
                           started_at=utcnow(), finished_at=utcnow())
            session.add(done)
            await session.flush()
            steps = (await session.execute(sa.select(PlanStepRun).where(
                PlanStepRun.plan_run_id == plan.id).order_by(
                PlanStepRun.position))).scalars().all()
            plan.status = "running"
            steps[0].status = "running"
            steps[0].flow_run_id = done.id
            plan_id = plan.id
            await session.commit()
        # what `lifespan` does on startup
        await plans.supervisor.start()
        waited = 0.0
        while waited < 30:
            await asyncio.sleep(0.1)
            waited += 0.1
            async with factory() as session:
                row = await session.get(PlanRun, plan_id)
                if row.status in plans.PLAN_DONE:
                    break
        return await chains_mod.get_plan_run(plan_id)
    plan = asyncio.run(scenario())

    assert plan["status"] == "succeeded"
    assert _statuses(plan) == ["succeeded", "succeeded"]
    # the step whose run was already finished was adopted, not run again
    assert plan["steps"][0]["flow_run_id"] != plan["steps"][1]["flow_run_id"]


# --------------------------------------------------------------------------- #
#  A plan and the triggers of its own chain must not run a step twice
# --------------------------------------------------------------------------- #
def test_a_plan_does_not_fire_the_triggers_of_its_own_chain(db):
    factory = db
    first, second = _seed(factory, [{"name": "One"}, {"name": "Two"}])
    chain_id = _chain(factory, "Two", [
        {"flow_id": first}, {"flow_id": second, "source_outcome": "succeeded"},
    ])

    async def scenario():
        async with factory() as session:
            chain = await session.get(FlowChain, chain_id)
            plan = await plans.create_plan_run(session, chain, inputs={}, isolate=False)
            inside = FlowRun(flow_id=first, status="succeeded", inputs={},
                             context={"plan_run_id": plan.id}, started_at=utcnow(),
                             finished_at=utcnow())
            outside = FlowRun(flow_id=first, status="succeeded", inputs={}, context={},
                              started_at=utcnow(), finished_at=utcnow())
            session.add_all([inside, outside])
            await session.flush()
            inside_id, outside_id = inside.id, outside.id
            await session.commit()
        # a run the plan owns: the chain's arrow must stay out of the way
        assert await triggers_svc.fire_flow_run_triggers(first, "succeeded", inside_id) == []
        # …a run from a chat or a manual flow run is still followed by the trigger
        fired = await triggers_svc.fire_flow_run_triggers(first, "succeeded", outside_id)
        assert len(fired) == 1
        async with factory() as session:
            trigger = await session.get(Trigger, fired[0])
            return trigger
    trigger = asyncio.run(scenario())
    assert trigger.kind == "flow_run"
    assert trigger.source_flow_id == first


# --------------------------------------------------------------------------- #
#  Two flows waiting for each other are refused where they are drawn
# --------------------------------------------------------------------------- #
def test_an_arrow_that_would_close_a_loop_is_refused(db):
    factory = db
    first, second = _seed(factory, [{"name": "One"}, {"name": "Two"}])
    _chain(factory, "Forward", [{"flow_id": first},
                               {"flow_id": second, "source_outcome": "succeeded"}])

    with pytest.raises(HTTPException) as caught:
        _chain(factory, "Back", [{"flow_id": second},
                                 {"flow_id": first, "source_outcome": "succeeded"}])
    assert caught.value.status_code == 400
    assert "loop" in caught.value.detail.lower()
    assert "One" in caught.value.detail and "Two" in caught.value.detail


def test_a_loop_closed_through_a_third_flow_is_refused_too(db):
    factory = db
    first, second, third = _seed(factory, [{"name": name}
                                          for name in ("One", "Two", "Three")])
    _chain(factory, "A", [{"flow_id": first},
                          {"flow_id": second, "source_outcome": "succeeded"}])
    _chain(factory, "B", [{"flow_id": second},
                          {"flow_id": third, "source_outcome": "succeeded"}])

    with pytest.raises(HTTPException) as caught:
        _chain(factory, "C", [{"flow_id": third},
                              {"flow_id": first, "source_outcome": "succeeded"}])
    assert caught.value.status_code == 400
    assert "loop" in caught.value.detail.lower()


# --------------------------------------------------------------------------- #
#  The routes
# --------------------------------------------------------------------------- #
def test_running_the_same_chain_twice_at_once_is_refused(db, tmp_path):
    factory = db
    project = _project(factory, tmp_path / "repo")
    slow, = _seed(factory, [
        {"name": "Slow", "graph": {"nodes": [
            {"key": "s", "kind": "script", "label": "s", "command": "sleep 30",
             "timeout_s": 60}], "edges": []}},
    ], project_id=project)
    chain_id = _chain(factory, "Long", [{"flow_id": slow}])

    async def scenario():
        first = await chains_mod.run_chain(chain_id, PlanRunIn())
        assert first["steps"] == 1
        with pytest.raises(HTTPException) as caught:
            await chains_mod.run_chain(chain_id, PlanRunIn())
        assert caught.value.status_code == 409
        await plans.cancel_plan_run(first["plan_run_id"])
        return first["plan_run_id"]
    plan_id = asyncio.run(scenario())

    async def settle():
        waited = 0.0
        while waited < 20:
            await asyncio.sleep(0.1)
            waited += 0.1
            async with factory() as session:
                row = await session.get(PlanRun, plan_id)
                if row.status in plans.PLAN_DONE:
                    return row.status
        return "still running"
    assert asyncio.run(settle()) == "cancelled"


def test_the_planned_view_lists_the_plans_that_ran(db):
    factory = db
    only, = _seed(factory, [{"name": "Only"}])
    chain_id = _chain(factory, "Solo", [{"flow_id": only}])
    plan = _run(factory, chain_id)

    payload = asyncio.run(chains_mod.list_planned_runs())

    summaries = {item["id"]: item for item in payload["plan_runs"]}
    assert plan["id"] in summaries
    assert summaries[plan["id"]]["status"] == "succeeded"
    assert summaries[plan["id"]]["total"] == 1
    chain = next(item for item in payload["chains"] if item["id"] == chain_id)
    assert chain["last_plan_run"]["id"] == plan["id"]
    assert chain["active_plan_run"] is None


def test_deleting_the_chain_keeps_the_history_of_what_it_ran(db):
    factory = db
    only, = _seed(factory, [{"name": "Only"}])
    chain_id = _chain(factory, "Solo", [{"flow_id": only}])
    plan = _run(factory, chain_id)

    asyncio.run(chains_mod.delete_chain(chain_id))

    async def read():
        async with factory() as session:
            return await session.get(PlanRun, plan["id"])
    stored = asyncio.run(read())
    assert stored is not None                  # the run is history, not part of the drawing
    assert stored.chain_id is None             # the link goes, the record stays
    assert stored.chain_name == "Solo"         # …and it still says what it was
    assert asyncio.run(chains_mod.get_plan_run(plan["id"]))["steps"][0]["status"] == "succeeded"


def test_the_plan_route_says_what_happened_step_by_step(db):
    factory = db
    first, second = _seed(factory, [{"name": "One"}, {"name": "Two"}])
    chain_id = _chain(factory, "Two", [{"flow_id": first},
                                      {"flow_id": second, "source_outcome": "failed"}])
    plan = _run(factory, chain_id)

    # the arrow into the second flow waits for a failure — an empty flow succeeds, so
    # the line stopped there and the plan says which arrow held it back
    assert _statuses(plan) == ["succeeded", "skipped"]
    assert "only continues on failed" in plan["steps"][1]["error"]

    listed = asyncio.run(chains_mod.list_plan_runs(chain_id=chain_id))
    assert [row["id"] for row in listed] == [plan["id"]]
    assert asyncio.run(chains_mod.get_plan_run(plan["id"]))["steps"][0]["flow_run_id"]


def _set_flow_target(factory, flow_id: str, target: str) -> None:
    async def scenario():
        async with factory() as session:
            flow = await session.get(Flow, flow_id)
            flow.target_branch = target
            await session.commit()
    asyncio.run(scenario())


def test_merging_a_plan_goes_to_the_first_flows_target_branch(db, tmp_path):
    factory = db
    repo = _git_repo(tmp_path / "repo")
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "develop"],
                   check=True, capture_output=True)
    project = _project(factory, repo)
    writer = _seed(factory, [{"name": "Write", "graph": {"nodes": [
        {"key": "w", "kind": "script", "label": "w",
         "command": "printf 'plan work\\n' > plan.txt"}], "edges": []}}],
        project_id=project)[0]
    _set_flow_target(factory, writer, "develop")
    chain_id = _chain(factory, "Merge me", [{"flow_id": writer}])

    plan = _run(factory, chain_id, isolate=True)
    assert plan["status"] == "succeeded"

    result = asyncio.run(chains_mod.merge_plan_run(plan["id"]))
    assert result["target"] == "develop"
    assert (repo / "plan.txt").read_text(encoding="utf-8").startswith("plan work")


def test_merging_a_plan_switches_the_repo_to_the_target_branch(db, tmp_path):
    factory = db
    repo = _git_repo(tmp_path / "repo")
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "main"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "develop"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"],
                   check=True, capture_output=True)
    project = _project(factory, repo)
    writer = _seed(factory, [{"name": "Write", "graph": {"nodes": [
        {"key": "w", "kind": "script", "label": "w",
         "command": "printf 'plan work\\n' > plan.txt"}], "edges": []}}],
        project_id=project)[0]
    _set_flow_target(factory, writer, "develop")
    chain_id = _chain(factory, "Switch branch", [{"flow_id": writer}])

    plan = _run(factory, chain_id, isolate=True)
    assert plan["status"] == "succeeded"

    # The repo is on `main`, the target is `develop`: a manual merge switches
    # first instead of refusing, then merges into the target.
    result = asyncio.run(chains_mod.merge_plan_run(plan["id"]))
    assert result["target"] == "develop"
    assert (repo / "plan.txt").read_text(encoding="utf-8").startswith("plan work")
    branch = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref",
                             "HEAD"], capture_output=True, text=True).stdout.strip()
    assert branch == "develop"


def test_a_finished_step_run_merges_the_plan_into_the_first_flows_target(db, tmp_path):
    """Deleting the plan drawing keeps its runs; a finished step run can still
    merge the shared plan worktree — into the first step's target, as the plan
    merge would."""
    factory = db
    repo = _git_repo(tmp_path / "repo")
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "develop"],
                   check=True, capture_output=True)
    project = _project(factory, repo)
    writer, reader = _seed(factory, [
        {"name": "Write", "graph": {"nodes": [
            {"key": "w", "kind": "script", "label": "w",
             "command": "printf 'first\\n' >> shared.txt"}], "edges": []}},
        {"name": "Read", "graph": {"nodes": [
            {"key": "r", "kind": "script", "label": "r",
             "command": "cat shared.txt"}], "edges": []}},
    ], project_id=project)
    _set_flow_target(factory, writer, "develop")
    chain_id = _chain(factory, "Step merge", [
        {"flow_id": writer}, {"flow_id": reader, "source_outcome": "succeeded"}])
    plan = _run(factory, chain_id, isolate=True)
    assert plan["status"] == "succeeded"

    result = asyncio.run(flows_mod.merge_flow_run(plan["steps"][0]["flow_run_id"]))
    assert result["target"] == "develop"
    assert (repo / "shared.txt").read_text(encoding="utf-8").startswith("first")


def test_a_step_run_cannot_merge_while_the_plan_is_running(db, tmp_path):
    factory = db
    repo = _git_repo(tmp_path / "repo")
    project = _project(factory, repo)
    writer = _seed(factory, [{"name": "Write", "graph": {"nodes": [], "edges": []}}],
                   project_id=project)[0]

    async def scenario():
        async with factory() as session:
            plan = PlanRun(chain_id=None, chain_name="Live", status="running",
                           inputs={}, context={}, isolated=True, total=1, position=0)
            session.add(plan)
            await session.flush()
            session.add(PlanStepRun(plan_run_id=plan.id, position=0, flow_id=writer,
                                    flow_name="Write"))
            run = FlowRun(flow_id=writer, project_id=project, status="succeeded",
                          inputs={}, context={"plan_run_id": plan.id,
                                              "worktree_branch": "plan/x",
                                              "base_root": str(repo)})
            session.add(run)
            await session.flush()
            await session.commit()
            return run.id
    run_id = asyncio.run(scenario())

    with pytest.raises(HTTPException) as exc:
        asyncio.run(flows_mod.merge_flow_run(run_id))
    assert exc.value.status_code == 400
    assert "still running" in exc.value.detail


def test_merge_accepts_a_typed_target_over_the_run_default(db, tmp_path):
    """The run view's target input overrides the run's stored default — the
    merge lands where the user typed, still only when the repo is on it."""
    from app.api.routes.schemas import MergeIn
    from app.services import worktrees as wt_svc

    factory = db
    repo = _git_repo(tmp_path / "repo")
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "main"],
                   check=True, capture_output=True)
    project = _project(factory, repo)
    writer = _seed(factory, [{"name": "Write", "graph": {"nodes": [], "edges": []}}],
                   project_id=project)[0]

    async def scenario():
        async with factory() as session:
            run = FlowRun(flow_id=writer, project_id=project, status="succeeded",
                          inputs={}, context={"target_branch": "develop",
                                              "base_root": str(repo)})
            session.add(run)
            await session.flush()
            run_id = run.id
            await session.commit()
        wt = await wt_svc.create_worktree(str(repo), run_id, prefix="flow",
                                          base_ref="main")
        (Path(wt.path) / "typed.txt").write_text("typed target\n", encoding="utf-8")
        await wt_svc.commit_all(wt.path, "work")
        async with factory() as session:
            row = await session.get(FlowRun, run_id)
            row.context = {**row.context, "worktree_path": wt.path,
                           "worktree_branch": wt.branch}
            await session.commit()
        return run_id
    run_id = asyncio.run(scenario())

    result = asyncio.run(flows_mod.merge_flow_run(
        run_id, MergeIn(target_branch="main")))
    assert result["target"] == "main"
    assert (repo / "typed.txt").read_text(encoding="utf-8").startswith("typed target")
