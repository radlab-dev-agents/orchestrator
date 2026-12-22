"""Flow nodes carry the agent's capabilities — with per-run overrides.

Pins three things: the shared queue-time preparation (`prepare_prompt`, the
same path `POST …/turns` uses), the node-over-agent precedence of every
override, and the graph save whitelist — `_graph` rebuilds nodes from a list
of keys and used to silently drop `flow_id`/`inputs`/`items`/`max_parallel`
(and would have dropped `capabilities`) on every save through the API.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import flows as flows_mod
from app.api.routes.flows import create_flow, get_flow, validate_flow
from app.api.routes.schemas import FlowIn
from app.db import Base
from app.models import Agent, ChatSession, Project
from app.services import capabilities as caps_mod


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'flowcaps.db'}")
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
    monkeypatch.setattr(flows_mod, "session_scope", scope)
    yield factory
    asyncio.run(engine.dispose())


def _project(factory) -> str:
    async def scenario():
        async with factory() as s:
            project = Project(name="CapFlow", root_path="/tmp/capflow")
            s.add(project)
            await s.commit()
            return project.id
    return asyncio.run(scenario())


def _agent(caps, **kwargs) -> Agent:
    return Agent(name=kwargs.pop("name", "A"), slug=f"a-{id(caps)}",
                 engine="demo", capabilities=caps, **kwargs)


def _session(**kwargs) -> ChatSession:
    # Transient: prepare_prompt only reads (vars, working_dir, project_id).
    return ChatSession(agent_id="a", title="t", **kwargs)


# --------------------------------------------------------------------------- #
#  The save whitelist
# --------------------------------------------------------------------------- #
def test_graph_save_keeps_per_kind_fields(env):
    factory = env
    project_id = _project(factory)

    async def scenario():
        flow = await create_flow(FlowIn(name="g", project_id=project_id, nodes=[
            {"key": "sub", "kind": "subflow", "flow_id": "KEEP",
             "inputs": {"i": 1}},
            {"key": "each", "kind": "foreach", "flow_id": "F2",
             "items": "{{ inputs.x }}", "max_parallel": 3},
            {"key": "rev", "kind": "agent", "agent_id": "a1", "prompt": "p",
             "capabilities": {"review": {"base": "dev"},
                              "vars": {"PR": "u"}}},
        ], edges=[]))
        back = await get_flow(flow["id"])
        return {n["key"]: n for n in back["graph"]["nodes"]}
    nodes = asyncio.run(scenario())
    assert nodes["sub"]["flow_id"] == "KEEP"
    assert nodes["sub"]["inputs"] == {"i": 1}
    assert nodes["each"]["items"] == "{{ inputs.x }}"
    assert nodes["each"]["max_parallel"] == 3
    assert nodes["rev"]["capabilities"] == {"review": {"base": "dev"},
                                            "vars": {"PR": "u"}}


def test_validate_flags_a_non_object_capabilities(env):
    factory = env
    project_id = _project(factory)

    async def scenario():
        async with factory() as s:
            agent = Agent(name="V", slug="v-agent", engine="demo")
            s.add(agent)
            await s.flush()
            agent_id = agent.id
        flow = await create_flow(FlowIn(
            name="v", project_id=project_id,
            nodes=[{"key": "n", "kind": "agent", "agent_id": agent_id,
                    "prompt": "hello", "capabilities": "not-an-object"}],
            edges=[]))
        result = await validate_flow(flow["id"])
        return result["problems"]
    problems = asyncio.run(scenario())
    assert any("capabilities must be an object" in p for p in problems)


# --------------------------------------------------------------------------- #
#  prepare_prompt — the shared queue-time path
# --------------------------------------------------------------------------- #
def test_node_vars_win_and_values_render_before_sections(monkeypatch):
    captured = []

    async def fake_review(base_dir, ref):
        captured.append((base_dir, ref))
        return {"DIFF": "diff SENTINEL", "BASE": "aaaaaaa", "HEAD": "bbbbbbb"}

    monkeypatch.setattr(caps_mod, "compute_review", fake_review)
    agent = _agent({"input_vars": True, "review": {"base": "main"}},
                   working_dir="/tmp/repo")
    session = _session(working_dir="/tmp/repo", vars={"PR": "session-value"})

    async def scenario():
        return await caps_mod.prepare_prompt(
            None, session, agent, "Do {{ inputs.task }} with [[PR]]",
            overrides={"vars": {"PR": "node-value"}, "review": {"base": "nodebase"}},
            render_fn=lambda text: text.replace("{{ inputs.task }}", "DONE")
                                      .replace("SENTINEL", "EATEN"))
    prepared = asyncio.run(scenario())
    assert prepared.prompt.startswith("Do DONE with node-value")
    # the node's base reached git, and the diff was appended after the render
    # (a diff full of braces must never be fed back through a template pass)
    assert captured == [("/tmp/repo", "nodebase")]
    assert "diff SENTINEL" in prepared.prompt and "EATEN" not in prepared.prompt
    assert "<diff base=\"aaaaaaa..HEAD\">" in prepared.prompt
    assert "Review instructions" in prepared.prompt


def test_unbound_key_raises_only_when_the_agent_has_input_vars():
    agent_on = _agent({"input_vars": True})
    agent_off = _agent({})

    with pytest.raises(caps_mod.UnboundVarsError) as exc:
        asyncio.run(caps_mod.prepare_prompt(
            None, _session(), agent_on, "Review [[PR]]"))
    assert "[[PR]]" in str(exc.value)

    # the capability is off: the literal token ships, nothing refuses
    prepared = asyncio.run(caps_mod.prepare_prompt(
        None, _session(), agent_off, "Review [[PR]]"))
    assert prepared.prompt == "Review [[PR]]"


def test_review_stays_off_unless_the_agent_has_the_capability(monkeypatch):
    async def boom(*_args, **_kwargs):
        raise AssertionError("compute_review must not run without the capability")
    monkeypatch.setattr(caps_mod, "compute_review", boom)
    agent = _agent({})
    session = _session(working_dir="/tmp/does-not-matter")

    # a stale node override after switching agents never enables review
    prepared = asyncio.run(caps_mod.prepare_prompt(
        None, session, agent, "Review this",
        overrides={"review": {"base": "develop"}}))
    assert "<diff" not in prepared.prompt
    assert "Review instructions" not in prepared.prompt


def test_output_schema_prefers_the_node_over_the_agent():
    node_schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    agent_schema = {"type": "object", "properties": {"b": {"type": "string"}}}
    agent = _agent({"output": {"schema": agent_schema}})
    assert caps_mod.output_schema_for(node_schema, agent.capabilities) is node_schema
    assert caps_mod.output_schema_for(None, agent.capabilities) == agent_schema
    assert caps_mod.output_schema_for({}, agent.capabilities) == agent_schema
    assert caps_mod.output_schema_for(None, {}) is None


def test_capability_values_merge_session_then_node():
    session = _session(vars={"A": "session", "B": "keep"})
    values = caps_mod.capability_values(
        session, None, {"vars": {"B": "node", "C": "only-node"}})
    assert values == {"A": "session", "B": "node", "C": "only-node"}


def test_review_base_dir_falls_back_from_session_to_agent_to_project():
    session = _session(working_dir="")
    agent = _agent({}, working_dir="/tmp/agent-dir")
    assert asyncio.run(caps_mod.review_base_dir(None, session, agent)) == \
        "/tmp/agent-dir"
    session_with = _session(working_dir="/tmp/session-dir")
    assert asyncio.run(caps_mod.review_base_dir(None, session_with, agent)) == \
        "/tmp/session-dir"
