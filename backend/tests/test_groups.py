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
from app.models import Agent, CommandDef, Flow, Project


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


# --------------------------------------------------------------------------- #
#  Scope: a group's scope must cover its members (agents, commands, sub-flows)
# --------------------------------------------------------------------------- #
def _agent_node(agent_id):
    return {"key": "a", "kind": "agent", "agent_id": agent_id,
            "position": {"x": 10, "y": 20}}


def _script_node(command_id):
    return {"key": "s", "kind": "script", "command_id": command_id,
            "position": {"x": 10, "y": 20}}


def _subflow_node(flow_id):
    return {"key": "f", "kind": "subflow", "flow_id": flow_id,
            "position": {"x": 10, "y": 20}}


def _project_id(factory, model, row_id):
    async def read():
        async with factory() as db:
            return (await db.get(model, row_id)).project_id
    return asyncio.run(read())


def test_a_global_group_with_a_local_agent_is_refused(temp_db):
    async def seed():
        async with temp_db() as db:
            project = Project(name="P", root_path="/tmp/p")
            db.add(project)
            await db.flush()
            agent = Agent(name="Local", slug="local", engine="demo",
                          project_id=project.id)
            db.add(agent)
            await db.flush()
            await db.commit()
            return project.id, agent.id
    project_id, agent_id = asyncio.run(seed())

    with pytest.raises(HTTPException) as exc:
        asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
            name="Leak", nodes=[_agent_node(agent_id)], project_id=None)))
    assert exc.value.status_code == 400
    assert "not available globally" in str(exc.value.detail)
    assert _project_id(temp_db, Agent, agent_id) == project_id   # untouched


def test_make_global_promotes_the_local_agent(temp_db):
    async def seed():
        async with temp_db() as db:
            project = Project(name="P", root_path="/tmp/p")
            db.add(project)
            await db.flush()
            agent = Agent(name="Local", slug="local", engine="demo",
                          project_id=project.id)
            db.add(agent)
            await db.flush()
            await db.commit()
            return agent.id
    agent_id = asyncio.run(seed())

    created = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Shared", nodes=[_agent_node(agent_id)], project_id=None,
        make_global=True)))
    assert created["project_id"] is None
    assert _project_id(temp_db, Agent, agent_id) is None


def test_a_global_group_with_only_global_members_is_fine(temp_db):
    async def seed():
        async with temp_db() as db:
            agent = Agent(name="Shared", slug="shared", engine="demo")
            db.add(agent)
            await db.flush()
            await db.commit()
            return agent.id
    agent_id = asyncio.run(seed())

    created = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Global", nodes=[_agent_node(agent_id)], project_id=None)))
    assert created["project_id"] is None


def test_a_project_group_cannot_use_another_projects_agent(temp_db):
    async def seed():
        async with temp_db() as db:
            mine = Project(name="Mine", root_path="/tmp/mine")
            theirs = Project(name="Theirs", root_path="/tmp/theirs")
            db.add_all([mine, theirs])
            await db.flush()
            agent = Agent(name="Theirs", slug="theirs", engine="demo",
                          project_id=theirs.id)
            db.add(agent)
            await db.flush()
            await db.commit()
            return mine.id, agent.id
    mine_id, agent_id = asyncio.run(seed())

    with pytest.raises(HTTPException) as exc:
        asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
            name="Foreign", nodes=[_agent_node(agent_id)], project_id=mine_id)))
    assert exc.value.status_code == 400
    assert "another project" in str(exc.value.detail)

    own = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Own", nodes=[_agent_node(agent_id)], project_id=None,
        make_global=True)))
    assert own["project_id"] is None
    assert _project_id(temp_db, Agent, agent_id) is None


