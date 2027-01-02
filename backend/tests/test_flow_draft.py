"""Draft-flow mode: the builder catalog scopes and the queue-time section.

Route-level tests against a throwaway database with a stub runner/bus
(the same shape as `test_agent_capabilities.py`): the catalog is whatever a
turn's prompt actually carries, and a drafted global flow saves through the
normal flow creation.
"""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.routes import flows as flows_routes
from app.api.routes import sessions as sessions_mod
from app.api.routes import shared_maps as shared_maps_mod
from app.api.routes.schemas import FlowIn, SessionIn, TurnIn
from app.config import settings
from app.db import Base
from app.models import Agent, AgentEnvSet, CommandDef, EnvSet, EnvVar, Flow, Project, Turn
from app.services import capabilities as caps_mod
from app.services import flow_draft


class FakeRunner:
    def __init__(self):
        self.enqueued: list[str] = []

    async def enqueue_turn(self, turn_id: str, priority: int = 100) -> str:
        self.enqueued.append(turn_id)
        return turn_id


class FakeBus:
    async def publish(self, topic: str, payload: dict) -> None:
        pass


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'draft.db'}")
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

    monkeypatch.setattr(sessions_mod, "session_scope", scope)
    monkeypatch.setattr(flows_routes, "session_scope", scope)
    monkeypatch.setattr(shared_maps_mod, "session_scope", scope)
    monkeypatch.setattr(caps_mod, "session_scope", scope)
    monkeypatch.setattr(sessions_mod, "runner", FakeRunner())
    monkeypatch.setattr(sessions_mod, "bus", FakeBus())

    previous_data_dir = settings.data_dir
    object.__setattr__(settings, "data_dir", tmp_path / "data")
    (tmp_path / "data" / "uploads").mkdir(parents=True, exist_ok=True)

    yield factory
    object.__setattr__(settings, "data_dir", previous_data_dir)
    asyncio.run(engine.dispose())


def _project(factory, name="P") -> str:
    async def scenario():
        async with factory() as s:
            project = Project(name=name, root_path="/tmp/proj")
            s.add(project)
            await s.commit()
            return project.id
    return asyncio.run(scenario())


def _agent(factory, name, project_id=None, **kwargs) -> str:
    async def scenario():
        async with factory() as s:
            agent = Agent(name=name, slug=f"draft-{uuid4().hex[:10]}", engine="demo",
                          project_id=project_id, **kwargs)
            s.add(agent)
            await s.commit()
            return agent.id
    return asyncio.run(scenario())


def _command(factory, name, project_id=None) -> str:
    async def scenario():
        async with factory() as s:
            command = CommandDef(name=name, command="true", project_id=project_id)
            s.add(command)
            await s.commit()
            return command.id
    return asyncio.run(scenario())


def _flow(factory, name, project_id=None) -> str:
    async def scenario():
        async with factory() as s:
            flow = Flow(name=name, project_id=project_id,
                        graph={"nodes": [], "edges": []})
            s.add(flow)
            await s.commit()
            return flow.id
    return asyncio.run(scenario())


def _session(factory, agent_id, project_id) -> str:
    async def scenario():
        row = await sessions_mod.create_session(
            SessionIn(agent_id=agent_id, title="draft", project_id=project_id))
        return row["id"]
    return asyncio.run(scenario())


def _turn_prompt(factory, turn_id) -> str:
    async def scenario():
        async with factory() as s:
            return (await s.get(Turn, turn_id)).prompt
    return asyncio.run(scenario())


def test_catalog_scopes_are_strict(env):
    factory = env
    proj, other = _project(factory, "P"), _project(factory, "Q")
    _agent(factory, "GlobalSec")
    _agent(factory, "ProjSec", project_id=proj)
    _agent(factory, "OtherSec", project_id=other)
    _agent(factory, "OldGlobal", is_archived=True)
    _command(factory, "GlobalCmd")
    _command(factory, "ProjCmd", project_id=proj)
    _flow(factory, "GlobalFlow")
    _flow(factory, "ProjFlow", project_id=proj)

    async def scenario():
        async with factory() as s:
            glob = await flow_draft.catalog(s, scope="global")
            proj_cat = await flow_draft.catalog(s, scope="project", project_id=proj)
            with pytest.raises(ValueError):
                await flow_draft.catalog(s, scope="project")
            return glob, proj_cat

    glob, proj_cat = asyncio.run(scenario())
    assert [a["name"] for a in glob["agents"]] == ["GlobalSec"]
    assert [c["name"] for c in glob["commands"]] == ["GlobalCmd"]
    assert [f["name"] for f in glob["flows"]] == ["GlobalFlow"]
    assert {a["name"] for a in proj_cat["agents"]} == {"GlobalSec", "ProjSec"}
    assert {c["name"] for c in proj_cat["commands"]} == {"GlobalCmd", "ProjCmd"}


def test_global_draft_section_uses_only_the_global_catalog(env):
    factory = env
    proj = _project(factory)
    architect = _agent(factory, "Architect")
    _agent(factory, "GlobalRecon")
    _agent(factory, "ProjOnlyPentest", project_id=proj)
    _command(factory, "PortScan")
    session_id = _session(factory, architect, proj)

    async def scenario():
        drafted = await sessions_mod.create_turn(
            session_id, TurnIn(prompt="prepare a reusable pentest flow",
                               flow_builder=True, draft_scope="global"))
        plain = await sessions_mod.create_turn(session_id, TurnIn(prompt="hello"))
        return drafted["id"], plain["id"]

    drafted_id, plain_id = asyncio.run(scenario())
    prompt = _turn_prompt(factory, drafted_id)
    assert "<flow-draft" in prompt and "`flow-draft`" in prompt
    assert '"scope": "global"' in prompt
    assert "GlobalRecon" in prompt and "PortScan" in prompt
    assert "ProjOnlyPentest" not in prompt          # project member stays out
    assert "Do not base it" in prompt               # reusable, not repo-tailored
    assert "do not write it to a file" in prompt  # draft rides in the reply text
    assert "failed turn" in prompt and "ONLY deliverable" in prompt  # draw now, don't defer
    assert "DAG" in prompt and "Self-check" in prompt  # no cycles, verify before sending
    assert "instead of asking clarifying questions" not in prompt
    assert "<flow-draft" not in _turn_prompt(factory, plain_id)


