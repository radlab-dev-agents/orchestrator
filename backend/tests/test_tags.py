"""Tags persistence + service: models, palette, color rules, atomic sets."""
from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import Base
from app.models import (
    TAG_COLOR_PALETTE,
    Agent,
    EntityTag,
    Flow,
    FlowChain,
    ProviderChat,
    Tag,
)
from app.services import tags as tag_service
from app.services.tags import TAG_COLOR_PALETTE as SERVICE_PALETTE
from app.services.tags import (
    DuplicateTagError,
    EntityNotFoundError,
    InvalidColorError,
    UnknownTagError,
    create_tag,
    get_or_create_tag,
    get_tag_by_name,
    is_valid_color,
    list_tags,
    random_color,
    serialize_tag,
    set_entity_tags,
    update_tag,
    usage_by_type,
)


def _factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tags.db'}")
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def test_models_import_and_create_all(tmp_path):
    async def scenario():
        engine, _factory_maker = _factory(tmp_path)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            tables = set(await conn.run_sync(
                lambda sc: sa.inspect(sc).get_table_names()))
        await engine.dispose()
        return tables

    tables = asyncio.run(scenario())
    assert {"tags", "entity_tags"} <= tables
    assert Tag.__tablename__ == "tags"
    assert EntityTag.__tablename__ == "entity_tags"
    pk = [c.name for c in EntityTag.__table__.primary_key.columns]
    assert pk == ["entity_type", "entity_id", "tag_id"]
    fk = EntityTag.__table__.c.tag_id.foreign_keys
    assert {(f.column.table.name, f.column.name, f.ondelete) for f in fk} == {
        ("tags", "id", "CASCADE")}


def test_palette_is_frozen_and_valid():
    assert SERVICE_PALETTE == TAG_COLOR_PALETTE == tag_service.TAG_COLOR_PALETTE
    assert len(set(TAG_COLOR_PALETTE)) >= 8
    assert all(is_valid_color(color) for color in TAG_COLOR_PALETTE)
    for _ in range(20):
        assert random_color() in TAG_COLOR_PALETTE


@pytest.mark.parametrize("bad", ["#fff", "#12345", "#1234567", "#GGGGGG", "red",
                                 "123456", "", None, 123])
def test_invalid_colors_rejected(bad):
    assert not is_valid_color(bad)
    with pytest.raises(InvalidColorError):
        tag_service.validate_color(bad)


def test_create_get_or_create_and_case_insensitive_uniqueness(tmp_path):
    async def scenario():
        engine, factory = _factory(tmp_path)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as db:
            tag = await create_tag(db, "  Urgent ", color="#FF0000")
            assert tag.name == "Urgent" and tag.color == "#FF0000"
            with pytest.raises(DuplicateTagError):
                await create_tag(db, "urgent")
            again = await get_or_create_tag(db, "URGENT", color="#00FF00")
            assert again.id == tag.id and again.color == "#FF0000"
            auto = await get_or_create_tag(db, "Later")
            assert auto.color in TAG_COLOR_PALETTE
            assert (await get_tag_by_name(db, " later ")).id == auto.id
            assert [t.name for t in await list_tags(db)] == ["Later", "Urgent"]
            # Renaming to own name in another casing works; to another tag's fails.
            renamed = await update_tag(db, tag.id, name="URGENT")
            assert renamed.name == "URGENT"
            with pytest.raises(DuplicateTagError):
                await update_tag(db, auto.id, name="urgent")
            with pytest.raises(InvalidColorError):
                await update_tag(db, auto.id, color="#fff")
            assert (await serialize_tag(db, tag))["usage_by_type"] == dict.fromkeys(tag_service.ENTITY_TYPES, 0)
        await engine.dispose()

    asyncio.run(scenario())


