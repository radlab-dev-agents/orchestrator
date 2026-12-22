"""A webhook answers only while it is one, and its secret can be replaced."""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import chains as chains_mod
from app.api.routes import triggers as triggers_mod
from app.api.routes.schemas import ChainStepIn, FlowChainIn, FlowChainPatchIn, TriggerIn
from app.db import Base
from app.flows import engine as engine_mod
from app.models import Flow, Project, Trigger
from app.services import triggers as svc


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'hooks.db'}")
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
    for module in (svc, engine_mod, triggers_mod, chains_mod):
        monkeypatch.setattr(module, "session_scope", scope)
    monkeypatch.setattr(engine_mod.supervisor, "launch", lambda run_id: None)
    yield factory
    asyncio.run(engine.dispose())


def _flow(factory, name: str = "Hooked") -> str:
    async def scenario():
        async with factory() as session:
            project = Project(name=f"Repo {name}", root_path="/tmp/orchestrator-test")
            session.add(project)
            await session.flush()
            flow = Flow(name=name, project_id=project.id, graph={"nodes": [], "edges": []})
            session.add(flow)
            await session.commit()
            return flow.id
    return asyncio.run(scenario())


def _row(factory, trigger_id: str) -> Trigger:
    async def read():
        async with factory() as session:
            return (await session.execute(
                sa.select(Trigger).where(Trigger.id == trigger_id))).scalar_one()
    return asyncio.run(read())


def _call(trigger_id: str, secret: str) -> int:
    """The HTTP status of `POST /hooks/{id}` with this secret."""
    async def body():
        return b""
    request = SimpleNamespace(headers={"x-trigger-secret": secret}, query_params={}, body=body)
    try:
        asyncio.run(triggers_mod.hook(trigger_id, request))
    except HTTPException as exc:
        return exc.status_code
    return 200


def _plan(flow_id: str, **step) -> dict:
    return asyncio.run(chains_mod.create_chain(FlowChainIn(
        name="Line", steps=[ChainStepIn(flow_id=flow_id, **step)])))


def _rewrite(chain: dict, flow_id: str, **step) -> dict:
    return asyncio.run(chains_mod.update_chain(chain["id"], FlowChainPatchIn(steps=[
        ChainStepIn(flow_id=flow_id, trigger_id=chain["steps"][0]["trigger_id"], **step)])))


@pytest.mark.parametrize("becomes", [{"kind": "flow_run"},
                                     {"kind": "cron", "schedule": "0 3 * * *"}])
def test_a_trigger_that_stops_being_a_webhook_stops_answering(db, becomes):
    flow = _flow(db)
    chain = _plan(flow, kind="webhook")
    trigger_id = chain["steps"][0]["trigger_id"]
    secret = chain["webhook_secrets"][trigger_id]
    assert _call(trigger_id, secret) == 200

    _rewrite(chain, flow, **becomes)

    assert _call(trigger_id, secret) == 404
    assert (_row(db, trigger_id).secret_hash, _row(db, trigger_id).secret_hint) == ("", "")


def test_a_webhook_made_again_gets_a_new_secret(db):
    flow = _flow(db)
    chain = _plan(flow, kind="webhook")
    trigger_id = chain["steps"][0]["trigger_id"]
    first = chain["webhook_secrets"][trigger_id]

    _rewrite(chain, flow, kind="flow_run")
    again = _rewrite(chain, flow, kind="webhook")

    second = again["webhook_secrets"][trigger_id]
    assert second != first
    assert _call(trigger_id, first) == 401
    assert _call(trigger_id, second) == 200


def test_saving_a_webhook_plan_again_keeps_its_secret(db):
    flow = _flow(db)
    chain = _plan(flow, kind="webhook")
    trigger_id = chain["steps"][0]["trigger_id"]

    saved = _rewrite(chain, flow, kind="webhook")

    assert "webhook_secrets" not in saved
    assert _call(trigger_id, chain["webhook_secrets"][trigger_id]) == 200


def test_a_secret_left_on_another_kind_does_not_open_the_hook(db):
    """Rows written before the fix (or imported) may still carry a hash."""
    flow = _flow(db)
    secret, secret_hash, hint = svc.new_secret()

    async def seed():
        async with db() as session:
            row = Trigger(flow_id=flow, kind="cron", schedule="0 3 * * *", name="old hook",
                          secret_hash=secret_hash, secret_hint=hint)
            session.add(row)
            await session.commit()
            return row.id
    trigger_id = asyncio.run(seed())

    assert _call(trigger_id, secret) == 404


def test_a_new_secret_replaces_the_old_one(db):
    flow = _flow(db)
    created = asyncio.run(triggers_mod.create_trigger(flow, TriggerIn(kind="webhook")))

    rotated = asyncio.run(triggers_mod.rotate_secret(created["id"]))

    assert rotated["secret"] != created["secret"]
    assert rotated["hook_path"] == created["hook_path"]
    assert "secret_hash" not in rotated
    assert _row(db, created["id"]).secret_hint == rotated["secret"][:13]
    assert _call(created["id"], created["secret"]) == 401
    assert _call(created["id"], rotated["secret"]) == 200


def test_only_a_webhook_has_a_secret_to_replace(db):
    flow = _flow(db)
    cron = asyncio.run(triggers_mod.create_trigger(
        flow, TriggerIn(kind="cron", schedule="0 3 * * *")))

    with pytest.raises(HTTPException) as refused:
        asyncio.run(triggers_mod.rotate_secret(cron["id"]))
    assert refused.value.status_code == 400
    with pytest.raises(HTTPException) as missing:
        asyncio.run(triggers_mod.rotate_secret("nope"))
    assert missing.value.status_code == 404