def test_project_scope_needs_a_project_session(env):
    factory = env
    architect = _agent(factory, "Architect")
    global_session = _session(factory, architect, None)

    async def scenario():
        with pytest.raises(HTTPException) as bad_scope:
            await sessions_mod.create_turn(
                global_session, TurnIn(prompt="x", flow_builder=True, draft_scope="moon"))
        with pytest.raises(HTTPException) as no_project:
            await sessions_mod.create_turn(
                global_session, TurnIn(prompt="x", flow_builder=True, draft_scope="project"))
        return bad_scope.value, no_project.value

    bad_scope, no_project = asyncio.run(scenario())
    assert bad_scope.status_code == 400 and "draft_scope" in bad_scope.detail
    assert no_project.status_code == 400 and "target project" in no_project.detail


def test_global_session_can_draft_for_a_chosen_project(env):
    factory = env
    proj, other = _project(factory, "P"), _project(factory, "Q")
    architect = _agent(factory, "Architect")
    _agent(factory, "ProjSec", project_id=proj)
    _agent(factory, "OtherSec", project_id=other)
    global_session = _session(factory, architect, None)

    async def scenario():
        turn = await sessions_mod.create_turn(
            global_session, TurnIn(prompt="draft it for that project",
                                   flow_builder=True, draft_scope="project",
                                   draft_project_id=proj))
        with pytest.raises(HTTPException) as missing:
            await sessions_mod.create_turn(
                global_session, TurnIn(prompt="x", flow_builder=True,
                                       draft_scope="project", draft_project_id="nope"))
        return turn["id"], missing.value

    turn_id, missing = asyncio.run(scenario())
    prompt = _turn_prompt(factory, turn_id)
    assert f'project-id="{proj}"' in prompt
    assert "ProjSec" in prompt and "OtherSec" not in prompt
    assert missing.status_code == 400 and "does not exist" in missing.detail


def test_catalog_endpoint_scopes(env):
    factory = env
    proj = _project(factory)
    _agent(factory, "GlobalSec")
    _agent(factory, "ProjSec", project_id=proj)

    async def scenario():
        glob = await flows_routes.flow_draft_catalog(scope="global")
        proj_cat = await flows_routes.flow_draft_catalog(scope="project", project_id=proj)
        with pytest.raises(HTTPException):
            await flows_routes.flow_draft_catalog(scope="project")
        with pytest.raises(HTTPException):
            await flows_routes.flow_draft_catalog(scope="moon")
        return glob, proj_cat

    glob, proj_cat = asyncio.run(scenario())
    assert [a["name"] for a in glob["agents"]] == ["GlobalSec"]
    assert {a["name"] for a in proj_cat["agents"]} == {"GlobalSec", "ProjSec"}
    assert glob["project_id"] is None and proj_cat["project_id"] == proj


def test_global_draft_saves_as_a_global_flow(env):
    factory = env
    recon = _agent(factory, "GlobalRecon")
    reporter = _agent(factory, "GlobalReporter")
    scan = _command(factory, "PortScan")

    async def scenario():
        flow = await flows_routes.create_flow(FlowIn(
            name="Pentest (reusable)", description="Reusable pentest",
            project_id=None,
            nodes=[
                {"key": "recon", "kind": "agent", "label": "Recon", "agent_id": recon,
                 "prompt": "Recon the target {{ inputs.target }}"},
                {"key": "scan", "kind": "script", "label": "Port scan",
                 "command_id": scan},
                {"key": "approve", "kind": "approval", "label": "Scope approved?",
                 "message": "Approve the scope"},
                {"key": "report", "kind": "agent", "label": "Report",
                 "agent_id": reporter,
                 "prompt": "Report from {{ nodes.recon.output.summary }}"},
            ],
            edges=[{"from": "recon", "to": "scan", "condition": "always"},
                   {"from": "scan", "to": "approve", "condition": "on_success"},
                   {"from": "approve", "to": "report", "condition": "always"}],
        ))
        return flow

    flow = asyncio.run(scenario())
    assert flow["project_id"] is None
    assert flow["graph"]["nodes"] and len(flow["graph"]["nodes"]) == 4


# -- draft v2: definitions + shared maps --------------------------------------

from app.api.routes.schemas import DraftApplyIn
from sqlalchemy import select as _sel


def _apply(payload):
    return asyncio.run(flows_routes.flow_draft_apply(DraftApplyIn(**payload)))


def _pentest_payload(scope="global", project_id=None, agent_name="SecOps"):
    return {
        "scope": scope,
        "project_id": project_id,
        "flow": {
            "name": "Pentest", "description": "", "project_id": project_id,
            "nodes": [
                {"key": "a1", "kind": "agent", "label": "Scan", "agent_key": "sec",
                 "prompt": "Scan {{ inputs.target }}"},
                {"key": "a2", "kind": "agent", "label": "Report", "agent_key": "rep",
                 "prompt": "Write the report"},
                {"key": "c1", "kind": "script", "label": "Nmap", "command_key": "nmap"},
            ],
            "edges": [{"from": "a1", "to": "a2"}, {"from": "a2", "to": "c1"}],
            "groups": [],
        },
        "definitions": {
            "maps": [{"key": "targets", "path": "maps/targets.md",
                      "entries": {"SCOPE": "docs/scope.md", "CREDS": "secrets/creds.md"}}],
            "agents": [
                {"key": "sec", "name": agent_name, "engine": "demo",
                 "skill_prompt": "Be the scanner.", "map_keys": ["targets"],
                 "files": [{"path": "notes.md", "content": "hello"}]},
                {"key": "rep", "name": "Reporter", "engine": "demo",
                 "skill_prompt": "Be the writer.", "map_keys": ["targets"]},
            ],
            "commands": [{"key": "nmap", "name": "Nmap scan", "command": "nmap -sV x"}],
        },
    }


def _agents_by_name(factory):
    async def scenario():
        async with factory() as s:
            rows = (await s.execute(_sel(Agent))).scalars().all()
            return {a.name: a for a in rows}
    return asyncio.run(scenario())


def test_apply_persists_draft_inputs_in_the_graph(env):
    payload = _pentest_payload()
    payload["flow"]["inputs"] = [{"name": "target", "description": "What to scan"},
                                 {"name": "", "description": "nameless — dropped"}]
    result = _apply(payload)
    assert result["flow"]["graph"]["inputs"] == [
        {"name": "target", "description": "What to scan"}]