def test_set_entity_tags_is_atomic_and_counts_usage(tmp_path):
    async def scenario():
        engine, factory = _factory(tmp_path)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as db:
            agent = Agent(name="A", slug="a", engine="demo")
            flow = Flow(name="F")
            chain = FlowChain(name="P")
            db.add_all([agent, flow, chain])
            await db.flush()
            red = await get_or_create_tag(db, "Red", color="#FF0000")
            blue = await get_or_create_tag(db, "Blue", color="#0000FF")
            await set_entity_tags(db, "agent", agent.id, [red.id, red.id, blue.id])
            assert [t.name for t in await tag_service.get_entity_tags(
                db, "agent", agent.id)] == ["Blue", "Red"]
            # Unknown tag: nothing changes.
            with pytest.raises(UnknownTagError):
                await set_entity_tags(db, "agent", agent.id, [red.id, "nope"])
            assert [t.id for t in await tag_service.get_entity_tags(
                db, "agent", agent.id)] == [blue.id, red.id]
            # Unknown entity / type: nothing changes.
            with pytest.raises(EntityNotFoundError):
                await set_entity_tags(db, "agent", "missing", [red.id])
            with pytest.raises(ValueError):
                await set_entity_tags(db, "widget", agent.id, [red.id])
            await set_entity_tags(db, "flow", flow.id, [red.id])
            await set_entity_tags(db, "plan", chain.id, [red.id])
            await set_entity_tags(db, "agent", agent.id, [])  # clear
            expected = dict.fromkeys(tag_service.ENTITY_TYPES, 0)
            expected.update({"flow": 1, "plan": 1})
            assert await usage_by_type(db, red.id) == expected
            assert await tag_service.entity_ids_for_tags(
                db, "flow", [red.id]) == [flow.id]
        await engine.dispose()

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
#  HTTP layer: the endpoints of docs/tags-api-spec.md over a throwaway DB.
#  Each scenario runs the real FastAPI app through httpx's ASGI transport,
#  with the app_env fixture's patched engine and a fresh init_db().
# --------------------------------------------------------------------------- #
import httpx
from app import db as db_mod
from app.main import app
from app_harness import app_env_fixture  # noqa: F401

_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_ALL_KEYS = ["agent", "flow", "plan", "session", "chat",
             "project", "prompt", "machine", "provider", "command", "group", "run"]


def http_run(scenario):
    """Run `scenario(client)` against the app on a fresh database."""

    async def main():
        await db_mod.init_db()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://test") as client:
            return await scenario(client)

    return asyncio.run(main())