def test_a_global_share_promotes_commands_and_sub_flows_too(temp_db):
    async def seed():
        async with temp_db() as db:
            project = Project(name="P", root_path="/tmp/p")
            db.add(project)
            await db.flush()
            command = CommandDef(name="Build", command="make", project_id=project.id)
            flow = Flow(name="Inner", project_id=project.id, graph={})
            db.add_all([command, flow])
            await db.flush()
            await db.commit()
            return command.id, flow.id
    command_id, flow_id = asyncio.run(seed())

    with pytest.raises(HTTPException):
        asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
            name="Shared", nodes=[_script_node(command_id), _subflow_node(flow_id)])))
    created = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Shared", nodes=[_script_node(command_id), _subflow_node(flow_id)],
        make_global=True)))
    assert created["project_id"] is None
    assert _project_id(temp_db, CommandDef, command_id) is None
    assert _project_id(temp_db, Flow, flow_id) is None


def test_sharing_the_same_global_group_twice_does_not_duplicate(temp_db):
    async def seed():
        async with temp_db() as db:
            agent = Agent(name="Shared", slug="shared", engine="demo")
            db.add(agent)
            await db.flush()
            await db.commit()
            return agent.id
    agent_id = asyncio.run(seed())
    node = {**_agent_node(agent_id), "prompt": "do the thing"}

    first = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Shared", nodes=[node], project_id=None)))
    second = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Shared", nodes=[node], project_id=None)))
    assert second["id"] == first["id"]
    assert second.get("already_global") is True

    async def count():
        async with temp_db() as db:
            return len((await db.execute(
                sa.select(groups_mod.GroupTemplate))).scalars().all())
    assert asyncio.run(count()) == 1

    # A different member under the same name is a different group.
    async def seed_other():
        async with temp_db() as db:
            other = Agent(name="Other", slug="other", engine="demo")
            db.add(other)
            await db.flush()
            await db.commit()
            return other.id
    other_id = asyncio.run(seed_other())
    third = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Shared", nodes=[{**_agent_node(other_id), "prompt": "do the thing"}],
        project_id=None)))
    assert third["id"] != first["id"]
    assert "already_global" not in third
    assert asyncio.run(count()) == 2

    # Same member, different prompt — also a different group.
    fourth = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Shared", nodes=[{**_agent_node(agent_id), "prompt": "do it again"}],
        project_id=None)))
    assert fourth["id"] not in (first["id"], third["id"])


def test_a_project_group_is_not_deduped_against_a_global_one(temp_db):
    async def seed():
        async with temp_db() as db:
            project = Project(name="P", root_path="/tmp/p")
            db.add(project)
            await db.flush()
            agent = Agent(name="Local", slug="local", engine="demo",
                          project_id=project.id)
            db.add(agent)
            await db.flush()
            await db.commit()
            return project.id, agent.id
    project_id, agent_id = asyncio.run(seed())
    node = {**_agent_node(agent_id), "prompt": "p"}

    asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Team", nodes=[node], project_id=project_id)))
    shared = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Team", nodes=[node], project_id=None, make_global=True)))
    assert shared["project_id"] is None
    assert "already_global" not in shared

    async def count():
        async with temp_db() as db:
            return len((await db.execute(
                sa.select(groups_mod.GroupTemplate))).scalars().all())
    assert asyncio.run(count()) == 2


def test_patch_to_global_needs_the_same_acceptance(temp_db):
    async def seed():
        async with temp_db() as db:
            project = Project(name="P", root_path="/tmp/p")
            db.add(project)
            await db.flush()
            agent = Agent(name="Local", slug="local", engine="demo",
                          project_id=project.id)
            db.add(agent)
            await db.flush()
            await db.commit()
            return project.id, agent.id
    project_id, agent_id = asyncio.run(seed())
    created = asyncio.run(groups_mod.create_node_group(GroupTemplateIn(
        name="Local group", nodes=[_agent_node(agent_id)],
        project_id=project_id)))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(groups_mod.update_node_group(
            created["id"], GroupTemplatePatchIn(project_id=None)))
    assert exc.value.status_code == 400

    updated = asyncio.run(groups_mod.update_node_group(
        created["id"], GroupTemplatePatchIn(project_id=None, make_global=True)))
    assert updated["project_id"] is None
    assert _project_id(temp_db, Agent, agent_id) is None