def test_apply_creates_definitions_shared_map_and_flow(env):
    factory = env
    result = _apply(_pentest_payload())
    created = result["created"]
    assert [a["name"] for a in created["agents"]] == ["SecOps", "Reporter"]
    assert all(not a["reused"] for a in created["agents"])
    assert created["commands"][0]["name"] == "Nmap scan"
    assert created["maps"][0]["key"] == "targets"
    assert set(created["maps"][0]["used_by"]) == {"SecOps", "Reporter"}

    agents = _agents_by_name(factory)
    sec, rep = agents["SecOps"], agents["Reporter"]
    sec_map = [f for f in sec.files if f["path"] == "maps/targets.md"]
    rep_map = [f for f in rep.files if f["path"] == "maps/targets.md"]
    assert len(sec_map) == 1 and len(rep_map) == 1
    assert sec_map[0]["batch"] == rep_map[0]["batch"]  # one shared staged file
    assert 'Shared map "targets"' in sec.skill_prompt
    assert "- SCOPE -> docs/scope.md" in sec.skill_prompt
    assert sec.capabilities.get("ingest") is not None

    flow_id = result["flow"]["id"]

    async def scenario():
        async with factory() as s:
            flow = await s.get(Flow, flow_id)
            return flow.graph
    graph = asyncio.run(scenario())
    nodes = {n["key"]: n for n in graph["nodes"]}
    assert nodes["a1"]["agent_id"] == sec.id and "agent_key" not in nodes["a1"]
    assert nodes["a2"]["agent_id"] == rep.id
    assert nodes["c1"]["command_id"] == created["commands"][0]["id"]


def test_apply_reuses_by_name_and_scopes_to_project(env):
    factory = env
    _apply(_pentest_payload())
    again = _apply(_pentest_payload(agent_name="SecOps"))
    assert again["created"]["agents"][0]["reused"] is True
    assert len(_agents_by_name(factory)) == 2

    proj = _project(factory, "Targets")
    payload = _pentest_payload(scope="project", project_id=proj,
                               agent_name="ProjSec")
    result = _apply(payload)
    # Reporter already exists globally; a project draft reuses the global member
    assert result["created"]["agents"][1]["reused"] is True
    agents = _agents_by_name(factory)
    assert agents["ProjSec"].project_id == proj
    flow_id = result["flow"]["id"]

    async def scenario():
        async with factory() as s:
            return (await s.get(Flow, flow_id)).project_id
    assert asyncio.run(scenario()) == proj


def test_apply_env_values_warn_and_bad_engine_rolls_back(env):
    factory = env
    payload = _pentest_payload()
    payload["definitions"]["agents"][0]["env_sets"] = [{
        "name": "Pentest keys",
        "vars": [{"key": "API_TOKEN", "value": "s3cr3t-value", "is_secret": True}]}]
    result = _apply(payload)
    assert any("values" in w for w in result["warnings"])
    assert "s3cr3t-value" not in str(result)

    async def scenario():
        async with factory() as s:
            eset = (await s.execute(_sel(EnvSet))).scalars().first()
            var = (await s.execute(_sel(EnvVar))).scalars().first()
            return eset, var
    eset, var = asyncio.run(scenario())
    assert eset.name == "Pentest keys"
    assert var.key == "API_TOKEN" and var.value_enc != "s3cr3t-value" and var.is_secret

    bad = _pentest_payload(agent_name="BadEngine")
    bad["definitions"]["agents"][0]["engine"] = "no-such-engine"
    with pytest.raises(HTTPException) as excinfo:
        _apply(bad)
    assert excinfo.value.status_code == 400
    assert "BadEngine" not in _agents_by_name(factory)


def test_apply_node_map_on_existing_agent_leaves_definition(env):
    factory = env
    veteran = _agent(factory, "Veteran", skill_prompt="Original instructions.")
    payload = {
        "scope": "global", "project_id": None,
        "flow": {"name": "Legacy", "description": "", "project_id": None,
                 "nodes": [{"key": "a1", "kind": "agent", "label": "Scan",
                            "agent_id": veteran, "prompt": "Scan it",
                            "map_keys": ["targets"]}],
                 "edges": [], "groups": []},
        "definitions": {"agents": [], "commands": [],
                        "maps": [{"key": "targets", "path": "maps/targets.md",
                                  "entries": {"SCOPE": "docs/scope.md"}}]},
    }
    result = _apply(payload)
    assert set(result["created"]["maps"][0]["used_by"]) == {"Veteran"}
    flow_id = result["flow"]["id"]

    async def scenario():
        async with factory() as s:
            flow = await s.get(Flow, flow_id)
            agent = await s.get(Agent, veteran)
            return flow.graph["nodes"][0]["prompt"], agent.skill_prompt, agent.files
    prompt, skill, files = asyncio.run(scenario())
    assert 'Shared map "targets"' in prompt
    assert skill == "Original instructions."
    assert not files


def test_catalog_carries_creation_options(env):
    result = asyncio.run(flows_routes.flow_draft_catalog(scope="global"))
    assert "demo" in result["engines"] or result["engines"]
    assert result["runners"] == [] or isinstance(result["runners"], list)
    assert isinstance(result["env_sets"], list)
    assert "autonomous" in result["permission_presets"]


def test_catalog_section_instructs_shared_maps():
    section = flow_draft.catalog_section({
        "scope": "global", "project_id": None,
        "agents": [], "commands": [], "flows": [],
        "engines": ["demo"], "runners": [], "env_sets": [],
        "permission_presets": ["readonly"],
    })
    # shared artefacts go in ONE map and are referenced by key, not copied as literals
    assert "definitions.maps" in section
    assert "put them in ONE map" in section
    assert "never copy literal file names into several prompts" in section
    assert "never invent variant names" in section
    # no natural carrier -> propose a dedicated mapping-keeper agent
    assert "mapping keeper" in section


# -- patch B: shared-map registry ----------------------------------------------

from app.api.routes.schemas import SharedMapIn, SharedMapUpdateIn
from app.models import SharedMap


def _maps(factory):
    async def scenario():
        async with factory() as s:
            rows = (await s.execute(_sel(SharedMap))).scalars().all()
            return {(m.key, m.project_id): m for m in rows}
    return asyncio.run(scenario())


def test_apply_registers_then_reuses_stored_map(env):
    factory = env
    first = _apply(_pentest_payload())
    assert first["created"]["maps"][0]["reused"] is False
    assert ("targets", None) in _maps(factory)

    changed = _pentest_payload(agent_name="SecOps2")
    changed["flow"]["name"] = "Pentest again"
    changed["definitions"]["maps"][0]["entries"]["SCOPE"] = "CHANGED.md"
    second = _apply(changed)
    assert second["created"]["maps"][0]["reused"] is True
    assert any("already exists" in w for w in second["warnings"])
    agents = _agents_by_name(factory)
    assert "docs/scope.md" in agents["SecOps2"].skill_prompt
    assert "CHANGED.md" not in agents["SecOps2"].skill_prompt
    assert len(_maps(factory)) == 1

    # Referencing a registered map by key alone (no redefinition) also resolves.
    bare = {
        "scope": "global", "project_id": None,
        "flow": {"name": "Bare", "description": "", "project_id": None,
                 "nodes": [{"key": "a1", "kind": "agent", "label": "Write",
                            "agent_key": "rep2", "prompt": "Write it"}],
                 "edges": [], "groups": []},
        "definitions": {"agents": [{"key": "rep2", "name": "Reporter2",
                                    "engine": "demo", "skill_prompt": "Write.",
                                    "map_keys": ["targets"]}],
                        "commands": [], "maps": []},
    }
    third = _apply(bare)
    assert third["created"]["maps"][0]["reused"] is True
    assert 'Shared map "targets"' in _agents_by_name(factory)["Reporter2"].skill_prompt
    assert len(_maps(factory)) == 1


