"""A switched-off plan starts nothing by itself: no cron, no webhook, no follow-up.

The trigger stays as it is (its own switch included), so switching the plan back on is
all it takes. What you start by hand — the plan's Run, a trigger's Fire — still starts.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import chains as chains_mod
from app.api.routes import triggers as triggers_mod
from app.api.routes.planned import _planned_payload
from app.api.routes.schemas import ChainStepIn, FlowChainIn, FlowChainPatchIn, TriggerIn
from app.db import Base
from app.flows import engine as engine_mod
from app.flows import plans as plans_mod
from app.models import Flow, FlowChain, FlowRun, Project, Trigger
from app.services import triggers as svc

NIGHT = datetime(2026, 12, 22, 3, 0).astimezone()      # what "0 3 * * *" waits for


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'switch.db'}")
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
    for module in (svc, engine_mod, plans_mod, triggers_mod, chains_mod):
        monkeypatch.setattr(module, "session_scope", scope)
    monkeypatch.setattr(engine_mod.supervisor, "launch", lambda run_id: None)
    monkeypatch.setattr(plans_mod.supervisor, "launch", lambda plan_run_id: None)
    yield factory
    asyncio.run(engine.dispose())


def _flows(factory, *names: str) -> list[str]:
    async def scenario():
        async with factory() as session:
            project = Project(name="Repo", root_path="/tmp/orchestrator-test")
            session.add(project)
            await session.flush()
            flows = [Flow(name=name, project_id=project.id, graph={"nodes": [], "edges": []})
                     for name in names]
            session.add_all(flows)
            await session.commit()
            return [flow.id for flow in flows]
    return asyncio.run(scenario())


def _plan(name: str, *steps: dict) -> dict:
    return asyncio.run(chains_mod.create_chain(FlowChainIn(
        name=name, steps=[ChainStepIn(**step) for step in steps])))


def _switch(chain: dict, on: bool) -> None:
    asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(enabled=on)))


def _finished(flow: str) -> list[str]:
    """What a finished, successful run of `flow` starts."""
    return asyncio.run(svc.fire_flow_run_triggers(flow, "succeeded"))


def _held(factory) -> dict[str, list[str]]:
    async def read():
        async with factory() as session:
            return await svc.held_triggers(session)
    return asyncio.run(read())


def _tick() -> list[str]:
    return asyncio.run(svc.cron_tick(NIGHT))


def _hook(trigger_id: str, secret: str) -> tuple[int, str]:
    """`POST /hooks/{id}`: the HTTP status and, for a refusal, what it says."""
    async def body():
        return b""
    request = SimpleNamespace(headers={"x-trigger-secret": secret}, query_params={}, body=body)
    try:
        asyncio.run(triggers_mod.hook(trigger_id, request))
    except HTTPException as exc:
        return exc.status_code, exc.detail
    return 200, ""


def _runs(factory) -> int:
    async def read():
        async with factory() as session:
            return (await session.execute(
                sa.select(sa.func.count()).select_from(FlowRun))).scalar_one()
    return asyncio.run(read())


def _planned(factory) -> dict:
    async def read():
        async with factory() as session:
            flows = {f.id: f for f in (await session.execute(sa.select(Flow))).scalars().all()}
            triggers = list((await session.execute(sa.select(Trigger))).scalars().all())
            chains = list((await session.execute(sa.select(FlowChain))).scalars().all())
            return await _planned_payload(session, flows, triggers, [], chains)
    return asyncio.run(read())


def test_a_switched_off_plan_does_not_fire_on_its_schedule(db):
    (build,) = _flows(db, "Build")
    chain = _plan("Nightly", {"flow_id": build, "kind": "cron", "schedule": "0 3 * * *"})
    trigger = chain["steps"][0]["trigger_id"]

    _switch(chain, False)
    assert _tick() == [] and _runs(db) == 0

    _switch(chain, True)
    assert _tick() == [trigger] and _runs(db) == 1


def test_a_switched_off_plan_does_not_follow_the_flow_before(db):
    build, ship = _flows(db, "Build", "Ship")
    chain = _plan("Release", {"flow_id": build},
                  {"flow_id": ship, "kind": "flow_run", "source_outcome": "succeeded"})
    follow = chain["steps"][1]["trigger_id"]

    _switch(chain, False)
    assert _finished(build) == [] and _runs(db) == 0

    _switch(chain, True)
    assert _finished(build) == [follow] and _runs(db) == 1


def test_a_switched_off_webhook_plan_refuses_the_call_and_says_why(db):
    (build,) = _flows(db, "Build")
    chain = _plan("Deploy", {"flow_id": build, "kind": "webhook"})
    trigger = chain["steps"][0]["trigger_id"]
    secret = chain["webhook_secrets"][trigger]

    _switch(chain, False)
    status, said = _hook(trigger, secret)
    assert status == 409 and "Deploy" in said and _runs(db) == 0
    # without the secret a caller learns nothing about the plan
    assert _hook(trigger, "orchwh_wrong") == (401, "bad trigger secret")

    _switch(chain, True)
    assert _hook(trigger, secret) == (200, "") and _runs(db) == 1


def test_by_hand_a_switched_off_plan_still_starts(db):
    (build,) = _flows(db, "Build")
    chain = _plan("Nightly", {"flow_id": build, "kind": "cron", "schedule": "0 3 * * *"})
    _switch(chain, False)

    assert asyncio.run(triggers_mod.fire_now(chain["steps"][0]["trigger_id"]))["ok"]
    assert asyncio.run(chains_mod.run_chain(chain["id"]))["ok"]


def test_a_trigger_waits_only_when_every_plan_that_uses_it_is_off(db):
    (build,) = _flows(db, "Build")
    one = _plan("One", {"flow_id": build, "kind": "cron", "schedule": "0 3 * * *"})
    shared = one["steps"][0]["trigger_id"]
    two = _plan("Two", {"flow_id": build, "trigger_id": shared})
    own = asyncio.run(triggers_mod.create_trigger(
        build, TriggerIn(kind="cron", schedule="0 3 * * *")))["id"]

    _switch(one, False)
    assert sorted(_tick()) == sorted([shared, own])

    _switch(two, False)
    assert _held(db) == {shared: ["One", "Two"]}


def test_the_views_show_that_a_trigger_waits_for_its_plan(db):
    build, ship = _flows(db, "Build", "Ship")
    chain = _plan("Release", {"flow_id": build, "kind": "cron", "schedule": "0 3 * * *"},
                  {"flow_id": ship, "kind": "flow_run", "source_outcome": "succeeded"})
    _switch(chain, False)

    listed = asyncio.run(triggers_mod.list_triggers(build))
    assert [(t["enabled"], t["plan_off"]) for t in listed] == [(True, ["Release"])]
    payload = _planned(db)
    assert {i["flow_name"]: (i["plan_off"], i["next_times"]) for i in payload["items"]} == {
        "Build": (["Release"], []), "Ship": (["Release"], [])}
    # its flows stay on the diagram, but no arrow is left behind as a loose one
    assert payload["graph"]["edges"] == []
    assert {n["key"]: n["summary"] for n in payload["graph"]["nodes"]} == {
        build: "on demand", ship: "on demand"}

    _switch(chain, True)
    payload = _planned(db)
    assert all(i["plan_off"] == [] for i in payload["items"]) and payload["items"][0]["next_times"]
    assert len(payload["graph"]["edges"]) == 1
