"""Chains of flows — drawing a line of flows in Planned.

A chain is the flows in order, each with the trigger that starts its run. The tests
draw one the way the canvas does (drop the flows, set the arrows, name the line),
check the triggers the canvas wrote for them — the same ordinary triggers the Triggers
modal lists — and the graph the Planned view gets back from `GET /api/planned-runs`.

The routes open their own `session_scope`, so the fixture monkeypatches that one name
and the tests call the coroutines directly.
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

from app.api.routes import chains as chains_mod
from app.api.routes import triggers as triggers_mod
from app.api.routes.planned import _planned_payload
from app.api.routes.schemas import ChainStepIn, FlowChainIn, FlowChainPatchIn
from app.db import Base
from app.flows import engine as engine_mod
from app.models import Flow, FlowChain, FlowRun, Project, Trigger
from app.services import triggers as triggers_svc
from app.services.triggers import verify_secret


# --------------------------------------------------------------------------- #
#  The harness: one throwaway database per scenario
# --------------------------------------------------------------------------- #
@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'chains.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    async def prepare():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(prepare())
    monkeypatch.setattr(chains_mod, "session_scope", scope)
    monkeypatch.setattr(triggers_mod, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


def _flows(names: list[str]) -> list[str]:
    """The ids of the flows seeded into the fixture database, in the order given.

    Seeded through the same `session_scope` the routes use (one session per call,
    exactly as a request would), so a test reads
    `plan, code, ship = _flows(["Plan", "Code", "Ship"])` and the ids come back in
    the order the names were given. Flows live in a project now — a "Repo" project
    is created once and every seeded flow joins it (plans derive their project
    from their flows).
    """
    async def scenario():
        async with chains_mod.session_scope() as session:
            project = (await session.execute(
                sa.select(Project).order_by(Project.created_at).limit(1))
                ).scalars().first()
            if project is None:
                project = Project(name="Repo", root_path="/tmp/orchestrator-test")
                session.add(project)
                await session.flush()
            for name in names:
                session.add(Flow(name=name, project_id=project.id,
                                 graph={"nodes": [], "edges": []}))
            await session.flush()
            rows = (await session.execute(
                sa.select(Flow).order_by(Flow.created_at))).scalars().all()
            assert [row.name for row in rows] == names
            return [row.id for row in rows]
    return asyncio.run(scenario())


def _create(factory, name: str, steps: list[dict]) -> dict:
    return asyncio.run(chains_mod.create_chain(FlowChainIn(
        name=name, steps=[ChainStepIn(**step) for step in steps])))


def _chain(factory, chain_id: str) -> dict:
    return asyncio.run(chains_mod.get_chain(chain_id))


def _plain(rows: list) -> list[dict]:
    """Trigger rows as dicts — the columns a test asserts on, without the ORM magic."""
    return [{column.name: getattr(row, column.name) for column in row.__table__.columns}
            for row in rows]


def _planned_of(factory) -> dict:
    """`GET /api/planned-runs` of the fixture database, read straight from the tables."""
    async def read():
        async with factory() as session:
            flows = {flow.id: flow for flow in (
                await session.execute(sa.select(Flow))).scalars().all()}
            triggers = list((await session.execute(sa.select(Trigger))).scalars().all())
            chains = list((await session.execute(sa.select(FlowChain))).scalars().all())
            return await _planned_payload(session, flows, triggers, [], chains)
    return asyncio.run(read())


def _triggers_of(factory, flow_id: str) -> list[dict]:
    async def read():
        async with factory() as session:
            rows = (await session.execute(sa.select(Trigger).where(
                Trigger.flow_id == flow_id).order_by(Trigger.created_at))).scalars().all()
            return _plain(rows)
    return asyncio.run(read())


# --------------------------------------------------------------------------- #
#  Drawing a line: every arrow ends in a trigger
# --------------------------------------------------------------------------- #
def test_a_line_of_three_flows_becomes_three_triggers(db):
    factory = db
    plan, code, ship = _flows(["Plan", "Code", "Ship"])

    chain = _create(factory, "Nightly release", [
        {"flow_id": plan, "kind": "cron", "schedule": "0 3 * * *", "name": "nightly"},
        {"flow_id": code, "source_outcome": "succeeded"},
        {"flow_id": ship, "source_outcome": "failed"},
    ])

    assert chain["name"] == "Nightly release"
    assert chain["enabled"] is True
    assert [step["flow_id"] for step in chain["steps"]] == [plan, code, ship]
    assert [step["flow_name"] for step in chain["steps"]] == ["Plan", "Code", "Ship"]

    # the head of the line — the cron the canvas asked for
    head = chain["steps"][0]["trigger"]
    assert head["kind"] == "cron"
    assert head["schedule"] == "0 3 * * *"
    assert head["name"] == "nightly"
    assert head["flow_id"] == plan

    # the arrow between the first two flows — `flow_run`, watching Plan
    middle = chain["steps"][1]["trigger"]
    assert middle["kind"] == "flow_run"
    assert middle["source_flow_id"] == plan
    assert middle["source_outcome"] == "succeeded"
    assert middle["source_flow_name"] == "Plan"
    assert middle["name"] == "after Plan"

    # the arrow between the last two — watching Code
    tail = chain["steps"][2]["trigger"]
    assert tail["kind"] == "flow_run"
    assert tail["source_flow_id"] == code
    assert tail["source_outcome"] == "failed"

    # …and they are ordinary triggers now: the Triggers modal of a flow sees them
    by_id = {trigger["id"]: trigger for trigger in _triggers_of(factory, code)}
    assert set(by_id) == {middle["id"]}
    assert by_id[middle["id"]]["kind"] == "flow_run"

    listed = asyncio.run(chains_mod.list_chains())
    assert [row["id"] for row in listed] == [chain["id"]]


def test_a_cron_arrow_anywhere_in_the_line_starts_on_its_cron(db):
    factory = db
    first, second, third = _flows(["First", "Second", "Third"])

    chain = _create(factory, "Mixed", [
        {"flow_id": first, "kind": "cron", "schedule": "0 3 * * *"},
        {"flow_id": second, "kind": "cron", "schedule": "30 4 * * *", "name": "second"},
        {"flow_id": third, "source_outcome": "succeeded"},
    ])

    head = chain["steps"][0]["trigger"]
    assert head["kind"] == "cron"
    assert head["schedule"] == "0 3 * * *"

    # the middle flow starts on its own cron — not on the flow before it
    middle = chain["steps"][1]["trigger"]
    assert middle["kind"] == "cron"
    assert middle["schedule"] == "30 4 * * *"
    assert middle["name"] == "second"
    assert middle["source_flow_id"] is None

    # an arrow that carries no kind of its own still waits for the flow before it
    tail = chain["steps"][2]["trigger"]
    assert tail["kind"] == "flow_run"
    assert tail["source_flow_id"] == second


def test_the_ports_of_the_drawing_travel_with_the_step(db):
    factory = db
    first, second = _flows(["First", "Second"])

    chain = _create(factory, "Two", [
        {"flow_id": first},
        {"flow_id": second, "source_outcome": "any",
         "from_port": "bottom", "to_port": "top"},
    ])
    stored = chain["steps"][1]
    assert (stored["from_port"], stored["to_port"]) == ("bottom", "top")

    fresh = _chain(factory, chain["id"])
    assert fresh["steps"][1]["from_port"] == "bottom"


def test_the_drawing_remembers_where_every_flow_sits(db):
    """The canvas lays a line out once and then redraws it where it was left.

    A step carries its `position` — the same contract as a node of a flow — so a save,
    a reload or a different browser brings the same picture back instead of dropping
    every chain into a fresh row at the bottom. Coordinates are geometry and nothing
    more: they never change what runs.
    """
    factory = db
    first, second, third = _flows(["First", "Second", "Third"])

    chain = _create(factory, "Drawn", [
        {"flow_id": first, "position": {"x": 120, "y": 240}},
        {"flow_id": second, "source_outcome": "succeeded",
         "position": {"x": 410.5, "y": 240}},
    ])
    assert [step["position"] for step in chain["steps"]] == [
        {"x": 120.0, "y": 240.0}, {"x": 410.5, "y": 240.0}]

    # …and they come back on the read the view uses, not only on the create answer
    again = _chain(factory, chain["id"])
    assert [step["position"] for step in again["steps"]][1] == {"x": 410.5, "y": 240.0}
    planned = _planned_of(factory)
    assert planned["chains"][0]["steps"][0]["position"] == {"x": 120.0, "y": 240.0}

    # a step that says nothing about where it is keeps saying nothing (the canvas lays
    # that line out itself) …
    other = _create(factory, "Auto", [{"flow_id": first},
                                      {"flow_id": second, "source_outcome": "any"}])
    assert [step["position"] for step in other["steps"]] == [None, None]

    # … and nonsense is dropped instead of stored
    loose = _create(factory, "Loose", [{"flow_id": third, "position": {"x": "left"}}])
    assert loose["steps"][0]["position"] is None


def test_a_moved_step_moves_the_drawing(db):
    """Re-saving the line with new coordinates moves the step — nothing else changes."""
    factory = db
    first, second = _flows(["First", "Second"])
    chain = _create(factory, "Drawn", [{"flow_id": first, "position": {"x": 0, "y": 0}},
                                       {"flow_id": second, "source_outcome": "succeeded",
                                        "position": {"x": 300, "y": 0}}])

    updated = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(
        steps=[ChainStepIn(flow_id=first, trigger_id=chain["steps"][0]["trigger_id"],
                           position={"x": 40, "y": 500}),
               ChainStepIn(flow_id=second, trigger_id=chain["steps"][1]["trigger_id"],
                           position={"x": 340, "y": 500})])))
    assert [step["position"] for step in updated["steps"]] == [{"x": 40.0, "y": 500.0},
                                                              {"x": 340.0, "y": 500.0}]
    # the arrows keep pointing where they did — the step still names its trigger
    assert updated["steps"][1]["trigger"]["kind"] == "flow_run"
    assert updated["steps"][1]["trigger"]["source_flow_id"] == first


def test_a_webhook_plan_hands_out_its_secret_once(db):
    """A plan may start on a webhook — and the secret of that hook is shown once.

    Only the hash of a secret is stored, so a chain that made a webhook trigger must
    hand the plaintext back in the answer that created it (the Triggers modal does the
    same); every later read of the chain has none. Without this a plan started by a
    webhook could be created but never called: nobody would ever know its secret.
    """
    factory = db
    first, second = _flows(["First", "Second"])

    chain = _create(factory, "Hooked", [
        {"flow_id": first, "kind": "webhook"},
        {"flow_id": second, "source_outcome": "succeeded"},
    ])
    head = chain["steps"][0]["trigger_id"]
    secrets = chain["webhook_secrets"]
    assert list(secrets) == [head]
    secret = secrets[head]
    assert len(secret) >= 16

    # it is the secret that opens the hook …
    row = _triggers_of(factory, first)[0]
    assert row["id"] == head and row["kind"] == "webhook"
    assert verify_secret(secret, row["secret_hash"])
    # … and the plaintext is nowhere in what is stored
    assert secret not in str(row)

    # … and it is not handed out a second time
    assert "webhook_secrets" not in _chain(factory, chain["id"])

    # an arrow turned into a webhook later gets its secret the same way
    patched = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=first, kind="cron", schedule="0 4 * * *"),
        ChainStepIn(flow_id=second, source_outcome="succeeded"),
    ])))
    assert "webhook_secrets" not in patched
    again = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=first, trigger_id=patched["steps"][0]["trigger_id"],
                    kind="webhook"),
        ChainStepIn(flow_id=second, trigger_id=patched["steps"][1]["trigger_id"],
                    source_outcome="succeeded"),
    ])))
    assert list(again["webhook_secrets"]) == [patched["steps"][0]["trigger_id"]]


def test_a_head_that_waits_for_nothing_stays_runnable_by_hand(db):
    factory = db
    only, = _flows(["Solo"])

    chain = _create(factory, "Manual", [{"flow_id": only}])
    head = chain["steps"][0]["trigger"]
    assert head is not None
    assert head["kind"] == "flow_run"
    assert head["source_flow_id"] is None        # nothing to wait for — you run it yourself


def test_a_cron_head_keeps_its_schedule(db):
    factory = db
    only, = _flows(["Nightly"])

    chain = _create(factory, "N", [{"flow_id": only, "kind": "cron",
                                    "schedule": "*/30 * * * *"}])
    head = chain["steps"][0]["trigger"]
    assert head["kind"] == "cron"
    assert head["schedule"] == "*/30 * * * *"


def test_a_webhook_head_gets_a_secret(db):
    factory = db
    only, = _flows(["Hook"])

    chain = _create(factory, "H", [{"flow_id": only, "kind": "webhook"}])
    head = chain["steps"][0]["trigger"]
    assert head["kind"] == "webhook"
    assert head["has_secret"] is True
    assert "secret_hash" not in head             # the hash never leaves the database


# --------------------------------------------------------------------------- #
#  A step may name the trigger it already has
# --------------------------------------------------------------------------- #
def test_a_step_keeps_the_trigger_it_names(db):
    factory = db
    first, second = _flows(["First", "Second"])
    head = _create(factory, "Head", [{"flow_id": first, "kind": "cron",
                                      "schedule": "0 4 * * *"}])["steps"][0]
    assert head["trigger"]["id"]

    # an existing flow_run trigger of `Second` — the chain points at it instead of
    # making another one
    async def seed_trigger():
        async with factory() as session:
            trigger = Trigger(flow_id=second, kind="flow_run", name="hand made",
                              source_flow_id=first, source_outcome="failed")
            session.add(trigger)
            await session.commit()
            return trigger.id
    trigger_id = asyncio.run(seed_trigger())

    chain = _create(factory, "Reuse", [
        {"flow_id": first, "trigger_id": head["trigger"]["id"]},
        {"flow_id": second, "trigger_id": trigger_id},
    ])
    assert chain["steps"][0]["trigger"]["id"] == head["trigger"]["id"]
    assert chain["steps"][1]["trigger"]["id"] == trigger_id
    # the same trigger, not a twin
    triggers = _triggers_of(factory, second)
    assert [trigger["id"] for trigger in triggers] == [trigger_id]


def test_a_step_whose_trigger_starts_another_flow_is_refused(db):
    factory = db
    first, second, third = _flows(["First", "Second", "Third"])

    async def seed_trigger():
        async with factory() as session:
            trigger = Trigger(flow_id=second, kind="flow_run", name="after First",
                              source_flow_id=first, source_outcome="any")
            session.add(trigger)
            await session.commit()
            return trigger.id
    trigger_id = asyncio.run(seed_trigger())

    with pytest.raises(HTTPException) as exc:
        _create(factory, "Wrong", [
            {"flow_id": first},
            {"flow_id": third, "trigger_id": trigger_id},     # starts Second, not Third
        ])
    assert exc.value.status_code == 409
    assert "different flow" in exc.value.detail


def test_a_step_naming_a_missing_trigger_is_a_404(db):
    factory = db
    only, = _flows(["Solo"])
    with pytest.raises(HTTPException) as exc:
        _create(factory, "Ghost", [{"flow_id": only, "trigger_id": "nope"}])
    assert exc.value.status_code == 404


def test_the_arrow_of_a_stored_step_edits_its_trigger(db):
    """The arrow of the canvas *is* the trigger of its step.

    Saying "on a cron" on an arrow that already has a trigger turns that trigger into
    a cron — the Triggers modal of the flow shows the change, and no twin is made.
    """
    factory = db
    first, second = _flows(["First", "Second"])
    chain = _create(factory, "Line", [{"flow_id": first}, {"flow_id": second}])
    head_id = chain["steps"][0]["trigger_id"]
    tail_id = chain["steps"][1]["trigger_id"]
    assert chain["steps"][1]["trigger"]["kind"] == "flow_run"

    cron = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=first, trigger_id=head_id),
        ChainStepIn(flow_id=second, trigger_id=tail_id,
                    kind="cron", schedule="30 2 * * *"),
    ])))
    trigger = cron["steps"][1]["trigger"]
    assert trigger["id"] == tail_id                   # the same trigger, not a twin
    assert trigger["kind"] == "cron"
    assert trigger["schedule"] == "30 2 * * *"
    assert trigger["source_flow_id"] is None          # a cron waits for nothing
    assert trigger["name"] == "Second — cron"         # a name the chain wrote follows it
    assert [row["id"] for row in _triggers_of(factory, second)] == [tail_id]

    # …and back: "after the previous flow" puts the wait on the flow before it again
    back = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=first, trigger_id=head_id),
        ChainStepIn(flow_id=second, trigger_id=tail_id,
                    kind="flow_run", source_outcome="failed"),
    ])))
    trigger = back["steps"][1]["trigger"]
    assert (trigger["kind"], trigger["source_flow_id"], trigger["source_outcome"]) == (
        "flow_run", first, "failed")
    assert trigger["name"] == "after First"


def test_a_rewritten_line_repoints_the_trigger_it_keeps(db):
    """Second is off the line — Third now follows First, and its trigger follows too."""
    factory = db
    first, second, third = _flows(["First", "Second", "Third"])
    chain = _create(factory, "Line", [{"flow_id": first}, {"flow_id": second},
                                      {"flow_id": third}])
    head_id, tail_id = chain["steps"][0]["trigger_id"], chain["steps"][2]["trigger_id"]

    # the way the canvas sends a rewritten line: every arrow says what it is
    rewritten = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=first, trigger_id=head_id),
        ChainStepIn(flow_id=third, trigger_id=tail_id, kind="flow_run",
                    source_outcome="succeeded"),
    ])))
    trigger = rewritten["steps"][1]["trigger"]
    assert trigger["id"] == tail_id
    assert (trigger["source_flow_id"], trigger["source_outcome"]) == (first, "succeeded")
    assert trigger["name"] == "after First"


def test_a_step_that_only_names_its_trigger_leaves_it_alone(db):
    """A plain reference — what a backup, or a step that says nothing, sends."""
    factory = db
    first, second = _flows(["First", "Second"])
    chain = _create(factory, "Line", [{"flow_id": first}, {"flow_id": second}])
    before = _triggers_of(factory, second)[0]

    asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=first, trigger_id=chain["steps"][0]["trigger_id"]),
        ChainStepIn(flow_id=second, trigger_id=chain["steps"][1]["trigger_id"]),
    ])))
    after = _triggers_of(factory, second)[0]
    keys = ("kind", "schedule", "source_flow_id", "source_outcome", "name")
    assert {key: after[key] for key in keys} == {key: before[key] for key in keys}


# --------------------------------------------------------------------------- #
#  What the canvas may not draw
# --------------------------------------------------------------------------- #
def test_the_same_flow_twice_is_refused(db):
    factory = db
    only, _second = _flows(["Solo", "Other"])
    with pytest.raises(HTTPException) as exc:
        _create(factory, "Loop", [{"flow_id": only}, {"flow_id": only}])
    assert exc.value.status_code == 400
    assert "twice" in exc.value.detail


def test_a_step_without_a_flow_is_refused(db):
    factory = db
    _flows(["Solo"])
    with pytest.raises(HTTPException) as exc:
        _create(factory, "Empty", [{"flow_id": "  "}])
    assert exc.value.status_code == 400


def test_a_flow_that_does_not_exist_is_a_404(db):
    factory = db
    _flows(["Solo"])
    with pytest.raises(HTTPException) as exc:
        _create(factory, "Ghost", [{"flow_id": "nope"}])
    assert exc.value.status_code == 404
    assert "does not exist" in exc.value.detail


def test_an_unknown_outcome_is_refused(db):
    factory = db
    first, second = _flows(["First", "Second"])
    with pytest.raises(HTTPException) as exc:
        _create(factory, "Maybe", [{"flow_id": first},
                                   {"flow_id": second, "source_outcome": "sometimes"}])
    assert exc.value.status_code == 400
    assert "outcome" in exc.value.detail


def test_a_bad_cron_is_refused(db):
    factory = db
    only, = _flows(["Nightly"])
    with pytest.raises(HTTPException) as exc:
        _create(factory, "N", [{"flow_id": only, "kind": "cron", "schedule": "every hour"}])
    assert exc.value.status_code == 400
    assert "cron" in exc.value.detail


# --------------------------------------------------------------------------- #
#  Renaming, rewriting, deleting — the drawing, not the schedule
# --------------------------------------------------------------------------- #
def test_a_rename_keeps_the_steps(db):
    factory = db
    first, second = _flows(["First", "Second"])
    chain = _create(factory, "Old name", [{"flow_id": first}, {"flow_id": second}])

    renamed = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(name="New name")))
    assert renamed["name"] == "New name"
    assert [step["flow_id"] for step in renamed["steps"]] == [first, second]


def test_a_rewritten_line_redraws_the_arrows(db):
    factory = db
    first, second, third = _flows(["First", "Second", "Third"])
    chain = _create(factory, "Line", [
        {"flow_id": first},
        {"flow_id": second, "source_outcome": "succeeded"},
        {"flow_id": third, "source_outcome": "failed"},
    ])

    # the middle flow is gone from the line — Third now follows First directly
    rewritten = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=first),
        ChainStepIn(flow_id=third, source_outcome="succeeded"),
    ])))
    assert [step["flow_id"] for step in rewritten["steps"]] == [first, third]
    tail = rewritten["steps"][1]["trigger"]
    assert tail["source_flow_id"] == first
    assert tail["source_outcome"] == "succeeded"


def test_delete_plan_deletes_its_triggers(db):
    factory = db
    first, second = _flows(["First", "Second"])
    chain = _create(factory, "Line", [{"flow_id": first}, {"flow_id": second}])
    triggers = {step["trigger"]["id"] for step in chain["steps"]}

    result = asyncio.run(chains_mod.delete_chain(chain["id"]))
    assert result == {"ok": True, "deleted_triggers": 2}
    assert asyncio.run(chains_mod.list_chains()) == []
    with pytest.raises(HTTPException) as exc:
        _chain(factory, chain["id"])
    assert exc.value.status_code == 404

    assert [t for t in _triggers_of(factory, first) if t["id"] in triggers] == []
    assert [t for t in _triggers_of(factory, second) if t["id"] in triggers] == []


def test_delete_plan_preserves_triggers_shared_with_another_plan(db):
    factory = db
    first, second = _flows(["First", "Second"])
    chain_a = _create(factory, "A", [{"flow_id": first}, {"flow_id": second}])
    shared_id = chain_a["steps"][0]["trigger"]["id"]
    only_a_id = chain_a["steps"][1]["trigger"]["id"]
    _create(factory, "B", [{"flow_id": first, "trigger_id": shared_id}])

    result = asyncio.run(chains_mod.delete_chain(chain_a["id"]))
    assert result == {"ok": True, "deleted_triggers": 1}

    assert [t["id"] for t in _triggers_of(factory, first)] == [shared_id]
    assert [t for t in _triggers_of(factory, second) if t["id"] == only_a_id] == []


def test_update_chain_deletes_orphaned_removed_step_trigger(db):
    factory = db
    first, second, third = _flows(["First", "Second", "Third"])
    chain = _create(factory, "Line", [
        {"flow_id": first},
        {"flow_id": second, "source_outcome": "succeeded"},
        {"flow_id": third, "source_outcome": "failed"},
    ])
    head_id = chain["steps"][0]["trigger_id"]
    middle_id = chain["steps"][1]["trigger_id"]
    tail_id = chain["steps"][2]["trigger_id"]

    rewritten = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=first, trigger_id=head_id),
        ChainStepIn(flow_id=third, trigger_id=tail_id, kind="flow_run",
                    source_outcome="succeeded"),
    ])))
    assert [step["trigger_id"] for step in rewritten["steps"]] == [head_id, tail_id]
    assert [t for t in _triggers_of(factory, second) if t["id"] == middle_id] == []


def test_reorder_chain_steps_without_cycle_error(db):
    factory = db
    first, second = _flows(["First", "Second"])
    chain = _create(factory, "Line", [
        {"flow_id": first},
        {"flow_id": second, "source_outcome": "succeeded"},
    ])
    t_first = chain["steps"][0]["trigger_id"]
    t_second = chain["steps"][1]["trigger_id"]

    swapped = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=second, trigger_id=t_second, kind="flow_run",
                    source_outcome="any"),
        ChainStepIn(flow_id=first, trigger_id=t_first, kind="flow_run",
                    source_outcome="failed"),
    ])))
    assert [step["flow_id"] for step in swapped["steps"]] == [second, first]
    assert [step["trigger_id"] for step in swapped["steps"]] == [t_second, t_first]
    assert swapped["steps"][0]["trigger"]["source_flow_id"] is None
    assert swapped["steps"][1]["trigger"]["source_flow_id"] == second
    assert swapped["steps"][1]["trigger"]["source_outcome"] == "failed"


def test_delete_trigger_clears_reference_on_plan(db):
    factory = db
    first, second = _flows(["First", "Second"])
    chain = _create(factory, "Line", [
        {"flow_id": first},
        {"flow_id": second, "source_outcome": "succeeded"},
    ])
    tail_id = chain["steps"][1]["trigger_id"]

    result = asyncio.run(triggers_mod.delete_trigger(tail_id))
    assert result == {"ok": True}
    assert _triggers_of(factory, second) == []

    # The plan remains intact with trigger_id cleared, and re-saving recreates a trigger cleanly.
    reloaded = _chain(factory, chain["id"])
    assert reloaded["steps"][1]["trigger_id"] is None
    assert reloaded["steps"][1]["trigger"] is None

    resaved = asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=first, trigger_id=reloaded["steps"][0]["trigger_id"]),
        ChainStepIn(flow_id=second, trigger_id=None, kind="flow_run",
                    source_outcome="succeeded"),
    ])))
    assert resaved["steps"][1]["trigger_id"] is not None
    assert resaved["steps"][1]["trigger"]["source_flow_id"] == first

    with pytest.raises(HTTPException) as exc:
        asyncio.run(triggers_mod.delete_trigger(tail_id))
    assert exc.value.status_code == 404


def test_plan_description_create_update_and_planned_payload(db):
    factory = db
    first, second = _flows(["First", "Second"])
    chain = asyncio.run(chains_mod.create_chain(FlowChainIn(
        name="Release",
        description="Nightly build and deploy",
        steps=[ChainStepIn(flow_id=first), ChainStepIn(flow_id=second)],
    )))
    assert chain["description"] == "Nightly build and deploy"
    assert _chain(factory, chain["id"])["description"] == "Nightly build and deploy"
    assert _planned_of(factory)["chains"][0]["description"] == "Nightly build and deploy"

    # A rename without description leaves it intact.
    renamed = asyncio.run(chains_mod.update_chain(
        chain["id"], FlowChainPatchIn(name="Release v2")))
    assert renamed["description"] == "Nightly build and deploy"

    # Updating (and clearing) description persists.
    updated = asyncio.run(chains_mod.update_chain(
        chain["id"], FlowChainPatchIn(description="Updated note")))
    assert updated["description"] == "Updated note"
    cleared = asyncio.run(chains_mod.update_chain(
        chain["id"], FlowChainPatchIn(description="")))
    assert cleared["description"] == ""


# --------------------------------------------------------------------------- #
#  The graph the Planned view draws
# --------------------------------------------------------------------------- #
def test_the_planned_view_draws_the_chains(db):
    factory = db
    plan, code, _ship = _flows(["Plan", "Code", "Ship"])
    chain = _create(factory, "Release", [
        {"flow_id": plan, "kind": "cron", "schedule": "0 3 * * *"},
        {"flow_id": code, "source_outcome": "succeeded"},
    ])

    data = _planned_of(factory)

    assert [row["id"] for row in data["chains"]] == [chain["id"]]
    assert data["chains"][0]["name"] == "Release"
    assert [step["flow_id"] for step in data["chains"][0]["steps"]] == [plan, code]

    edges = {(edge["from"], edge["to"]): edge for edge in data["graph"]["edges"]}
    assert set(edges) == {(plan, code)}
    assert edges[(plan, code)]["condition"] == "succeeded"
    assert edges[(plan, code)]["chain"] == chain["id"]
    assert edges[(plan, code)]["kind"] == "flow_run"
    assert edges[(plan, code)]["trigger_id"] == data["chains"][0]["steps"][1]["trigger"]["id"]

    assert {node["key"] for node in data["graph"]["nodes"]} == {plan, code}
    labels = {node["key"]: node["label"] for node in data["graph"]["nodes"]}
    assert labels == {plan: "Plan", code: "Code"}
    # the diagram frames the line — it reads its frames from the graph it is handed
    assert data["graph"]["chains"] == data["chains"]


def test_a_disabled_chain_stays_out_of_the_graph(db):
    factory = db
    first, second = _flows(["First", "Second"])
    chain = _create(factory, "Line", [{"flow_id": first}, {"flow_id": second}])

    asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(enabled=False)))
    data = _planned_of(factory)
    # the chain still reads back (it is listed), only its drawn arrows leave the graph
    assert data["chains"][0]["enabled"] is False
    assert not [edge for edge in data["graph"]["edges"] if edge["chain"]]
    assert {node["key"] for node in data["graph"]["nodes"]} == {first, second}


def test_a_trigger_no_chain_names_still_draws_its_arrow(db):
    factory = db
    first, second = _flows(["First", "Second"])

    async def seed():
        async with factory() as session:
            trigger = Trigger(flow_id=second, kind="flow_run", name="after First",
                              source_flow_id=first, source_outcome="failed")
            session.add(trigger)
            await session.commit()
            return trigger.id
    trigger_id = asyncio.run(seed())

    data = _planned_of(factory)

    assert data["chains"] == []
    edges = data["graph"]["edges"]
    assert len(edges) == 1
    assert (edges[0]["from"], edges[0]["to"]) == (first, second)
    assert edges[0]["trigger_id"] == trigger_id
    assert edges[0]["chain"] is None


# --------------------------------------------------------------------------- #
#  Laying out the same line again must not double its triggers
# --------------------------------------------------------------------------- #
def test_redrawing_the_same_line_reuses_its_triggers(db, monkeypatch):
    """flow1 -> flow2 -> flow3, drawn twice, is one line of three triggers — not two.

    Every arrow of a drawn line ends in a trigger. When the line was laid out again
    from scratch (a fresh editor session, the same three flows, the same arrows),
    the save used to make three brand-new triggers — and a finished run of flow1
    then started two runs of flow2, one per trigger, the cron head fired twice,
    and the whole schedule ran doubly. The same arrow is the same trigger,
    whatever chain names it.
    """
    factory = db
    first, second, third = _flows(["First", "Second", "Third"])
    steps = [
        {"flow_id": first, "kind": "cron", "schedule": "0 3 * * *"},
        {"flow_id": second, "source_outcome": "succeeded"},
        {"flow_id": third, "source_outcome": "succeeded"},
    ]

    drawn = _create(factory, "Nightly", steps)
    redrawn = _create(factory, "Nightly", steps)      # the same line, laid out again

    assert [step["trigger_id"] for step in redrawn["steps"]] == \
        [step["trigger_id"] for step in drawn["steps"]]
    assert len(_triggers_of(factory, first)) == 1
    assert len(_triggers_of(factory, second)) == 1
    assert len(_triggers_of(factory, third)) == 1

    # …and the schedule still starts exactly one run of each flow: the cron head
    # fires once, and a finished run of flow1 starts flow2 exactly once.
    launched: list[str] = []
    monkeypatch.setattr(triggers_svc, "session_scope", chains_mod.session_scope)
    monkeypatch.setattr(engine_mod.supervisor, "launch", lambda run_id: launched.append(run_id))

    from datetime import datetime, timezone
    fired = asyncio.run(triggers_svc.cron_tick(datetime(2026, 12, 25, 3, 0,
                                                        tzinfo=timezone.utc)))
    assert len(fired) == 1, "the cron head must fire once, not once per drawing"

    fired = asyncio.run(triggers_svc.fire_flow_run_triggers(first, "succeeded",
                                                            "run-of-first"))
    assert len(fired) == 1, "flow2 must start once, not once per trigger"

    async def runs_of(flow_id: str) -> list[FlowRun]:
        async with factory() as session:
            return list((await session.execute(sa.select(FlowRun).where(
                FlowRun.flow_id == flow_id))).scalars().all())
    assert len(asyncio.run(runs_of(first))) == 1
    assert len(asyncio.run(runs_of(second))) == 1
    assert len(asyncio.run(runs_of(third))) == 0
    assert len(launched) == 2


def test_a_different_arrow_is_a_different_trigger(db):
    """Reusing is by what makes a trigger fire — a different outcome or a different
    schedule is a different arrow, and gets its own trigger."""
    factory = db
    first, second = _flows(["First", "Second"])

    on_success = _create(factory, "On success", [
        {"flow_id": first, "kind": "cron", "schedule": "0 3 * * *"},
        {"flow_id": second, "source_outcome": "succeeded"},
    ])
    on_any = _create(factory, "On any", [
        {"flow_id": first, "kind": "cron", "schedule": "0 3 * * *"},
        {"flow_id": second, "source_outcome": "any"},
    ])
    # the cron head is the same arrow — reused; the tail waits for something else
    assert on_any["steps"][0]["trigger_id"] == on_success["steps"][0]["trigger_id"]
    assert on_any["steps"][1]["trigger_id"] != on_success["steps"][1]["trigger_id"]
    assert len(_triggers_of(factory, first)) == 1
    assert len(_triggers_of(factory, second)) == 2

    # …and a different schedule is a different cron, too
    other_hour = _create(factory, "Other hour", [
        {"flow_id": first, "kind": "cron", "schedule": "0 4 * * *"},
        {"flow_id": second, "source_outcome": "succeeded"},
    ])
    assert other_hour["steps"][0]["trigger_id"] != on_success["steps"][0]["trigger_id"]
    assert len(_triggers_of(factory, first)) == 2


def test_redrawing_a_webhook_line_keeps_its_secret(db):
    """A webhook arrow laid out again is the same hook: no new secret, the old one
    still opens it — a second secret would silently kill the first URL."""
    factory = db
    first, second = _flows(["First", "Second"])
    steps = [
        {"flow_id": first, "kind": "webhook"},
        {"flow_id": second, "source_outcome": "succeeded"},
    ]

    drawn = _create(factory, "Hooked", steps)
    head = drawn["steps"][0]["trigger_id"]
    secret = drawn["webhook_secrets"][head]
    stored_before = _triggers_of(factory, first)[0]["secret_hash"]

    redrawn = _create(factory, "Hooked", steps)

    assert redrawn["steps"][0]["trigger_id"] == head
    assert "webhook_secrets" not in redrawn          # nothing new was generated
    row = _triggers_of(factory, first)[0]
    assert row["secret_hash"] == stored_before
    assert verify_secret(secret, row["secret_hash"])