def test_project_map_scope_precedence(env):
    factory = env
    _apply(_pentest_payload())  # global "targets"
    proj = _project(factory, "MapsProj")
    payload = _pentest_payload(scope="project", project_id=proj, agent_name="ProjSec")
    result = _apply(payload)
    assert result["created"]["maps"][0]["reused"] is True  # global map reused
    assert all(pid is None for _, pid in _maps(factory))

    local = {
        "scope": "project", "project_id": proj,
        "flow": {"name": "Local", "description": "", "project_id": proj,
                 "nodes": [{"key": "a1", "kind": "agent", "label": "Scan",
                            "agent_key": "sec", "prompt": "Scan"}],
                 "edges": [], "groups": []},
        "definitions": {"agents": [{"key": "sec", "name": "LocalSec",
                                    "engine": "demo", "skill_prompt": "Scan.",
                                    "map_keys": ["localmap"]}],
                        "commands": [],
                        "maps": [{"key": "localmap", "path": "maps/local.md",
                                  "entries": {"A": "a.md"}}]},
    }
    created = _apply(local)
    assert created["created"]["maps"][0]["reused"] is False
    assert ("localmap", proj) in _maps(factory)


def test_catalog_lists_registered_maps_in_scope(env):
    factory = env
    _apply(_pentest_payload())
    proj = _project(factory, "CatProj")
    local = {
        "scope": "project", "project_id": proj,
        "flow": {"name": "Local", "description": "", "project_id": proj,
                 "nodes": [{"key": "a1", "kind": "agent", "label": "Scan",
                            "agent_key": "sec", "prompt": "Scan"}],
                 "edges": [], "groups": []},
        "definitions": {"agents": [{"key": "sec", "name": "LocalSec",
                                    "engine": "demo", "skill_prompt": "Scan.",
                                    "map_keys": ["localmap"]}],
                        "commands": [],
                        "maps": [{"key": "localmap", "path": "maps/local.md",
                                  "entries": {"A": "a.md"}}]},
    }
    _apply(local)

    async def scenario():
        async with factory() as s:
            glob = await flow_draft.catalog(s, scope="global")
            projcat = await flow_draft.catalog(s, scope="project", project_id=proj)
            return glob, projcat
    glob, projcat = asyncio.run(scenario())
    assert [m["key"] for m in glob["maps"]] == ["targets"]
    assert [m["key"] for m in projcat["maps"]] == ["localmap", "targets"]
    section = flow_draft.catalog_section(projcat)
    assert "Shared maps in the catalog" in section
    assert "`targets`" in section and "do NOT redefine" in section

    slim = asyncio.run(flows_routes.flow_draft_catalog(scope="global"))
    assert [m["key"] for m in slim["maps"]] == ["targets"]


def test_shared_map_crud_routes(env):
    row = asyncio.run(shared_maps_mod.create_shared_map(
        SharedMapIn(key="crudmap", entries={"A": "a.md"})))
    assert row["key"] == "crudmap" and row["entries"] == {"A": "a.md"}
    assert row["file_ref"]["path"] == "maps/map.md"

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(shared_maps_mod.create_shared_map(
            SharedMapIn(key="crudmap", entries={"A": "x.md"})))
    assert excinfo.value.status_code == 409

    updated = asyncio.run(shared_maps_mod.update_shared_map(
        row["id"], SharedMapUpdateIn(entries={"A": "b.md", "B": "c.md"})))
    assert updated["entries"] == {"A": "b.md", "B": "c.md"}
    assert updated["file_ref"]["batch"] != row["file_ref"]["batch"]

    listed = asyncio.run(shared_maps_mod.list_shared_maps(project_id="global"))
    assert [r["key"] for r in listed] == ["crudmap"]

    deleted = asyncio.run(shared_maps_mod.delete_shared_map(row["id"]))
    assert deleted["deleted"] is True
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(shared_maps_mod.update_shared_map(
            row["id"], SharedMapUpdateIn(entries={"A": "z.md"})))
    assert excinfo.value.status_code == 404


# -- patch C+D: attach maps to reused agents (D is frontend-only) ------------

def _attach_payload(veteran_id, attach):
    return {
        "scope": "global", "project_id": None,
        "flow": {"name": "Attach", "description": "", "project_id": None,
                 "nodes": [{"key": "a1", "kind": "agent", "label": "Scan",
                            "agent_key": "vet", "prompt": "Scan it"}],
                 "edges": [], "groups": []},
        "definitions": {
            "maps": [{"key": "targets", "path": "maps/targets.md",
                      "entries": {"SCOPE": "docs/scope.md"}}],
            "agents": [{"key": "vet", "name": "Veteran", "engine": "demo",
                        "skill_prompt": "Drafted skill (ignored on reuse).",
                        "map_keys": ["targets"], "attach_maps": attach}],
            "commands": []},
    }


def _veteran(factory):
    async def scenario():
        async with factory() as s:
            return (await s.execute(_sel(Agent).where(Agent.name == "Veteran"))).scalars().first()
    return asyncio.run(scenario())


def test_attach_maps_appends_to_existing_definition_once(env):
    factory = env
    _agent(factory, "Veteran", skill_prompt="Original instructions.")
    result = _apply(_attach_payload(None, attach=True))
    assert result["created"]["agents"][0]["reused"] is True
    assert any("appended to the existing definition" in w for w in result["warnings"])

    vet = _veteran(factory)
    assert vet.skill_prompt.startswith("Original instructions.")
    assert vet.skill_prompt.count('Shared map "targets"') == 1
    assert "- SCOPE -> docs/scope.md" in vet.skill_prompt
    assert [f["path"] for f in vet.files] == ["maps/targets.md"]
    assert vet.capabilities.get("ingest") is not None

    # Second attach is a no-op: no duplicated section, no second file ref.
    _apply(_attach_payload(None, attach=True))
    vet = _veteran(factory)
    assert vet.skill_prompt.count('Shared map "targets"') == 1
    assert len(vet.files) == 1


