"""Chaining flows: "start this flow when a run of that flow finishes".

A `flow_run` trigger watches another flow. When one of its runs reaches a final state,
the trigger starts a run of the flow it belongs to — nothing else changes, and the
dependency is a *trigger*, not a lock: the dependent flow can still be started by hand,
and while the watched flow has nothing running the trigger simply waits.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import triggers as triggers_mod
from app.api.routes.schemas import FlowRunIn, TriggerIn
from app.db import Base
from app.flows import engine as engine_mod
from app.models import Flow, FlowRun, NodeRun, Trigger
from app.services import run_settings
from app.services import triggers as svc


# --------------------------------------------------------------------------- #
#  Which finished run counts
# --------------------------------------------------------------------------- #
def test_any_takes_every_outcome():
    for status in ("succeeded", "failed", "cancelled"):
        assert svc.outcome_matches("any", status)


def test_succeeded_only_takes_success():
    assert svc.outcome_matches("succeeded", "succeeded")
    assert not svc.outcome_matches("succeeded", "failed")
    assert not svc.outcome_matches("succeeded", "cancelled")


def test_failed_takes_failed_and_cancelled():
    assert svc.outcome_matches("failed", "failed")
    assert svc.outcome_matches("failed", "cancelled")
    assert not svc.outcome_matches("failed", "succeeded")


# --------------------------------------------------------------------------- #
#  A temporary database with two flows
# --------------------------------------------------------------------------- #
@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'chain.db'}")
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
    monkeypatch.setattr(svc, "session_scope", scope)
    monkeypatch.setattr(engine_mod, "session_scope", scope)
    monkeypatch.setattr(triggers_mod, "session_scope", scope)
    launched: list[str] = []
    monkeypatch.setattr(engine_mod.supervisor, "launch", lambda run_id: launched.append(run_id))
    yield factory, launched
    asyncio.run(engine.dispose())


def _seed_two_flows(factory, *, outcome: str = "any", enabled: bool = True):
    """`first` (watched) and `second` (the one that waits for it)."""
    async def scenario():
        async with factory() as session:
            first = Flow(name="First", graph={"nodes": [], "edges": []})
            second = Flow(name="Second", graph={"nodes": [], "edges": []})
            session.add_all([first, second])
            await session.flush()
            trigger = Trigger(flow_id=second.id, kind="flow_run", name="after First",
                              source_flow_id=first.id, source_outcome=outcome,
                              enabled=enabled, inputs={"task": "carried over"})
            session.add(trigger)
            await session.commit()
            return first.id, second.id, trigger.id

    return asyncio.run(scenario())


def _runs_of(factory, flow_id: str):
    async def read():
        async with factory() as session:
            return (await session.execute(sa.select(FlowRun).where(
                FlowRun.flow_id == flow_id))).scalars().all()
    return asyncio.run(read())


def _trigger(factory, trigger_id: str):
    async def read():
        async with factory() as session:
            return await session.get(Trigger, trigger_id)
    return asyncio.run(read())


# --------------------------------------------------------------------------- #
#  Firing
# --------------------------------------------------------------------------- #
def test_a_finished_run_starts_the_dependent_flow(db):
    factory, launched = db
    first, second, trigger_id = _seed_two_flows(factory)

    fired = asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "run-of-first"))

    assert len(fired) == 1
    runs = _runs_of(factory, second)
    assert len(runs) == 1 and launched == [runs[0].id]
    assert runs[0].status == "pending"
    assert runs[0].inputs == {"task": "carried over"}      # the trigger's own inputs
    # where it came from is in the context, not invented into the inputs
    assert runs[0].context["trigger"]["kind"] == "flow_run"
    assert runs[0].context["trigger"]["source"] == "flow_run"
    assert runs[0].context["upstream"] == {"flow_id": first, "flow_name": "First",
                                          "flow_run_id": "run-of-first",
                                          "status": "succeeded"}
    row = _trigger(factory, trigger_id)
    assert row.last_fired_at is not None
    assert row.last_flow_run_id == runs[0].id


def test_the_outcome_filter_decides(db):
    factory, launched = db
    first, second, _ = _seed_two_flows(factory, outcome="succeeded")

    assert asyncio.run(svc.fire_flow_run_triggers(first, "failed", "r1")) == []
    assert _runs_of(factory, second) == [] and launched == []

    assert len(asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r2"))) == 1
    assert len(_runs_of(factory, second)) == 1


def test_a_disabled_trigger_waits(db):
    factory, launched = db
    first, second, trigger_id = _seed_two_flows(factory, enabled=False)

    assert asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r1")) == []
    assert _runs_of(factory, second) == [] and launched == []
    assert _trigger(factory, trigger_id).last_fired_at is None


def test_another_flow_finishing_changes_nothing(db):
    factory, launched = db
    _first, second, _ = _seed_two_flows(factory)

    assert asyncio.run(svc.fire_flow_run_triggers("some-other-flow", "succeeded", "r1")) == []
    assert _runs_of(factory, second) == [] and launched == []


def test_nothing_happens_while_the_watched_flow_has_no_finished_run(db):
    """The «it just waits» case: no run in progress → no finished run → nothing fires."""
    factory, launched = db
    first, second, _ = _seed_two_flows(factory)

    assert _runs_of(factory, first) == []
    assert asyncio.run(svc.fire_flow_run_triggers(first, "running", "r1")) == []
    assert _runs_of(factory, second) == [] and launched == []


# --------------------------------------------------------------------------- #
#  A chained run does not get a worktree unless the trigger asks for one
# --------------------------------------------------------------------------- #
def test_a_chained_run_shares_the_project_tree_by_default(db):
    """A chain of runs must not leave a worktree behind per hop."""
    factory, _launched = db
    first, second, _ = _seed_two_flows(factory)

    asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r1"))

    runs = _runs_of(factory, second)
    assert [run.context["isolate"] for run in runs] == [False]


def test_a_trigger_can_still_ask_for_a_worktree(db):
    factory, _launched = db
    first, second, trigger_id = _seed_two_flows(factory)

    async def switch_on():
        async with factory() as session:
            row = await session.get(Trigger, trigger_id)
            row.isolate = True
            await session.commit()

    asyncio.run(switch_on())
    asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r1"))

    assert [run.context["isolate"] for run in _runs_of(factory, second)] == [True]


def test_a_manual_run_is_not_isolated_unless_asked():
    """Nothing said is as the flow says, and a flow that says nothing uses the shared tree."""
    assert FlowRunIn().isolate is None
    assert run_settings.copy_for(Flow(name="F", graph={}), {})["isolate"] is False
    assert FlowRunIn(isolate=True).isolate is True


def _history(factory, trigger_id: str) -> list[tuple[str, str | None]]:
    async def read():
        async with factory() as session:
            return [(row["status"], row["flow_run_id"])
                    for row in await svc.firings(session, trigger_id)][::-1]
    return asyncio.run(read())


def _set(factory, model, ident: str, **values) -> None:
    async def write():
        async with factory() as session:
            row = await session.get(model, ident)
            for name, value in values.items():
                setattr(row, name, value)
            await session.commit()
    asyncio.run(write())


def test_a_run_that_ends_again_starts_nothing_more(db):
    """It failed at the last step, that step was left out, and it ended again, well."""
    factory, launched = db
    first, second, trigger_id = _seed_two_flows(factory)
    asyncio.run(svc.fire_flow_run_triggers(first, "failed", "r1"))
    assert asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r1")) == []
    [run] = _runs_of(factory, second)
    assert launched == [run.id]
    assert _history(factory, trigger_id) == [("started", run.id), ("skipped", run.id)]
    # the next run of the watched flow is another matter
    assert len(asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r2"))) == 1


def test_a_cancelled_start_after_a_failure_does_not_count_when_the_run_ends_well(db):
    factory, launched = db
    first, _second, _ = _seed_two_flows(factory)
    asyncio.run(svc.fire_flow_run_triggers(first, "failed", "r1"))
    _set(factory, FlowRun, launched[0], status="cancelled")
    assert asyncio.run(svc.fire_flow_run_triggers(first, "failed", "r1")) == []
    assert len(asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r1"))) == 1
    # that one counts, even when it is cancelled too
    _set(factory, FlowRun, launched[1], status="cancelled")
    assert asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r1")) == []


def test_each_trigger_starts_its_own_run_once(db):
    factory, _ = db
    first, second, _ = _seed_two_flows(factory)

    async def one_more():
        async with factory() as session:
            session.add(Trigger(flow_id=second, kind="flow_run", source_flow_id=first,
                                source_outcome="any"))
            await session.commit()
    asyncio.run(one_more())
    assert len(asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r1"))) == 2
    assert asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r1")) == []


def test_a_started_run_takes_the_branch_of_its_flow(db):
    factory, _ = db
    first, second, trigger_id = _seed_two_flows(factory)
    _set(factory, Flow, second, target_branch=" docs/refresh ")
    asyncio.run(svc.fire_flow_run_triggers(first, "succeeded", "r1"))
    asyncio.run(svc.fire(trigger_id, source="manual"))
    assert [r.context["target_branch"] for r in _runs_of(factory, second)] == ["docs/refresh"] * 2


# --------------------------------------------------------------------------- #
#  The engine calls it when a run really finishes
# --------------------------------------------------------------------------- #
def test_the_engine_starts_dependents_when_a_run_finishes(db):
    factory, _launched = db
    first, second, trigger_id = _seed_two_flows(factory)

    async def seed_run():
        async with factory() as session:
            run = FlowRun(flow_id=first, status="running", inputs={}, context={})
            session.add(run)
            await session.flush()
            session.add(NodeRun(flow_run_id=run.id, node_key="plan", kind="agent",
                                status="succeeded"))
            await session.commit()
            return run.id

    run_id = asyncio.run(seed_run())
    asyncio.run(engine_mod.supervisor._finish(run_id, {"plan": {"status": "succeeded"}}))

    runs = _runs_of(factory, second)
    assert len(runs) == 1, "the dependent flow should have been started"
    assert runs[0].context["upstream"]["flow_run_id"] == run_id
    assert _trigger(factory, trigger_id).last_flow_run_id == runs[0].id


def test_a_failed_run_only_starts_a_trigger_that_waits_for_failures(db):
    factory, _ = db
    first, second, _ = _seed_two_flows(factory, outcome="succeeded")

    async def seed_run():
        async with factory() as session:
            run = FlowRun(flow_id=first, status="running", inputs={}, context={})
            session.add(run)
            await session.flush()
            session.add(NodeRun(flow_run_id=run.id, node_key="plan", kind="agent",
                                status="failed"))
            await session.commit()
            return run.id

    run_id = asyncio.run(seed_run())
    asyncio.run(engine_mod.supervisor._finish(run_id, {"plan": {"status": "failed"}}))

    assert _runs_of(factory, second) == []


# --------------------------------------------------------------------------- #
#  The API: a flow_run trigger has to name the flow it waits for
# --------------------------------------------------------------------------- #
def test_creating_one_requires_a_source_flow(db):
    factory, _ = db
    _first, second, _ = _seed_two_flows(factory)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(triggers_mod.create_trigger(
            second, TriggerIn(kind="flow_run", name="x")))
    assert exc.value.status_code == 400
    assert "pick the flow" in exc.value.detail


def test_a_flow_cannot_wait_for_itself(db):
    factory, _ = db
    _first, second, _ = _seed_two_flows(factory)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(triggers_mod.create_trigger(
            second, TriggerIn(kind="flow_run", source_flow_id=second)))
    assert exc.value.status_code == 400
    assert "own run" in exc.value.detail


def test_the_watched_flow_must_exist(db):
    factory, _ = db
    _first, second, _ = _seed_two_flows(factory)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(triggers_mod.create_trigger(
            second, TriggerIn(kind="flow_run", source_flow_id="nope")))
    assert exc.value.status_code == 404


def test_an_unknown_outcome_is_rejected(db):
    factory, _ = db
    first, second, _ = _seed_two_flows(factory)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(triggers_mod.create_trigger(
            second, TriggerIn(kind="flow_run", source_flow_id=first, source_outcome="maybe")))
    assert exc.value.status_code == 400
    assert "outcome" in exc.value.detail


def test_the_list_names_the_watched_flow(db):
    factory, _ = db
    first, second, _ = _seed_two_flows(factory)

    created = asyncio.run(triggers_mod.create_trigger(
        second, TriggerIn(kind="flow_run", name="after First", source_flow_id=first,
                          source_outcome="failed")))
    assert created["source_flow_id"] == first
    assert created["source_flow_name"] == "First"
    assert created["source_outcome"] == "failed"

    listed = {t["id"]: t for t in asyncio.run(triggers_mod.list_triggers(second))}
    assert listed[created["id"]]["source_flow_name"] == "First"
    assert listed[created["id"]]["source_outcome"] == "failed"


def test_the_worktree_switch_travels_with_the_trigger(db):
    factory, _ = db
    first, second, _ = _seed_two_flows(factory)

    plain = asyncio.run(triggers_mod.create_trigger(
        second, TriggerIn(kind="flow_run", source_flow_id=first)))
    assert plain["isolate"] is False               # off unless asked for

    opted_in = asyncio.run(triggers_mod.create_trigger(
        second, TriggerIn(kind="flow_run", name="with worktree", source_flow_id=first,
                          isolate=True)))
    assert opted_in["isolate"] is True


def test_a_cron_trigger_keeps_its_shape(db):
    factory, _ = db
    _first, second, _ = _seed_two_flows(factory)

    created = asyncio.run(triggers_mod.create_trigger(
        second, TriggerIn(kind="cron", name="nightly", schedule="0 3 * * *")))
    assert "source_flow_name" not in created        # only a flow_run trigger has one
    assert created["schedule"] == "0 3 * * *"