async def _make_tag(client, name, color=None):
    body = {"name": name}
    if color is not None:
        body["color"] = color
    resp = await client.post("/api/tags", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _make_agent(client, name="Agent", **extra):
    body = {"name": name, "engine": "demo"}
    body.update(extra)
    resp = await client.post("/api/agents", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _make_flow(client, name="Flow", **extra):
    resp = await client.post("/api/flows", json={"name": name, **extra})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _make_project(client, name="P"):
    resp = await client.post("/api/projects", json={"name": name, "root_path": "/tmp"})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _make_chain(client, flow_id, name="Plan"):
    resp = await client.post("/api/flow-chains",
                             json={"name": name, "steps": [{"flow_id": flow_id}]})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _make_session(client, agent_id, **extra):
    resp = await client.post("/api/sessions", json={"agent_id": agent_id, **extra})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _make_chat(client, **extra):
    resp = await client.post("/api/model-providers",
                             json={"name": "P", "kind": "ollama",
                                   "base_url": "http://h:11434"})
    assert resp.status_code == 200, resp.text
    body = {"provider_id": resp.json()["id"], "model": "m1"}
    body.update(extra)
    resp = await client.post("/api/provider-chats", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _names(row):
    return [tag["name"] for tag in row["tags"]]


def test_chat_entity_type_maps_to_provider_chat(tmp_path):
    async def scenario():
        engine, factory = _factory(tmp_path)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as db:
            from app.models import ModelProvider
            provider = ModelProvider(name="p")
            db.add(provider)
            await db.flush()
            chat = ProviderChat(title="c", provider_id=provider.id)
            db.add(chat)
            await db.flush()
            tag = await get_or_create_tag(db, "Chatty")
            await set_entity_tags(db, "chat", chat.id, [tag.id])
            assert (await usage_by_type(db, tag.id))["chat"] == 1
        await engine.dispose()

    asyncio.run(scenario())


# --- tag CRUD over HTTP ------------------------------------------------------- #
def test_http_create_explicit_and_random_color(app_env):
    async def scenario(client):
        explicit = await _make_tag(client, "Urgent", color="#FF8800")
        assert explicit["name"] == "Urgent" and explicit["color"] == "#FF8800"
        assert set(explicit) == {"id", "name", "color", "created_at", "updated_at",
                                 "usage_by_type"}
        assert explicit["id"] and explicit["usage_by_type"] == dict.fromkeys(_ALL_KEYS, 0)
        assert list(explicit["usage_by_type"]) == _ALL_KEYS

        for body in ({"name": "Auto"}, {"name": "NullColor", "color": None}):
            resp = await client.post("/api/tags", json=body)
            assert resp.status_code == 200, resp.text
            assert resp.json()["color"] in TAG_COLOR_PALETTE
            assert _HEX_RE.match(resp.json()["color"])

        # Trimmed before storage.
        trimmed = await _make_tag(client, "  Spaced  ", color="#00ff00")
        assert trimmed["name"] == "Spaced" and trimmed["color"] == "#00ff00"

        fetched = await client.get(f"/api/tags/{explicit['id']}")
        assert fetched.status_code == 200
        # Timestamps re-read from SQLite come back naive; every other field is identical.
        strip = lambda d: {k: v for k, v in d.items() if k not in ("created_at", "updated_at")}  # noqa: E731
        assert strip(fetched.json()) == strip(explicit)

        listing = await client.get("/api/tags")
        assert listing.status_code == 200
        assert [t["name"] for t in listing.json()] == ["Auto", "NullColor", "Spaced", "Urgent"]
        return explicit["id"]

    http_run(scenario)


def test_http_duplicate_name_case_insensitive_409(app_env):
    async def scenario(client):
        await _make_tag(client, "Urgent")
        for name in ("urgent", " URGENT ", "UrGeNt"):
            resp = await client.post("/api/tags", json={"name": name})
            assert resp.status_code == 409, (name, resp.text)
        assert len((await client.get("/api/tags")).json()) == 1
        assert (await client.get("/api/tags/nope")).status_code == 404

    http_run(scenario)


@pytest.mark.parametrize("bad", ["#fff", "#12345", "#1234567", "#GGGGGG", "red",
                                 "123456", "", " #FF0000"])
def test_http_invalid_color_rejected(app_env, bad):
    async def scenario(client):
        resp = await client.post("/api/tags", json={"name": "Bad", "color": bad})
        assert resp.status_code == 422, resp.text
        assert (await client.get("/api/tags")).json() == []
        tag = await _make_tag(client, "Good", color="#112233")
        resp = await client.patch(f"/api/tags/{tag['id']}", json={"color": bad})
        assert resp.status_code == 422, resp.text
        assert (await client.get(f"/api/tags/{tag['id']}")).json()["color"] == "#112233"

    http_run(scenario)


@pytest.mark.parametrize("body", [{}, {"name": ""}, {"name": "   "}, {"color": "#112233"}])
def test_http_blank_name_rejected(app_env, body):
    async def scenario(client):
        resp = await client.post("/api/tags", json=body)
        assert resp.status_code == 422, resp.text
        assert (await client.get("/api/tags")).json() == []

    http_run(scenario)


def test_http_patch_rename_and_recolor(app_env):
    async def scenario(client):
        tag = await _make_tag(client, "Old", color="#111111")
        other = await _make_tag(client, "Taken", color="#222222")

        renamed = await client.patch(f"/api/tags/{tag['id']}", json={"name": "New"})
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "New" and renamed.json()["color"] == "#111111"

        recolored = await client.patch(f"/api/tags/{tag['id']}", json={"color": "#AABBCC"})
        assert recolored.json()["color"] == "#AABBCC" and recolored.json()["name"] == "New"

        # null / omitted fields stay unchanged; color is never re-randomized.
        kept = await client.patch(f"/api/tags/{tag['id']}", json={"name": None, "color": None})
        assert kept.json()["name"] == "New" and kept.json()["color"] == "#AABBCC"
        noop = await client.patch(f"/api/tags/{tag['id']}", json={})
        assert noop.status_code == 200 and noop.json()["name"] == "New"

        # Own name in another casing is fine; another tag's name is not.
        assert (await client.patch(f"/api/tags/{tag['id']}", json={"name": "NEW"})).status_code == 200
        clash = await client.patch(f"/api/tags/{tag['id']}", json={"name": " taken "})
        assert clash.status_code == 409, clash.text
        assert (await client.get(f"/api/tags/{tag['id']}")).json()["name"] == "NEW"
        assert (await client.get(f"/api/tags/{other['id']}")).json()["name"] == "Taken"

        assert (await client.patch("/api/tags/nope", json={"name": "X"})).status_code == 404
        bad = await client.patch(f"/api/tags/{tag['id']}", json={"name": "  "})
        assert bad.status_code == 422, bad.text

    http_run(scenario)


def test_http_delete_cascades_assignments_only(app_env):
    async def scenario(client):
        doomed = await _make_tag(client, "Doomed", color="#FF0000")
        kept = await _make_tag(client, "Kept", color="#00FF00")
        agent = await _make_agent(client, "A", tag_ids=[doomed["id"], kept["id"]])
        flow = await _make_flow(client, "F", tag_ids=[doomed["id"]])
        assert _names(agent) == ["Doomed", "Kept"]

        resp = await client.delete(f"/api/tags/{doomed['id']}")
        assert resp.status_code == 200 and resp.json() == {"ok": True}
        assert (await client.get(f"/api/tags/{doomed['id']}")).status_code == 404
        assert (await client.delete(f"/api/tags/{doomed['id']}")).status_code == 404

        agent_now = (await client.get(f"/api/agents/{agent['id']}")).json()
        assert _names(agent_now) == ["Kept"]
        flow_now = (await client.get(f"/api/flows/{flow['id']}")).json()
        assert flow_now["tags"] == []
        kept_now = (await client.get(f"/api/tags/{kept['id']}")).json()
        assert kept_now["usage_by_type"]["agent"] == 1
        assert kept_now["usage_by_type"]["flow"] == 0

    http_run(scenario)


def test_http_bulk_delete_takes_the_chosen_tags_only(app_env):
    async def scenario(client):
        used, free, kept = [await _make_tag(client, name) for name in ("Used", "Free", "Kept")]
        agent = await _make_agent(client, "A", tag_ids=[used["id"], kept["id"]])
        resp = await client.post("/api/tags/bulk-delete",
                                 json={"ids": [used["id"], free["id"], free["id"], "gone"]})
        assert resp.status_code == 200 and resp.json() == {"ok": True, "deleted": 2}
        assert _names({"tags": (await client.get("/api/tags")).json()}) == ["Kept"]
        assert _names((await client.get(f"/api/agents/{agent['id']}")).json()) == ["Kept"]
        assert (await client.post("/api/tags/bulk-delete", json={"ids": []})).status_code == 422

    http_run(scenario)


def test_http_bulk_delete_of_unused_spares_a_tag_taken_into_use(app_env):
    async def scenario(client):
        free, taken = [await _make_tag(client, name) for name in ("Free", "Taken")]
        await _make_agent(client, "A", tag_ids=[taken["id"]])
        resp = await client.post("/api/tags/bulk-delete", json={
            "ids": [free["id"], taken["id"]], "only_unused": True})
        assert resp.json() == {"ok": True, "deleted": 1}
        assert _names({"tags": (await client.get("/api/tags")).json()}) == ["Taken"]

    http_run(scenario)


# --- generic PUT assignment --------------------------------------------------- #
def test_http_put_assign_replace_clear(app_env):
    async def scenario(client):
        red = await _make_tag(client, "Red", color="#FF0000")
        blue = await _make_tag(client, "Blue", color="#0000FF")
        agent = await _make_agent(client, "A")
        assert agent["tags"] == []

        resp = await client.put(f"/api/tags/entities/agent/{agent['id']}",
                                json={"tag_ids": [red["id"]]})
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"entity_type": "agent", "entity_id": agent["id"],
                               "tags": [{"id": red["id"], "name": "Red",
                                         "color": "#FF0000"}]}

        resp = await client.put(f"/api/tags/entities/agent/{agent['id']}",
                                json={"tag_ids": [red["id"], blue["id"], red["id"]]})
        assert _names(resp.json()) == ["Blue", "Red"]      # deduped, name-sorted

        resp = await client.put(f"/api/tags/entities/agent/{agent['id']}",
                                json={"tag_ids": []})
        assert resp.json()["tags"] == []
        assert (await client.get(f"/api/agents/{agent['id']}")).json()["tags"] == []

    http_run(scenario)


def test_http_put_unknowns_and_bad_type(app_env):
    async def scenario(client):
        red = await _make_tag(client, "Red")
        agent = await _make_agent(client, "A")
        await client.put(f"/api/tags/entities/agent/{agent['id']}",
                         json={"tag_ids": [red["id"]]})

        assert (await client.put("/api/tags/entities/agent/nope",
                                 json={"tag_ids": [red["id"]]})).status_code == 404
        assert (await client.put("/api/tags/entities/widget/nope",
                                 json={"tag_ids": [red["id"]]})).status_code == 400
        resp = await client.put(f"/api/tags/entities/agent/{agent['id']}",
                                json={"tag_ids": [red["id"], "nope"]})
        assert resp.status_code == 404, resp.text
        # The failed replace changed nothing.
        assert _names((await client.get(f"/api/agents/{agent['id']}")).json()) == ["Red"]
        assert (await client.put(f"/api/tags/entities/agent/{agent['id']}",
                                 json={})).status_code == 422

    http_run(scenario)


# --- tag_ids on create / PATCH, embedded everywhere --------------------------- #
def test_http_agent_tag_ids_create_and_patch(app_env):
    async def scenario(client):
        red = await _make_tag(client, "Red")
        blue = await _make_tag(client, "Blue")
        created = await _make_agent(client, "A", tag_ids=[red["id"], red["id"]])
        assert _names(created) == ["Red"]

        replaced = await client.patch(f"/api/agents/{created['id']}",
                                      json={"name": "A", "engine": "demo",
                                            "tag_ids": [blue["id"]]})
        assert replaced.status_code == 200 and _names(replaced.json()) == ["Blue"]

        # null and omitted both leave tags alone, even on a field-changing PATCH.
        kept = await client.patch(f"/api/agents/{created['id']}",
                                  json={"name": "A2", "engine": "demo", "tag_ids": None})
        assert kept.json()["name"] == "A2" and _names(kept.json()) == ["Blue"]
        kept2 = await client.patch(f"/api/agents/{created['id']}",
                                   json={"name": "A3", "engine": "demo"})
        assert _names(kept2.json()) == ["Blue"]

        cleared = await client.patch(f"/api/agents/{created['id']}",
                                     json={"name": "A3", "engine": "demo", "tag_ids": []})
        assert cleared.json()["tags"] == []

        # Unknown tag id: 404 and no other field changes either.
        resp = await client.patch(f"/api/agents/{created['id']}",
                                  json={"name": "Nope", "engine": "demo",
                                        "tag_ids": ["nope"]})
        assert resp.status_code == 404, resp.text
        after = (await client.get(f"/api/agents/{created['id']}")).json()
        assert after["name"] == "A3" and after["tags"] == []
        assert (await client.patch("/api/agents/nope",
                                   json={"name": "X", "engine": "demo"})).status_code == 404

        before = len((await client.get("/api/agents")).json())
        resp = await client.post("/api/agents",
                                 json={"name": "Ghost", "engine": "demo",
                                       "tag_ids": ["nope"]})
        assert resp.status_code == 404, resp.text
        assert len((await client.get("/api/agents")).json()) == before

    http_run(scenario)


def test_http_flow_tag_ids_create_and_patch(app_env):
    async def scenario(client):
        red = await _make_tag(client, "Red")
        blue = await _make_tag(client, "Blue")
        flow = await _make_flow(client, "F", tag_ids=[red["id"]])
        assert _names(flow) == ["Red"]

        replaced = await client.patch(f"/api/flows/{flow['id']}",
                                      json={"name": "F", "tag_ids": [blue["id"]]})
        assert replaced.status_code == 200 and _names(replaced.json()) == ["Blue"]
        kept = await client.patch(f"/api/flows/{flow['id']}",
                                  json={"name": "F2", "tag_ids": None})
        assert _names(kept.json()) == ["Blue"]
        cleared = await client.patch(f"/api/flows/{flow['id']}",
                                     json={"name": "F2", "tag_ids": []})
        assert cleared.json()["tags"] == []

        resp = await client.patch(f"/api/flows/{flow['id']}",
                                  json={"name": "Nope", "tag_ids": ["nope"]})
        assert resp.status_code == 404, resp.text
        assert (await client.get(f"/api/flows/{flow['id']}")).json()["name"] == "F2"
        assert (await client.patch("/api/flows/nope",
                                   json={"name": "X"})).status_code == 404

        resp = await client.post("/api/flows", json={"name": "Ghost", "tag_ids": ["nope"]})
        assert resp.status_code == 404, resp.text

    http_run(scenario)


def test_http_plan_tag_ids_create_and_patch(app_env):
    async def scenario(client):
        red = await _make_tag(client, "Red")
        blue = await _make_tag(client, "Blue")
        project = await _make_project(client)
        flow = await _make_flow(client, "F", project_id=project["id"])
        chain = await _make_chain(client, flow["id"])
        assert chain["tags"] == []

        tagged = await client.post(
            "/api/flow-chains",
            json={"name": "Tagged", "steps": [{"flow_id": flow["id"]}],
                  "tag_ids": [red["id"]]})
        assert tagged.status_code == 200 and _names(tagged.json()) == ["Red"]

        replaced = await client.patch(f"/api/flow-chains/{tagged.json()['id']}",
                                      json={"tag_ids": [blue["id"]]})
        assert _names(replaced.json()) == ["Blue"]
        kept = await client.patch(f"/api/flow-chains/{tagged.json()['id']}",
                                  json={"name": "Renamed", "tag_ids": None})
        assert kept.json()["name"] == "Renamed" and _names(kept.json()) == ["Blue"]
        cleared = await client.patch(f"/api/flow-chains/{tagged.json()['id']}",
                                     json={"tag_ids": []})
        assert cleared.json()["tags"] == []
        assert (await client.patch("/api/flow-chains/nope",
                                   json={"tag_ids": [red["id"]]})).status_code == 404

        resp = await client.post(
            "/api/flow-chains",
            json={"name": "Ghost", "steps": [{"flow_id": flow["id"]}],
                  "tag_ids": ["nope"]})
        assert resp.status_code == 404, resp.text

    http_run(scenario)


def test_http_session_tag_ids_create_and_patch(app_env):
    async def scenario(client):
        red = await _make_tag(client, "Red")
        blue = await _make_tag(client, "Blue")
        agent = await _make_agent(client, "A")
        session = await _make_session(client, agent["id"], tag_ids=[red["id"]])
        assert _names(session) == ["Red"]

        replaced = await client.patch(f"/api/sessions/{session['id']}",
                                      json={"title": "T", "tag_ids": [blue["id"]]})
        assert replaced.status_code == 200 and _names(replaced.json()) == ["Blue"]
        kept = await client.patch(f"/api/sessions/{session['id']}",
                                  json={"title": "T2", "tag_ids": None})
        assert _names(kept.json()) == ["Blue"]
        cleared = await client.patch(f"/api/sessions/{session['id']}",
                                     json={"tag_ids": []})
        assert cleared.json()["tags"] == []

        resp = await client.patch(f"/api/sessions/{session['id']}",
                                  json={"title": "Nope", "tag_ids": ["nope"]})
        assert resp.status_code == 404, resp.text
        after = (await client.get(f"/api/sessions/{session['id']}")).json()
        assert after["session"]["title"] == "T2" and after["session"]["tags"] == []
        assert (await client.patch("/api/sessions/nope",
                                   json={"title": "X"})).status_code == 404

        resp = await client.post("/api/sessions",
                                 json={"agent_id": agent["id"], "tag_ids": ["nope"]})
        assert resp.status_code == 404, resp.text

    http_run(scenario)


def test_http_chat_tag_ids_create_and_patch(app_env):
    async def scenario(client):
        red = await _make_tag(client, "Red")
        blue = await _make_tag(client, "Blue")
        chat = await _make_chat(client, tag_ids=[red["id"]])
        assert _names(chat) == ["Red"]

        replaced = await client.patch(f"/api/provider-chats/{chat['id']}",
                                      json={"title": "T", "tag_ids": [blue["id"]]})
        assert replaced.status_code == 200 and _names(replaced.json()) == ["Blue"]
        kept = await client.patch(f"/api/provider-chats/{chat['id']}",
                                  json={"title": "T2", "tag_ids": None})
        assert _names(kept.json()) == ["Blue"]
        cleared = await client.patch(f"/api/provider-chats/{chat['id']}",
                                     json={"tag_ids": []})
        assert cleared.json()["tags"] == []

        resp = await client.patch(f"/api/provider-chats/{chat['id']}",
                                  json={"title": "Nope", "tag_ids": ["nope"]})
        assert resp.status_code == 404, resp.text
        after = (await client.get(f"/api/provider-chats/{chat['id']}")).json()
        assert after["chat"]["title"] == "T2" and after["chat"]["tags"] == []
        assert (await client.patch("/api/provider-chats/nope",
                                   json={"title": "X"})).status_code == 404

    http_run(scenario)


def test_http_tags_embedded_in_list_and_detail_all_types(app_env):
    async def scenario(client):
        tag = await _make_tag(client, "Shared", color="#123456")
        embedded = [{"id": tag["id"], "name": "Shared", "color": "#123456"}]
        project = await _make_project(client)
        agent = await _make_agent(client, "A", tag_ids=[tag["id"]])
        flow = await _make_flow(client, "F", project_id=project["id"],
                                tag_ids=[tag["id"]])
        chain = await _make_chain(client, flow["id"])
        await client.patch(f"/api/flow-chains/{chain['id']}", json={"tag_ids": [tag["id"]]})
        session = await _make_session(client, agent["id"], tag_ids=[tag["id"]])
        chat = await _make_chat(client, tag_ids=[tag["id"]])
        plain = await _make_agent(client, "Plain")

        lists = {
            "agent": (await client.get("/api/agents")).json(),
            "flow": (await client.get("/api/flows")).json(),
            "plan": (await client.get("/api/flow-chains")).json(),
            "session": (await client.get("/api/sessions")).json(),
            "chat": (await client.get("/api/provider-chats")).json(),
        }
        by_id = {"agent": agent["id"], "flow": flow["id"], "plan": chain["id"],
                 "session": session["id"], "chat": chat["id"]}
        for kind, rows in lists.items():
            row = next(r for r in rows if r["id"] == by_id[kind])
            assert row["tags"] == embedded, (kind, row)
        assert next(r for r in lists["agent"] if r["id"] == plain["id"])["tags"] == []

        assert (await client.get(f"/api/agents/{agent['id']}")).json()["tags"] == embedded
        assert (await client.get(f"/api/flows/{flow['id']}")).json()["tags"] == embedded
        assert (await client.get(f"/api/flow-chains/{chain['id']}")).json()["tags"] == embedded
        assert (await client.get(f"/api/sessions/{session['id']}")).json()["session"]["tags"] == embedded
        assert (await client.get(f"/api/provider-chats/{chat['id']}")).json()["chat"]["tags"] == embedded

    http_run(scenario)


def test_http_usage_by_type_counts(app_env):
    async def scenario(client):
        tag = await _make_tag(client, "Everywhere")
        agent = await _make_agent(client, "A", tag_ids=[tag["id"]])
        await _make_agent(client, "B", tag_ids=[tag["id"]])
        project = await _make_project(client)
        flow = await _make_flow(client, "F", project_id=project["id"],
                                tag_ids=[tag["id"]])
        chain = await _make_chain(client, flow["id"])
        await client.patch(f"/api/flow-chains/{chain['id']}", json={"tag_ids": [tag["id"]]})
        session = await _make_session(client, agent["id"], tag_ids=[tag["id"]])
        await _make_chat(client, tag_ids=[tag["id"]])

        usage = (await client.get(f"/api/tags/{tag['id']}")).json()["usage_by_type"]
        expected = dict.fromkeys(_ALL_KEYS, 0)
        expected.update({"agent": 2, "flow": 1, "plan": 1, "session": 1, "chat": 1})
        assert usage == expected

        # Live counts: clearing one assignment drops only its type.
        await client.put(f"/api/tags/entities/session/{session['id']}",
                         json={"tag_ids": []})
        usage = (await client.get(f"/api/tags/{tag['id']}")).json()["usage_by_type"]
        assert usage["session"] == 0 and usage["agent"] == 2

        listed = (await client.get("/api/tags")).json()
        assert listed[0]["usage_by_type"] == usage

    http_run(scenario)


def test_http_list_filter_by_tag_ids(app_env):
    async def scenario(client):
        red = await _make_tag(client, "Red")
        blue = await _make_tag(client, "Blue")
        await _make_agent(client, "RedAgent", tag_ids=[red["id"]])
        await _make_agent(client, "BlueAgent", tag_ids=[blue["id"]])
        await _make_agent(client, "Plain")

        resp = await client.get("/api/agents", params=[("tag_ids", red["id"])])
        assert [r["name"] for r in resp.json()] == ["RedAgent"]
        resp = await client.get("/api/agents",
                                params=[("tag_ids", red["id"]), ("tag_ids", blue["id"])])
        assert sorted(r["name"] for r in resp.json()) == ["BlueAgent", "RedAgent"]
        assert (await client.get("/api/agents", params=[("tag_ids", "nope")])).status_code == 404
        assert len((await client.get("/api/agents")).json()) == 3

    http_run(scenario)


def test_http_new_entity_types_full_lifecycle(app_env):
    """Projects, prompts, machines, providers, commands, groups and runs all
    support create/PATCH/PUT/filter/embed/usage/delete-cleanup atomically."""

    async def scenario(client):
        red = await _make_tag(client, "Red", color="#ef4444")
        blue = await _make_tag(client, "Blue", color="#0ea5e9")

        # Unknown tag_ids on create must 404 and create nothing.
        assert (await client.post("/api/projects", json={
            "name": "Bad", "root_path": "/tmp", "tag_ids": ["missing"]})).status_code == 404
        assert (await client.post("/api/chat-prompts", json={
            "name": "Bad", "body": "b", "tag_ids": ["missing"]})).status_code == 404
        assert (await client.post("/api/runners", json={
            "name": "Bad", "tag_ids": ["missing"]})).status_code == 404
        assert (await client.post("/api/model-providers", json={
            "name": "Bad", "kind": "ollama", "base_url": "http://h:11434",
            "tag_ids": ["missing"]})).status_code == 404
        assert (await client.post("/api/commands", json={
            "name": "Bad", "command": "echo hi", "tag_ids": ["missing"]})).status_code == 404
        assert (await client.post("/api/node-groups", json={
            "name": "Bad", "nodes": [{"key": "n1", "kind": "note"}],
            "tag_ids": ["missing"]})).status_code == 404

        # Create all 7 with tags.
        proj = (await client.post("/api/projects", json={
            "name": "Proj", "root_path": "/tmp", "tag_ids": [red["id"]]})).json()
        assert _names(proj) == ["Red"]

        prompt = (await client.post("/api/chat-prompts", json={
            "name": "Prompt", "body": "Do it", "tag_ids": [red["id"]]})).json()
        assert _names(prompt) == ["Red"]

        machine = (await client.post("/api/runners", json={
            "name": "Box", "tag_ids": [red["id"]]})).json()
        assert _names(machine) == ["Red"]

        provider = (await client.post("/api/model-providers", json={
            "name": "Ollama", "kind": "ollama", "base_url": "http://h:11434",
            "tag_ids": [red["id"]]})).json()
        assert _names(provider) == ["Red"]

        chat = (await client.post("/api/provider-chats", json={
            "provider_id": provider["id"], "model": "m1", "tag_ids": [red["id"]]})).json()
        assert _names(chat) == ["Red"]

        command = (await client.post("/api/commands", json={
            "name": "Cmd", "command": "echo ok", "tag_ids": [red["id"]]})).json()
        assert _names(command) == ["Red"]

        group = (await client.post("/api/node-groups", json={
            "name": "Grp", "nodes": [{"key": "n1", "kind": "note"}],
            "tag_ids": [red["id"]]})).json()
        assert _names(group) == ["Red"]

        flow = await _make_flow(client, "FlowForRun", project_id=proj["id"])
        run_resp = await client.post(f"/api/flows/{flow['id']}/runs", json={
            "tag_ids": [red["id"]]})
        assert run_resp.status_code == 200, run_resp.text
        run = run_resp.json()
        assert _names(run) == ["Red"]

        # Usage counts across all 7 new types (+ the chat under provider).
        usage = (await client.get(f"/api/tags/{red['id']}")).json()["usage_by_type"]
        for key in ("project", "prompt", "machine", "provider", "command", "group", "run", "chat"):
            assert usage[key] == 1, f"{key}: {usage}"

        # List filtering (OR + 404 on unknown id) for all 7 endpoints.
        endpoints = [
            ("/api/projects", proj["id"]),
            ("/api/chat-prompts", prompt["id"]),
            ("/api/runners", machine["id"]),
            ("/api/model-providers", provider["id"]),
            ("/api/commands", command["id"]),
            ("/api/node-groups", group["id"]),
            ("/api/flow-runs", run["id"]),
        ]
        for url, eid in endpoints:
            hit = await client.get(url, params=[("tag_ids", red["id"])])
            assert hit.status_code == 200 and [r["id"] for r in hit.json()] == [eid], url
            miss = await client.get(url, params=[("tag_ids", blue["id"])])
            assert miss.status_code == 200 and miss.json() == [], url
            bad = await client.get(url, params=[("tag_ids", "nope")])
            assert bad.status_code == 404, url

        # mark-status-counts honours tag_ids too.
        cnt_hit = (await client.get("/api/flow-runs/mark-status-counts",
                                    params=[("tag_ids", red["id"])])).json()
        cnt_miss = (await client.get("/api/flow-runs/mark-status-counts",
                                     params=[("tag_ids", blue["id"])])).json()
        assert cnt_hit["all"] == 1 and cnt_miss["all"] == 0

        # Generic PUT replaces tags on every new entity type; omitted PATCH leaves unchanged.
        assert _names((await client.put(f"/api/tags/entities/machine/{machine['id']}",
                                        json={"tag_ids": [blue["id"]]})).json()) == ["Blue"]
        patched_machine = (await client.patch(f"/api/runners/{machine['id']}",
                                              json={"name": "Box2"})).json()
        assert patched_machine["name"] == "Box2" and _names(patched_machine) == ["Blue"]

        patched_run = (await client.patch(f"/api/flow-runs/{run['id']}",
                                          json={"tag_ids": [blue["id"]]})).json()
        assert _names(patched_run) == ["Blue"]
        assert _names((await client.get(f"/api/flow-runs/{run['id']}")).json()["flow_run"]) == ["Blue"]

        # Atomic 404 on PATCH leaves existing tags untouched.
        assert (await client.patch(f"/api/projects/{proj['id']}",
                                   json={"name": "Renamed", "tag_ids": ["nope"]})).status_code == 404
        proj_after = (await client.get(f"/api/projects/{proj['id']}")).json()
        assert proj_after["name"] == "Proj" and _names(proj_after) == ["Red"]

        # Clear tags with [].
        assert _names((await client.patch(f"/api/commands/{command['id']}", json={
            "name": "Cmd", "command": "echo ok", "tag_ids": []})).json()) == []

        # Deleting entities purges their entity_tags (and provider deletes cascaded chat tags).
        assert (await client.delete(f"/api/chat-prompts/{prompt['id']}")).status_code == 200
        assert (await client.delete(f"/api/runners/{machine['id']}")).status_code == 200
        assert (await client.delete(f"/api/model-providers/{provider['id']}")).status_code == 200
        assert (await client.delete(f"/api/commands/{command['id']}")).status_code == 200
        assert (await client.delete(f"/api/node-groups/{group['id']}")).status_code == 200
        assert (await client.delete(f"/api/flow-runs/{run['id']}")).status_code == 200
        assert (await client.delete(f"/api/flows/{flow['id']}")).status_code == 200
        assert (await client.delete(f"/api/projects/{proj['id']}")).status_code == 200

        red_usage = (await client.get(f"/api/tags/{red['id']}")).json()["usage_by_type"]
        blue_usage = (await client.get(f"/api/tags/{blue['id']}")).json()["usage_by_type"]
        assert all(v == 0 for v in red_usage.values()), red_usage
        assert all(v == 0 for v in blue_usage.values()), blue_usage

    http_run(scenario)