def test_reused_agent_without_attach_only_warns(env):
    factory = env
    _agent(factory, "Veteran", skill_prompt="Original instructions.")
    result = _apply(_attach_payload(None, attach=False))
    assert any("was not added" in w for w in result["warnings"])
    vet = _veteran(factory)
    assert vet.skill_prompt == "Original instructions."
    assert not vet.files


# -- patch E: map entry validation ----------------------------------------------

def _entries_payload(entries):
    return {
        "scope": "global", "project_id": None,
        "flow": {"name": "E", "description": "", "project_id": None,
                 "nodes": [{"key": "a1", "kind": "agent", "label": "Scan",
                            "agent_key": "sec", "prompt": "Scan"}],
                 "edges": [], "groups": []},
        "definitions": {
            "maps": [{"key": "m1", "path": "maps/m1.md", "entries": entries}],
            "agents": [{"key": "sec", "name": "SecE", "engine": "demo",
                        "skill_prompt": "Scan.", "map_keys": ["m1"]}],
            "commands": []},
    }


def test_map_entry_validation_rejects_bad_names_and_empty_values(env):
    from pydantic import ValidationError
    for bad in ({"BAD KEY": "x.md"}, {"OK": "   "}, {"x" * 81: "x.md"}, {"": "x.md"}):
        with pytest.raises(ValidationError):
            DraftApplyIn(**_entries_payload(bad))
    with pytest.raises(ValidationError):
        SharedMapIn(key="fine", entries={"no spaces": "x.md"})
    ok = DraftApplyIn(**_entries_payload({"STATUS_FRONT": "PENTESTY_STATUS_FRONT.md"}))
    assert ok.definitions.maps[0].entries["STATUS_FRONT"] == "PENTESTY_STATUS_FRONT.md"


def test_map_duplicate_targets_warn_on_apply_and_400_on_register(env):
    result = _apply(_entries_payload({"A": "same.md", "B": "same.md"}))
    assert any("same" in w for w in result["warnings"])
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(shared_maps_mod.create_shared_map(
            SharedMapIn(key="dupmap", entries={"A": "s.md", "B": "s.md"})))
    assert excinfo.value.status_code == 400


# -- repair loop + quality telemetry -------------------------------------------

def test_repair_section_is_appended_by_the_server(env):
    factory = env
    architect = _agent(factory, "Architect")
    session_id = _session(factory, architect, None)

    async def scenario():
        turn = await sessions_mod.create_turn(session_id, TurnIn(
            prompt="Fix the flow draft from your previous reply.",
            flow_builder=True, draft_scope="global",
            draft_repair_problems=["node 'scan': no agent assigned",
                                   "edge scan -> report: unknown node"],
            draft_repair_round=2))
        plain = await sessions_mod.create_turn(
            session_id, TurnIn(prompt="Fix the flow draft from your previous reply.",
                               flow_builder=True, draft_scope="global"))
        return turn["id"], plain["id"]

    repair_id, plain_id = asyncio.run(scenario())
    prompt = _turn_prompt(factory, repair_id)
    assert "<flow-draft-repair" in prompt
    assert "repair round 2 of 3" in prompt
    assert "node 'scan': no agent assigned" in prompt
    assert "edge scan -> report: unknown node" in prompt
    assert "COMPLETE corrected draft" in prompt
    assert "<flow-draft-repair" not in _turn_prompt(factory, plain_id)


def test_repair_round_is_clamped_to_three(env):
    factory = env
    architect = _agent(factory, "Architect")
    session_id = _session(factory, architect, None)

    async def scenario():
        turn = await sessions_mod.create_turn(session_id, TurnIn(
            prompt="fix", flow_builder=True, draft_scope="global",
            draft_repair_problems=["p"], draft_repair_round=9))
        return turn["id"]

    assert "repair round 3 of 3" in _turn_prompt(factory, asyncio.run(scenario()))


def test_apply_logs_draft_quality_telemetry(env):
    factory = env
    from app.models import AuditLog

    payload = _pentest_payload()
    payload["draft_quality"] = {
        "strategy": "layered", "layout": "layered, left-to-right",
        "crossings": 0, "overlaps": 0, "fit_zoom": 1.0,
        "repair_rounds": 1, "first_attempt": False,
        "prompt": "this must never be logged",
    }
    result = _apply(payload)
    assert result["flow"]["id"]

    async def scenario():
        async with factory() as s:
            rows = (await s.execute(
                _sel(AuditLog).where(AuditLog.action == "flow_draft.applied"))).scalars().all()
            return rows[-1].meta

    meta = asyncio.run(scenario())
    assert meta["quality"] == {
        "strategy": "layered", "layout": "layered, left-to-right",
        "crossings": 0, "overlaps": 0, "fit_zoom": 1.0,
        "repair_rounds": 1, "first_attempt": False,
    }


# -- schema + few-shots, two-phase drafts, repair-only turns, layout check ---

def test_catalog_section_carries_schema_and_fewshots(env):
    section = flow_draft.catalog_section({
        "scope": "global", "project_id": None,
        "agents": [], "commands": [], "flows": [],
        "engines": ["demo"], "runners": [], "env_sets": [],
        "permission_presets": ["readonly"]})
    assert '"$schema"' in section and '"type": "object"' in section
    assert "JSON Schema" in section
    for name in ("decision-gate", "repair-loop", "parallel-4", "fan-out"):
        assert f"Example: {name}" in section
    assert '"key":"gate"' in section and '"key":"each"' in section
    assert '"key":"fetch_tree"' in section and "max_iterations" in section
    assert flow_draft.needs_two_phase(7) is False
    assert flow_draft.needs_two_phase(8) is True


@pytest.mark.parametrize("phase", ["full", "skeleton", "fill"])
def test_every_phase_says_what_an_input_is_and_when_to_go_on(phase):
    section = flow_draft.catalog_section({
        "scope": "project", "project_id": "p", "agents": [], "commands": [], "flows": [],
        "engines": [], "runners": [], "env_sets": [], "permission_presets": []}, phase)
    assert "An input is ONLY for what the user gives anew" in section
    assert "agent step that changes files" in section


def test_the_examples_follow_the_rules_they_illustrate():
    from app.flows.validate import lint_graph
    for name, example in flow_draft._FEWSHOTS:
        assert not [w for w in lint_graph(example) if "goes on even when" in w], name


