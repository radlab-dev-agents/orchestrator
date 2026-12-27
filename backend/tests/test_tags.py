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

from app.db import Base  # noqa: E402
from app.models import (  # noqa: E402
    TAG_COLOR_PALETTE,
    Agent,
    EntityTag,
    Flow,
    FlowChain,
    ProviderChat,
    Tag,
)
from app.services import tags as tag_service  # noqa: E402
from app.services.tags import (  # noqa: E402
    DuplicateTagError,
    EntityNotFoundError,
    InvalidColorError,
    TAG_COLOR_PALETTE as SERVICE_PALETTE,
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
            assert (await serialize_tag(db, tag))["usage_by_type"] == {
                "agent": 0, "flow": 0, "plan": 0, "session": 0, "chat": 0}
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
            assert await usage_by_type(db, red.id) == {
                "agent": 0, "flow": 1, "plan": 1, "session": 0, "chat": 0}
            assert await tag_service.entity_ids_for_tags(
                db, "flow", [red.id]) == [flow.id]
        await engine.dispose()

    asyncio.run(scenario())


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
