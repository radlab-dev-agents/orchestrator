"""Node groups: the frames inside a flow graph and the library of group templates.

A group is a named set of nodes plus the edges between them. It lives in two places:
inside a flow (`graph.groups`, cleaned by `routes/flows.py`) and in the library
(`/api/node-groups`), which is what makes a group reusable in another flow.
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

from app.api.routes import groups as groups_mod
from app.api.routes.flows import _graph, _groups
from app.api.routes.schemas import GroupTemplateIn, GroupTemplatePatchIn
from app.db import Base


def nodes(*keys: str, kind: str = "agent") -> list[dict]:
    return [{"key": key, "kind": kind, "label": key.upper(),
             "position": {"x": 10, "y": 20}} for key in keys]


def edges(*pairs: tuple[str, str]) -> list[dict]:
    return [{"from": a, "to": b} for a, b in pairs]


# --------------------------------------------------------------------------- #
#  Groups inside a flow graph
# --------------------------------------------------------------------------- #
def test_a_group_remembers_its_members_and_name():
    graph = _graph(nodes("plan", "code"), edges(("plan", "code")),
                   [{"id": "prep", "name": "Preparation", "nodes": ["plan", "code"]}])
    assert graph["groups"] == [{"id": "prep", "name": "Preparation",
                                "nodes": ["plan", "code"], "collapsed": False}]


def test_a_graph_without_groups_still_carries_the_field():
    graph = _graph(nodes("plan"), [])
    assert graph["groups"] == []


def test_members_that_do_not_exist_are_dropped():
    graph = _graph(nodes("plan", "code"), [],
                   [{"id": "g", "name": "G", "nodes": ["plan", "ghost"]}])
    assert graph["groups"][0]["nodes"] == ["plan"]


def test_a_group_without_living_members_disappears():
    graph = _graph(nodes("plan"), [], [{"id": "g", "name": "G", "nodes": ["ghost"]}])
    assert graph["groups"] == []


def test_a_node_belongs_to_one_group_only():
    graph = _graph(nodes("plan", "code"), [],
                   [{"id": "a", "name": "A", "nodes": ["plan"]},
                    {"id": "b", "name": "B", "nodes": ["plan", "code"]}])
    assert [g["nodes"] for g in graph["groups"]] == [["plan"], ["code"]]


def test_group_ids_are_unique_and_never_empty():
    graph = _graph(nodes("plan", "code"), [],
                   [{"name": "Setup", "nodes": ["plan"]},
                    {"name": "Setup", "nodes": ["code"]},
                    {"id": "setup", "name": "Other", "nodes": []}])
    ids = [g["id"] for g in graph["groups"]]
    assert ids == ["setup", "setup_2"] and len(set(ids)) == len(ids)


def test_a_group_can_start_collapsed():
    groups = _groups([{"id": "g", "name": "G", "nodes": ["plan"], "collapsed": True}], {"plan"})
    assert groups[0]["collapsed"] is True


def test_a_nameless_group_gets_a_default_name():
    assert _groups([{"nodes": ["plan"]}], {"plan"})[0]["name"] == "Group"


def test_junk_in_the_groups_list_is_ignored():
    assert _groups([None, "nope", {"nodes": ["ghost"]}], {"plan"}) == []


# --------------------------------------------------------------------------- #
#  The library, against a real (temporary) database
# --------------------------------------------------------------------------- #
@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'groups.db'}")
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
    monkeypatch.setattr(groups_mod, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


def test_a_selection_becomes_a_reusable_template(temp_db):
    created = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Plan and implement", description="two steps",
        nodes=nodes("plan", "code"), edges=edges(("plan", "code")))))
    assert created["name"] == "Plan and implement"
    assert created["node_count"] == 2 and created["edge_count"] == 1
    assert created["kinds"] == ["agent"]
    assert [n["key"] for n in created["nodes"]] == ["plan", "code"]
    assert created["nodes"][0]["position"] == {"x": 10, "y": 20}   # the layout travels

    listed = asyncio.run(groups_mod.list_node_groups())
    assert [t["name"] for t in listed] == ["Plan and implement"]
    assert listed[0]["node_count"] == 2

    fetched = asyncio.run(groups_mod.get_node_group(created["id"]))
    assert fetched["edges"] == [{"from": "plan", "to": "code", "condition": "always"}]


def test_an_empty_selection_is_not_a_group(temp_db):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(groups_mod.create_node_group(GroupTemplateIn(name="Empty")))
    assert exc.value.status_code == 400


def test_a_template_can_be_renamed_and_rewritten(temp_db):
    created = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Old", nodes=nodes("a", "b"), edges=edges(("a", "b")))))
    renamed = asyncio.run(groups_mod.update_node_group(
        created["id"], GroupTemplatePatchIn(name="New")))
    assert renamed["name"] == "New" and renamed["node_count"] == 2

    rewritten = asyncio.run(groups_mod.update_node_group(
        created["id"], GroupTemplatePatchIn(nodes=nodes("x"), edges=[])))
    assert rewritten["node_count"] == 1 and rewritten["edge_count"] == 0


def test_deleting_a_template_removes_it_from_the_library(temp_db):
    created = asyncio.run(groups_mod.create_node_group(
        GroupTemplateIn(name="Temp", nodes=nodes("a"))))
    asyncio.run(groups_mod.delete_node_group(created["id"]))
    assert asyncio.run(groups_mod.list_node_groups()) == []
    with pytest.raises(HTTPException) as exc:
        asyncio.run(groups_mod.get_node_group(created["id"]))
    assert exc.value.status_code == 404


def test_unknown_templates_answer_404(temp_db):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(groups_mod.update_node_group("nope", GroupTemplatePatchIn(name="x")))
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        asyncio.run(groups_mod.delete_node_group("nope"))
    assert exc.value.status_code == 404


def test_a_template_keeps_only_edges_that_connect_its_own_nodes(temp_db):
    created = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Cut", nodes=nodes("a", "b"),
        edges=edges(("a", "b"), ("b", "outside")))))
    assert created["edge_count"] == 1


def test_templates_survive_a_fresh_read(temp_db):
    asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Stored", nodes=nodes("a"))))

    async def read():
        async with temp_db() as db:
            rows = (await db.execute(sa.select(groups_mod.GroupTemplate))).scalars().all()
            return [(r.name, len(r.nodes or [])) for r in rows]

    assert asyncio.run(read()) == [("Stored", 1)]