def _skeleton():
    return {"name": "Big", "description": "", "scope": "global",
            "inputs": [{"name": "target", "description": "What to scan"}],
            "nodes": [
                {"key": "scan", "kind": "agent", "label": "Scan target"},
                {"key": "gate", "kind": "decision", "label": "Route by findings",
                 "cases": [{"label": "clean", "when": "nodes.scan.output.critical == 0"},
                           {"label": "fix", "when": "nodes.scan.output.critical > 0"}]},
                {"key": "report", "kind": "agent", "label": "Write report"},
            ],
            "edges": [
                {"from": "scan", "to": "gate", "condition": "always"},
                {"from": "gate", "to": "report", "condition": "clean"},
                {"from": "gate", "to": "report", "condition": "default"},
            ]}


def test_skeleton_phase_is_shape_only(env):
    factory = env
    architect = _agent(factory, "Architect")
    session_id = _session(factory, architect, None)

    async def scenario():
        turn = await sessions_mod.create_turn(session_id, TurnIn(
            prompt="draft a big flow", flow_builder=True, draft_scope="global",
            draft_phase="skeleton"))
        with pytest.raises(HTTPException) as bad:
            await sessions_mod.create_turn(session_id, TurnIn(
                prompt="x", flow_builder=True, draft_scope="global",
                draft_phase="sideways"))
        return turn["id"], bad.value

    turn_id, bad = asyncio.run(scenario())
    prompt = _turn_prompt(factory, turn_id)
    assert 'phase="skeleton"' in prompt
    assert "SKELETON PHASE" in prompt
    assert "Do NOT write prompts" in prompt
    assert "JSON Schema" in prompt
    assert '"key":"scan"' in prompt  # skeleton example, not a full draft
    assert bad.status_code == 400 and "draft_phase" in bad.detail


def test_fill_phase_validates_the_skeleton_first(env):
    factory = env
    architect = _agent(factory, "Architect")
    session_id = _session(factory, architect, None)

    async def scenario():
        with pytest.raises(HTTPException) as bad:
            await sessions_mod.create_turn(session_id, TurnIn(
                prompt="fill it", flow_builder=True, draft_scope="global",
                draft_phase="fill",
                draft_skeleton={**_skeleton(), "definitions": {"agents": []}}))
        turn = await sessions_mod.create_turn(session_id, TurnIn(
            prompt="fill it", flow_builder=True, draft_scope="global",
            draft_phase="fill", draft_skeleton=_skeleton()))
        return bad.value, turn["id"]

    bad, turn_id = asyncio.run(scenario())
    assert bad.status_code == 400 and "definitions" in bad.detail
    prompt = _turn_prompt(factory, turn_id)
    assert 'phase="fill"' in prompt and "Validated skeleton" in prompt
    assert '"key":"gate"' in prompt  # the skeleton rides in the fill turn


def _big_skeleton():
    nodes = [{"key": f"step_{i}", "kind": "agent", "label": f"Step {i}"}
             for i in range(1, 9)]
    edges = [{"from": nodes[i]["key"], "to": nodes[i + 1]["key"],
              "condition": "always"} for i in range(len(nodes) - 1)]
    return {"name": "Big", "description": "", "scope": "global",
            "nodes": nodes, "edges": edges}


def test_skeleton_validate_endpoint(env):
    """The chat's between-phases check: same rules as the fill gate, read-only."""
    ok = asyncio.run(flows_routes.flow_draft_skeleton_validate(
        {"skeleton": _skeleton()}))
    assert ok == {"ok": True, "errors": [], "node_count": 3,
                  "needs_two_phase": False}
    big = asyncio.run(flows_routes.flow_draft_skeleton_validate(
        {"skeleton": _big_skeleton()}))
    assert big["ok"] and big["node_count"] == 8 and big["needs_two_phase"]
    # A bare draft object is accepted too.
    assert asyncio.run(flows_routes.flow_draft_skeleton_validate(
        _skeleton()))["ok"]
    bad = asyncio.run(flows_routes.flow_draft_skeleton_validate(
        {"skeleton": {**_skeleton(), "definitions": {"agents": []}}}))
    assert not bad["ok"] and any("definitions" in e for e in bad["errors"])
    dangling = asyncio.run(flows_routes.flow_draft_skeleton_validate(
        {"skeleton": {**_skeleton(),
                      "edges": [{"from": "scan", "to": "ghost",
                                 "condition": "always"}]}}))
    assert not dangling["ok"] and any("ghost" in e for e in dangling["errors"])
    assert not asyncio.run(flows_routes.flow_draft_skeleton_validate(
        {"skeleton": {"nodes": []}}))["ok"]
    assert not asyncio.run(flows_routes.flow_draft_skeleton_validate(
        {"skeleton": "not a draft"}))["ok"]


def test_skeleton_validate_accepts_what_the_fill_turn_accepts(env):
    """A skeleton the endpoint blesses must queue a fill turn; one it
    refuses must be refused by the fill gate too."""
    factory = env
    architect = _agent(factory, "Architect")
    session_id = _session(factory, architect, None)

    async def scenario():
        checked = await flows_routes.flow_draft_skeleton_validate(
            {"skeleton": _skeleton()})
        assert checked["ok"]
        turn = await sessions_mod.create_turn(session_id, TurnIn(
            prompt="fill it", flow_builder=True, draft_scope="global",
            draft_phase="fill", draft_skeleton=_skeleton()))
        with pytest.raises(HTTPException):
            await sessions_mod.create_turn(session_id, TurnIn(
                prompt="fill it", flow_builder=True, draft_scope="global",
                draft_phase="fill",
                draft_skeleton={**_skeleton(), "nodes": []}))
        return turn["id"]

    turn_id = asyncio.run(scenario())
    assert 'phase="fill"' in _turn_prompt(factory, turn_id)


def test_chat_js_wires_two_phase_drafting():
    """The UI half: the composer toggle sends draft_phase, a finished
    skeleton is validated through the new endpoint before the fill, and a
    bad skeleton is repaired instead of filled."""
    source = (Path(__file__).resolve().parent.parent
              / "app" / "static" / "js" / "views" / "chat.js").read_text()
    assert "draft_phase: 'skeleton'" in source
    assert "draft_phase: 'fill'" in source
    assert "draft_skeleton: skeleton" in source
    assert "/api/flow-draft/skeleton-validate" in source
    assert "TWO_PHASE_THRESHOLD = 7" in source
    assert 'id="draft-two-phase"' in source


def test_repair_turn_with_history_skips_the_catalog(env):
    factory = env
    architect = _agent(factory, "Architect")
    _agent(factory, "CatalogAgent")
    session_id = _session(factory, architect, None)

    async def scenario():
        first = await sessions_mod.create_turn(session_id, TurnIn(
            prompt="draft it", flow_builder=True, draft_scope="global"))
        repair = await sessions_mod.create_turn(session_id, TurnIn(
            prompt="fix it", flow_builder=True, draft_scope="global",
            draft_repair_problems=["node 'scan': no agent assigned"],
            draft_repair_round=1))
        return first["id"], repair["id"]

    first_id, repair_id = asyncio.run(scenario())
    assert "CatalogAgent" in _turn_prompt(factory, first_id)
    prompt = _turn_prompt(factory, repair_id)
    assert "<flow-draft-repair" in prompt
    assert "node 'scan': no agent assigned" in prompt
    assert "Available agents" not in prompt and "CatalogAgent" not in prompt
    assert '<flow-draft target=' not in prompt  # no catalog resend


def test_apply_rejects_overlapping_and_bad_port_layouts(env):
    payload = _pentest_payload()
    payload["flow"]["nodes"][0]["position"] = {"x": 0, "y": 0}
    payload["flow"]["nodes"][1]["position"] = {"x": 40, "y": 20}
    with pytest.raises(HTTPException) as excinfo:
        _apply(payload)
    assert excinfo.value.status_code == 400 and "overlap" in excinfo.value.detail

    payload = _pentest_payload()
    payload["flow"]["edges"][0]["from_port"] = "diagonal"
    with pytest.raises(HTTPException) as excinfo:
        _apply(payload)
    assert excinfo.value.status_code == 400 and "from_port" in excinfo.value.detail

    payload = _pentest_payload()
    payload["flow"]["nodes"][0]["position"] = {"x": 0, "y": 0}
    payload["flow"]["nodes"][1]["position"] = {"x": 300, "y": 0}
    payload["flow"]["nodes"][2]["position"] = {"x": 600, "y": 0}
    result = _apply(payload)
    nodes = {n["key"]: n for n in result["flow"]["graph"]["nodes"]}
    assert nodes["a1"]["position"] == {"x": 0, "y": 0}
    assert nodes["a2"]["position"] == {"x": 300, "y": 0}


def test_apply_rejects_inconsistent_position_forms(env):
    # A position that is not an object would be stored as (0, 0) without a word.
    payload = _pentest_payload()
    payload["flow"]["nodes"][0]["position"] = [0, 0]
    with pytest.raises(HTTPException) as excinfo:
        _apply(payload)
    assert excinfo.value.status_code == 400 and "position must be an object" in excinfo.value.detail

    # Flat x/y disagreeing with `position` — the diagram reads one first, the
    # server stores the other.
    payload = _pentest_payload()
    payload["flow"]["nodes"][0]["position"] = {"x": 0, "y": 0}
    payload["flow"]["nodes"][0]["x"] = 300
    with pytest.raises(HTTPException) as excinfo:
        _apply(payload)
    assert excinfo.value.status_code == 400 and "disagree" in excinfo.value.detail

    # Off the canvas: the canvas starts at (0, 0).
    payload = _pentest_payload()
    payload["flow"]["nodes"][0]["position"] = {"x": -10, "y": 0}
    with pytest.raises(HTTPException) as excinfo:
        _apply(payload)
    assert excinfo.value.status_code == 400 and "on the canvas" in excinfo.value.detail

    # Agreeing forms are fine, and a flat pair alone still places the card.
    payload = _pentest_payload()
    payload["flow"]["nodes"][0]["position"] = {"x": 0, "y": 0}
    payload["flow"]["nodes"][0]["x"] = 0
    payload["flow"]["nodes"][0]["y"] = 0
    payload["flow"]["nodes"][1]["x"] = 300
    payload["flow"]["nodes"][1]["y"] = 0
    result = _apply(payload)
    nodes = {n["key"]: n for n in result["flow"]["graph"]["nodes"]}
    assert nodes["a1"]["position"] == {"x": 0, "y": 0}
    assert nodes["a2"]["position"] == {"x": 300, "y": 0}


def test_validate_reports_layout_problems_like_apply(env):
    # The read-only check carries the same geometry rules as apply, so the
    # repair loop sees an overlapping layout before anything is written.
    payload = _pentest_payload()
    payload["flow"]["nodes"][0]["position"] = {"x": 0, "y": 0}
    payload["flow"]["nodes"][1]["position"] = {"x": 40, "y": 20}
    payload["flow"]["edges"][0]["from_port"] = "diagonal"
    result = asyncio.run(flows_routes.flow_draft_validate(DraftApplyIn(**payload)))
    assert result["ok"] is False
    assert any("overlap" in e for e in result["errors"])
    assert any("from_port" in e for e in result["errors"])


# --- settings of a draft: environments by name, effort, branch, budget ---

def _env_sets(factory, *names):
    async def scenario():
        async with factory() as db:
            rows = [EnvSet(name=name) for name in names]
            db.add_all(rows)
            await db.commit()
            return [row.id for row in rows]
    return asyncio.run(scenario())


def _attached(factory, agent_name):
    async def scenario():
        async with factory() as db:
            return (await db.execute(
                sa.select(EnvSet.name).join(AgentEnvSet, AgentEnvSet.env_set_id == EnvSet.id)
                .join(Agent, Agent.id == AgentEnvSet.agent_id).where(Agent.name == agent_name)
                .order_by(AgentEnvSet.position))).scalars().all()
    return asyncio.run(scenario())


def _settings_payload(agent=None, node=None, flow=None, **top):
    return {"scope": "global", "project_id": None, **top,
            "flow": {"name": "Set", "edges": [], "nodes": [
                {"key": "a", "kind": "agent", "label": "A", "agent_key": "n", "prompt": "Do it",
                 **(node or {})}], **(flow or {})},
            "definitions": {"agents": [{"key": "n", "name": "Newbie", "engine": "claude",
                                        **(agent or {})}]}}


def _one(factory, model, name):
    async def scenario():
        async with factory() as db:
            return (await db.execute(sa.select(model).where(model.name == name))).scalars().one()
    return asyncio.run(scenario())


def test_env_sets_named_after_the_engine_come_by_themselves(env):
    _, _, shared = _env_sets(env, "Claude envs", "Codex envs", "Shared")
    _apply(_settings_payload({"env_set_ids": [shared]}))
    assert _attached(env, "Newbie") == ["Claude envs", "Shared"]   # asked for = has the last word


def test_env_set_asked_for_by_name_and_an_unknown_one(env):
    _env_sets(env, "Claude envs", "Shared")
    result = _apply(_settings_payload({"env_set_ids": ["shared", "nope"]}))
    assert _attached(env, "Newbie") == ["Claude envs", "Shared"]
    assert any("'nope'" in w for w in result["warnings"])


def test_what_was_unticked_on_the_card_stays_off(env):
    _env_sets(env, "Claude envs")
    _apply(_settings_payload({"auto_env": False}))
    assert _attached(env, "Newbie") == []


def test_a_draft_never_overwrites_a_saved_value(env):
    (set_id,) = _env_sets(env, "Claude envs")

    async def saved(write=False):
        async with env() as db:
            if write:
                db.add(EnvVar(env_set_id=set_id, key="TOKEN", value_enc="mine"))
                await db.commit()
            return (await db.execute(sa.select(EnvVar.value_enc))).scalars().all()
    asyncio.run(saved(write=True))
    result = _apply(_settings_payload({"env_sets": [
        {"name": "claude envs", "vars": [{"key": "TOKEN", "value": "placeholder"}]}]}))
    assert asyncio.run(saved()) == ["mine"]
    assert any("saved values were kept" in w for w in result["warnings"])
    assert _attached(env, "Newbie") == ["Claude envs"]


@pytest.mark.parametrize("agent,node,general,on_agent,on_node", [
    ({}, {}, "high", "high", None),
    ({"effort": "low"}, {}, "high", "low", None),
    ({"effort": "low"}, {"effort": "max"}, "high", "low", "max"),
    ({}, {}, "", "", None),
])
def test_effort_of_a_new_agent(env, agent, node, general, on_agent, on_node):
    _apply(_settings_payload(agent, node, effort=general))
    assert _one(env, Agent, "Newbie").effort == on_agent
    saved = _one(env, Flow, "Set").graph["nodes"][0].get("effort")
    assert saved == on_node or (on_node is None and saved in (None, "__agent__"))


def test_effort_with_an_agent_you_have_goes_to_the_step(env):
    _agent(env, "Newbie")
    before = _one(env, Agent, "Newbie").effort
    _apply(_settings_payload({"effort": "max"}, effort="low"))
    assert _one(env, Agent, "Newbie").effort == before
    assert _one(env, Flow, "Set").graph["nodes"][0]["effort"] == "max"


def test_branch_and_budget_of_the_draft_are_saved(env):
    _apply(_settings_payload(flow={"target_branch": "feature/x", "max_cost_usd": 5}))
    flow = _one(env, Flow, "Set")
    assert (flow.target_branch, flow.max_cost_usd) == ("feature/x", 5)


def test_effort_rides_in_the_prompt_and_in_its_repair(env):
    session_id = _session(env, _agent(env, "Architect"), None)

    async def turns():
        first = await sessions_mod.create_turn(session_id, TurnIn(
            prompt="draft it", flow_builder=True, draft_scope="global", draft_effort="high"))
        again = await sessions_mod.create_turn(session_id, TurnIn(
            prompt="fix", flow_builder=True, draft_scope="global", draft_effort="high",
            draft_repair_problems=["x"], draft_repair_round=1))
        return first["id"], again["id"]
    first, again = asyncio.run(turns())
    assert '<flow-draft target="global" effort="high">' in _turn_prompt(env, first)
    assert 'picked effort "high"' in _turn_prompt(env, first)
    assert '<flow-draft-repair target="global" effort="high">' in _turn_prompt(env, again)


def test_draft_schema_is_one_shared_object_with_definition_items():
    from app.flows.validate import FLOW_DRAFT_SCHEMA as shared
    assert flow_draft.FLOW_DRAFT_SCHEMA is shared
    definitions = shared["properties"]["definitions"]["properties"]
    for kind, required in (("agents", ["key", "name", "engine"]),
                           ("commands", ["key", "name", "command"]),
                           ("maps", ["key"])):
        item = definitions[kind]["items"]
        assert item["type"] == "object" and item["required"] == required, kind
        assert definitions[kind]["maxItems"] in (10, 20), kind
    node_props = shared["properties"]["nodes"]["items"]["properties"]
    assert node_props["join"]["enum"] == ["all", "any"]
    assert node_props["isolate"]["type"] == "boolean"
    assert node_props["rivals"]["maxItems"] == 3
    assert "high" in node_props["effort"]["enum"]
    section = flow_draft.catalog_section({
        "scope": "global", "project_id": None, "agents": [], "commands": [], "flows": [],
        "engines": ["demo"], "runners": [], "env_sets": [], "permission_presets": []})
    assert '"commands":{"type":"array","maxItems":20' in section
    assert '"maps":{"type":"array","maxItems":10' in section


def test_draft_definitions_reject_duplicate_keys():
    from pydantic import ValidationError
    from app.api.routes.schemas import DraftDefinitionsIn
    with pytest.raises(ValidationError):
        DraftDefinitionsIn(agents=[{"key": "n", "name": "One", "engine": "demo"},
                                   {"key": "n", "name": "Two", "engine": "demo"}])


def test_a_skeleton_repair_stays_a_skeleton(env):
    """The chat reads the phase back from the prompt, so a repaired shape is
    still filled after the page is loaded again."""
    factory = env
    session_id = _session(factory, _agent(factory, "Architect"), None)

    async def scenario():
        await sessions_mod.create_turn(session_id, TurnIn(
            prompt="draft it", flow_builder=True, draft_scope="global", draft_phase="skeleton"))
        turns = []
        for phase in ("skeleton", "full"):
            turns.append((await sessions_mod.create_turn(session_id, TurnIn(
                prompt="fix it", flow_builder=True, draft_scope="global", draft_phase=phase,
                draft_repair_problems=["edge to nowhere"], draft_repair_round=2)))["id"])
        return turns

    shape, whole = (_turn_prompt(factory, t) for t in asyncio.run(scenario()))
    assert '<flow-draft-repair phase="skeleton" target="global">\nThis is repair round 2' in shape
    assert "the shape only" in shape
    assert '<flow-draft-repair target="global">' in whole and "the shape only" not in whole


def test_a_one_phase_draft_is_asked_for_whole(env):
    """Two-phase is the user's switch: without it no size makes half a draft right."""
    factory = env
    session_id = _session(factory, _agent(factory, "Architect"), None)
    turn = asyncio.run(sessions_mod.create_turn(session_id, TurnIn(
        prompt="draft it", flow_builder=True, draft_scope="global")))
    prompt = _turn_prompt(factory, turn["id"])
    assert "Return the whole flow in this reply" in prompt
    assert "two phases" not in prompt.replace("\n", " ")


def test_a_new_agent_without_a_budget_passes_the_check_before_the_save(env):
    """The check gets every field of the agent, the ones nobody set included."""
    payload = {"scope": "global", "flow": {
        "name": "F", "nodes": [{"key": "a", "kind": "agent", "label": "Do it", "prompt": "do",
                                "agent_key": "worker"}], "edges": []},
        "definitions": {"agents": [{"key": "worker", "name": "Worker", "engine": "demo"}]}}
    result = asyncio.run(flows_routes.flow_draft_validate(DraftApplyIn(**payload)))
    assert result["errors"] == []
