"""Backup transfer: the JSON round-trip, reference remapping, merge vs skip."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import Base
from app.models import (
    Agent,
    AgentEnvSet,
    AppSetting,
    ChatPrompt,
    CommandDef,
    EnvSet,
    EnvVar,
    Flow,
    FlowChain,
    GroupTemplate,
    ModelProvider,
    Project,
    Runner,
    Trigger,
)
from app.services import transfer
from app.services.secretbox import decrypt, encrypt


# --- the harness: one throwaway SQLite database per scenario ------------------
def _engine(path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")

    @sa.event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    return engine


async def _make_db(path: Path):
    engine = _engine(path)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


GRAPH = {"nodes": [
    {"key": "build", "kind": "agent", "agent_id": "a-1", "label": "Build"},
    {"key": "test", "kind": "script", "command_id": "c-1", "label": "Test"},
], "edges": [{"from": "build", "to": "test", "condition": "always"}]}


async def _seed(maker, *, engine_name: str = "claude", agent_name: str = "Builder") -> None:
    """The canonical little instance: project, machine, env set, agent, command,
    flow (referencing the agent and the command), a trigger and a chain of flows."""
    async with maker() as db:
        db.add_all([
            Project(id="p-1", name="Repo", root_path="/srv/repo", description="demo"),
            Runner(id="r-1", name="gpu-box", secret_hash="hash-1", secret_hint="orch_abc",
                   host="10.0.0.5", max_concurrency=2),
            EnvSet(id="e-1", name="Deploy", description="deploy creds"),
        ])
        await db.flush()
        db.add(EnvVar(env_set_id="e-1", key="API_TOKEN", is_secret=True,
                      value_enc=encrypt("tok-123"), preview="••••123"))
        db.add(EnvVar(env_set_id="e-1", key="REGION", is_secret=False,
                      value_enc=encrypt("eu"), preview="••eu"))
        db.add(Agent(id="a-1", slug="builder", name=agent_name, engine=engine_name,
                     system_prompt="you build", project_id="p-1", runner_id="r-1"))
        db.add(AgentEnvSet(agent_id="a-1", env_set_id="e-1", position=0))
        db.add(CommandDef(id="c-1", name="Run tests", command="pytest -q", timeout_s=300))
        db.add(Flow(id="f-1", name="CI", graph=GRAPH))
        db.add(GroupTemplate(id="g-1", name="Build+test", description="a piece of CI",
                             nodes=GRAPH["nodes"], edges=GRAPH["edges"]))
        db.add(Trigger(id="t-1", flow_id="f-1", kind="cron", name="nightly",
                       schedule="0 2 * * *", timezone="Europe/Warsaw"))
        db.add(Flow(id="f-2", name="CI second", graph=GRAPH))
        await db.flush()
        db.add(Trigger(id="t-2", flow_id="f-2", kind="flow_run", name="after CI",
                       source_flow_id="f-1", source_outcome="failed"))
        db.add(FlowChain(id="k-1", name="The line", steps=[
            {"flow_id": "f-1", "trigger_id": "t-1"},
            {"flow_id": "f-2", "trigger_id": "t-2"},
        ]))
        await db.commit()


async def _snapshot(maker) -> dict:
    """Everything a full import must have produced — tolerant of sections a
    partial import (only=…) never touched."""
    async with maker() as db:
        async def first(model):
            return (await db.execute(sa.select(model))).scalars().first()

        def tup(row, *fields):
            return tuple(getattr(row, f) for f in fields) if row else None

        agent = await first(Agent)
        flow = await first(Flow)
        links = (await db.execute(sa.select(AgentEnvSet))).scalars().all()
        variables = {v.key: decrypt(v.value_enc) for v in
                     (await db.execute(sa.select(EnvVar))).scalars().all()}
        return {
            "project": tup(await first(Project), "id", "name"),
            "machine": tup(await first(Runner), "id", "name", "secret_hash"),
            "agent": tup(agent, "id", "slug", "name", "project_id", "runner_id"),
            "env_links": sorted(link.env_set_id for link in links),
            "vars": variables,
            "command": tup(await first(CommandDef), "id", "name", "runner_id"),
            "graph": flow.graph if flow else None,
            "group": tup(await first(GroupTemplate), "id", "name", "description"),
            "group_nodes": sorted((n["key"], n.get("agent_id") or "", n.get("command_id") or "")
                                  for n in ((await first(GroupTemplate)).nodes or []))
            if await first(GroupTemplate) else None,
            "trigger": tup(await first(Trigger), "id", "flow_id", "kind", "schedule",
                           "timezone"),
            "chain": tup(await first(FlowChain), "id", "name", "enabled"),
            "chain_steps": [(step.get("flow_id"), step.get("trigger_id"))
                            for step in ((await first(FlowChain)).steps or [])]
            if await first(FlowChain) else None,
        }


def _run(scenario):
    return asyncio.run(scenario())


# --- the round-trip -----------------------------------------------------------
def test_export_document_shape(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db)
        await src_engine.dispose()
        return document

    document = _run(scenario)
    assert document["format"] == transfer.FORMAT
    assert document["version"] == transfer.FORMAT_VERSION
    assert set(document["sections"]) == set(transfer.SECTIONS)
    agent = document["sections"]["agents"][0]
    assert agent["slug"] == "builder"
    assert agent["env_set_ids"] == ["e-1"]
    variables = {v["key"]: v for v in document["sections"]["env_sets"][0]["vars"]}
    assert variables["API_TOKEN"]["value"] == "tok-123"    # plain in the file
    assert document["sections"]["runners"][0]["secret_hash"] == "hash-1"
    assert document["sections"]["triggers"][0]["schedule"] == "0 2 * * *"
    assert document["sections"]["triggers"][0]["timezone"] == "Europe/Warsaw"


def test_import_into_a_fresh_instance(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db)
        dst_engine, dst = await _make_db(tmp_path / "dst.sqlite3")
        async with dst() as db:
            report = await transfer.apply_import(db, document)
            await db.commit()
            snapshot = await _snapshot(dst)
        await src_engine.dispose()
        await dst_engine.dispose()
        return document, report, snapshot

    _document, report, snapshot = _run(scenario)
    assert report["ok"] is True
    assert report["total"] == {"created": 11, "updated": 0, "skipped": 0, "failed": 0}
    # the ids survive — references need no remapping when the instance is empty
    assert snapshot["agent"] == ("a-1", "builder", "Builder", "p-1", "r-1")
    assert snapshot["env_links"] == ["e-1"]
    assert snapshot["vars"] == {"API_TOKEN": "tok-123", "REGION": "eu"}
    assert snapshot["machine"] == ("r-1", "gpu-box", "hash-1")
    assert snapshot["graph"]["nodes"][0]["agent_id"] == "a-1"
    assert snapshot["graph"]["nodes"][1]["command_id"] == "c-1"
    assert snapshot["group"] == ("g-1", "Build+test", "a piece of CI")
    assert snapshot["group_nodes"] == [("build", "a-1", ""), ("test", "", "c-1")]
    assert snapshot["trigger"] == ("t-1", "f-1", "cron", "0 2 * * *", "Europe/Warsaw")
    assert snapshot["chain"] == ("k-1", "The line", True)
    assert snapshot["chain_steps"] == [("f-1", "t-1"), ("f-2", "t-2")]


# --- merging into an instance that already has the entities -------------------
def test_import_merges_by_name_and_remaps_references(tmp_path):
    """The target knows everything by name but with OTHER ids — nothing may be
    duplicated, and every reference must land on the local rows."""
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db)

        dst_engine, dst = await _make_db(tmp_path / "dst.sqlite3")
        async with dst() as db:
            db.add_all([
                Project(id="p-9", name="Repo", root_path="/srv/repo"),
                EnvSet(id="e-9", name="Deploy"),
                Agent(id="a-9", slug="builder", name="Builder", engine="claude"),
                CommandDef(id="c-9", name="Run tests", command="echo old"),
                Flow(id="f-9", name="CI", graph={"nodes": [], "edges": []}),
            ])
            await db.commit()
            report = await transfer.apply_import(db, document)
            await db.commit()
            projects = (await db.execute(sa.select(Project))).scalars().all()
            agents = (await db.execute(sa.select(Agent))).scalars().all()
            flows = (await db.execute(sa.select(Flow))).scalars().all()
            triggers = (await db.execute(sa.select(Trigger))).scalars().all()
            snapshot = await _snapshot(dst)
        await src_engine.dispose()
        await dst_engine.dispose()
        return report, snapshot, projects, agents, flows, triggers

    report, snapshot, projects, agents, _flows, triggers = _run(scenario)
    assert report["total"]["created"] == 6                  # machine, group, 2 triggers, chain
    assert report["total"]["updated"] == 5
    assert len(projects) == 1 and len(agents) == 1
    assert snapshot["agent"] == ("a-9", "builder", "Builder", "p-9", "r-1")
    assert snapshot["env_links"] == ["e-9"]                 # the LOCAL set
    assert snapshot["vars"] == {"API_TOKEN": "tok-123", "REGION": "eu"}
    assert snapshot["graph"]["nodes"][0]["agent_id"] == "a-9"
    assert snapshot["graph"]["nodes"][1]["command_id"] == "c-9"
    # the group library travels too — and its nodes point at the local agent/command
    assert snapshot["group_nodes"] == [("build", "a-9", ""), ("test", "", "c-9")]
    assert triggers[0].flow_id == "f-9"


def test_skip_leaves_existing_entities_untouched(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src, agent_name="Builder XL")
        async with src() as db:
            document = await transfer.build_export(db)
        dst_engine, dst = await _make_db(tmp_path / "dst.sqlite3")
        await _seed(dst)                                    # the local twin, name "Builder"
        async with dst() as db:
            skipped = await transfer.apply_import(db, document, on_match="skip")
            await db.commit()
            snapshot = await _snapshot(dst)
            updated = await transfer.apply_import(db, document, on_match="update")
            await db.commit()
            after = await _snapshot(dst)
        await src_engine.dispose()
        await dst_engine.dispose()
        return skipped, snapshot, updated, after

    skipped, snapshot, updated, after = _run(scenario)
    assert skipped["total"] == {"created": 0, "updated": 0, "skipped": 11, "failed": 0}
    assert skipped["sections"]["agents"] == {"created": 0, "updated": 0,
                                             "skipped": 1, "failed": 0, "errors": []}
    assert snapshot["agent"][2] == "Builder"                # the local name stays
    assert updated["sections"]["agents"]["updated"] == 1
    assert after["agent"][2] == "Builder XL"                # the file wins now


def test_a_chain_of_flows_survives_the_move(tmp_path):
    """A `flow_run` trigger names TWO flows — both have to be remapped on import."""
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src_chain.sqlite3")
        async with src() as db:
            db.add_all([Flow(id="f-1", name="First", graph={"nodes": [], "edges": []}),
                        Flow(id="f-2", name="Second", graph={"nodes": [], "edges": []})])
            await db.flush()
            db.add(Trigger(id="t-1", flow_id="f-2", kind="flow_run", name="after First",
                           source_flow_id="f-1", source_outcome="failed",
                           inputs={"task": "carried"}, isolate=True))
            await db.commit()
            document = await transfer.build_export(db)

        dst_engine, dst = await _make_db(tmp_path / "dst_chain.sqlite3")
        async with dst() as db:
            # the same flows by name, with other ids
            db.add_all([Flow(id="f-9", name="First", graph={"nodes": [], "edges": []}),
                        Flow(id="f-8", name="Second", graph={"nodes": [], "edges": []})])
            await db.commit()
            report = await transfer.apply_import(db, document)
            await db.commit()
            trigger = (await db.execute(sa.select(Trigger))).scalars().first()
            flows = {f.name: f.id for f in (await db.execute(sa.select(Flow))).scalars().all()}
            section = report["sections"]["triggers"]
        await src_engine.dispose()
        await dst_engine.dispose()
        return trigger, flows, section

    trigger, flows, section = _run(scenario)
    assert section["failed"] == 0, section
    # the dependent flow AND the watched one land on the local rows
    assert (trigger.flow_id, trigger.source_flow_id) == (flows["Second"], flows["First"])
    assert trigger.source_outcome == "failed"
    assert trigger.inputs == {"task": "carried"}
    assert trigger.isolate is True                  # the worktree choice travels too


# --- secrets without values ----------------------------------------------------
def test_export_without_secrets(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db, include_secrets=False)
        await src_engine.dispose()
        return document

    document = _run(scenario)
    variables = {v["key"]: v for v in document["sections"]["env_sets"][0]["vars"]}
    assert "value" not in variables["API_TOKEN"]
    assert document["options"]["include_secrets"] is False


def test_valueless_secret_keeps_the_local_value(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db, include_secrets=False)
        dst_engine, dst = await _make_db(tmp_path / "dst.sqlite3")
        async with dst() as db:
            await transfer.apply_import(db, document)       # creates the set, no values
            await db.commit()
            created = await _snapshot(dst)
            await transfer.apply_import(db, document)       # merge — values stay
            await db.commit()
            kept = await _snapshot(dst)
        await src_engine.dispose()
        await dst_engine.dispose()
        return created, kept

    created, kept = _run(scenario)
    assert created["vars"] == {"API_TOKEN": "", "REGION": ""}
    # a second pass with values already stored... (none here — seed dst with one)
    assert kept["vars"] == created["vars"]


def test_valueless_secret_merges_onto_a_set_that_has_values(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db, include_secrets=False)
        dst_engine, dst = await _make_db(tmp_path / "dst.sqlite3")
        async with dst() as db:
            db.add(EnvSet(id="e-1", name="Deploy"))          # same id as in the file
            await db.flush()
            db.add(EnvVar(env_set_id="e-1", key="API_TOKEN", is_secret=True,
                          value_enc=encrypt("locally-set"), preview="••••ify"))
            await db.commit()
            await transfer.apply_import(db, document)
            await db.commit()
            snapshot = await _snapshot(dst)
        await src_engine.dispose()
        await dst_engine.dispose()
        return snapshot

    snapshot = _run(scenario)
    assert snapshot["vars"]["API_TOKEN"] == "locally-set"    # not wiped, no value in file
    assert snapshot["vars"]["REGION"] == ""                  # new key, nothing to store


# --- references that dangle ----------------------------------------------------
def test_dangling_reference_becomes_null(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db)
        document["sections"]["agents"][0]["project_id"] = "nowhere"
        document["sections"]["agents"][0]["runner_id"] = "nowhere"
        document["sections"]["agents"][0]["env_set_ids"] = ["nowhere", "e-1"]
        dst_engine, dst = await _make_db(tmp_path / "dst.sqlite3")
        async with dst() as db:
            report = await transfer.apply_import(db, document, only=["env_sets", "agents"])
            await db.commit()
            snapshot = await _snapshot(dst)
        await src_engine.dispose()
        await dst_engine.dispose()
        return report, snapshot

    report, snapshot = _run(scenario)
    assert report["sections"]["agents"]["created"] == 1
    assert snapshot["agent"][3] is None                      # dangling project → NULL
    assert snapshot["agent"][4] is None                      # dangling machine → NULL
    assert snapshot["env_links"] == ["e-1"]                  # the valid one survives


def test_only_restricts_the_export(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db, only=["agents"])
            with pytest.raises(transfer.TransferError, match="unknown section"):
                await transfer.build_export(db, only=["nope"])
        await src_engine.dispose()
        return document

    document = _run(scenario)
    # `agents` is taggable, so its tag assignments travel along with it
    assert list(document["sections"]) == ["agents", "entity_tags"]


# --- failures ------------------------------------------------------------------
def test_unknown_engine_fails_only_that_agent(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db)
        document["sections"]["agents"][0]["engine"] = "plasma"
        dst_engine, dst = await _make_db(tmp_path / "dst.sqlite3")
        async with dst() as db:
            report = await transfer.apply_import(db, document)
            await db.commit()
            agents = (await db.execute(sa.select(Agent))).scalars().all()
        await src_engine.dispose()
        await dst_engine.dispose()
        return report, agents

    report, agents = _run(scenario)
    assert report["sections"]["agents"]["failed"] == 1
    assert "unknown engine: plasma" in report["sections"]["agents"]["errors"][0]
    assert report["sections"]["commands"]["created"] == 1   # the rest still lands
    assert agents == []


def test_rejects_a_foreign_document(tmp_path):
    async def scenario():
        dst_engine, dst = await _make_db(tmp_path / "dst.sqlite3")
        async with dst() as db:
            with pytest.raises(transfer.TransferError, match="not a transfer file"):
                await transfer.apply_import(db, {"sections": {"agents": []}})
            with pytest.raises(transfer.TransferError, match="newer version"):
                await transfer.apply_import(db, {"format": transfer.FORMAT,
                                                 "version": 99, "sections": {}})
            with pytest.raises(transfer.TransferError, match="on_match"):
                await transfer.apply_import(db, {"format": transfer.FORMAT,
                                                 "version": 1, "sections": {}},
                                            on_match="whatever")
        await dst_engine.dispose()

    _run(scenario)


def test_trigger_without_its_flow_fails(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db)
        document["sections"]["triggers"][0]["flow_id"] = "nowhere"
        dst_engine, dst = await _make_db(tmp_path / "dst.sqlite3")
        async with dst() as db:
            report = await transfer.apply_import(db, document)
        await src_engine.dispose()
        await dst_engine.dispose()
        return report

    report = _run(scenario)
    assert report["sections"]["triggers"]["failed"] == 1
    assert "the flow this trigger belongs to is missing" in \
        report["sections"]["triggers"]["errors"][0]


def test_taken_slug_gets_a_fresh_one(tmp_path):
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src.sqlite3")
        await _seed(src)
        async with src() as db:
            document = await transfer.build_export(db)
        document["sections"]["agents"][0]["slug"] = ""       # derive it from the name
        dst_engine, dst = await _make_db(tmp_path / "dst.sqlite3")
        async with dst() as db:
            db.add(Agent(id="a-9", slug="builder", name="Other builder", engine="claude"))
            await db.commit()
            report = await transfer.apply_import(db, document, only=["agents"])
            await db.commit()
            slugs = [a.slug for a in (await db.execute(sa.select(Agent))).scalars().all()]
        await src_engine.dispose()
        await dst_engine.dispose()
        return report, slugs

    report, slugs = _run(scenario)
    assert report["sections"]["agents"]["created"] == 1
    assert sorted(slugs) == ["builder", "builder-1"]         # no clobbering, no crash


def test_providers_prompts_and_settings_round_trip(tmp_path):
    """The three newer sections: a provider (key only with secrets on), two
    same-named prompts in different scopes, and the Settings key/values —
    exported, imported into a fresh instance, and re-imported secret-less
    (the local API key survives, settings take the file's values)."""
    async def scenario():
        src_engine, src = await _make_db(tmp_path / "src-providers.sqlite3")
        async with src() as db:
            db.add(Project(id="p-9", name="P9", root_path="/tmp"))
            await db.flush()   # the project prompt below points at it
            db.add(ModelProvider(id="mp-1", name="Ollama", kind="ollama",
                                 base_url="http://h:11434", api_key="secret-key",
                                 default_model="qwen2.5:7b", timeout_s=45.0))
            db.add(ChatPrompt(id="cp-1", name="Recipe", description="g",
                              body="global body", position=1, project_id=None))
            db.add(ChatPrompt(id="cp-2", name="Recipe", description="p",
                              body="project body", position=2, project_id="p-9"))
            db.add(AppSetting(key="concurrency", value={"max_agents": 7}))
            db.add(AppSetting(key="model_providers", value={"timeout_s": 90.0}))
            await db.commit()
            with_secrets = await transfer.build_export(db)
            without = await transfer.build_export(db, include_secrets=False)
            counts = await transfer.section_counts(db)
        dst_engine, dst = await _make_db(tmp_path / "dst-providers.sqlite3")
        async with dst() as db:
            report = await transfer.apply_import(db, with_secrets)
            await db.commit()
            provider = await db.get(ModelProvider, "mp-1")
            prompts = (await db.execute(
                sa.select(ChatPrompt).order_by(ChatPrompt.position))).scalars().all()
            snapshot = {
                "provider": (provider.name, provider.kind, provider.base_url,
                             provider.api_key, provider.default_model,
                             provider.timeout_s),
                "prompts": [(p.body, p.project_id) for p in prompts],
                "settings": {row.key: row.value for row in (await db.execute(
                    sa.select(AppSetting))).scalars().all()},
            }
            provider.api_key = encrypt("local-key")
            await db.execute(sa.update(AppSetting)
                             .where(AppSetting.key == "concurrency")
                             .values(value={"max_agents": 3}))
            await db.commit()

            report2 = await transfer.apply_import(db, without)
            await db.commit()
            snapshot["key_after_secretless"] = (await db.get(
                ModelProvider, "mp-1")).api_key
            snapshot["concurrency_after"] = (await db.get(
                AppSetting, "concurrency")).value
        await src_engine.dispose()
        await dst_engine.dispose()
        return with_secrets, without, counts, report, report2, snapshot

    with_secrets, without, counts, report, report2, snap = _run(scenario)
    assert with_secrets["sections"]["model_providers"][0]["api_key"] == "secret-key"
    assert without["sections"]["model_providers"][0]["api_key"] == ""
    assert (counts["model_providers"], counts["chat_prompts"],
            counts["settings"]) == (1, 2, 2)
    assert report["sections"]["model_providers"] == {
        "created": 1, "updated": 0, "skipped": 0, "failed": 0, "errors": []}
    assert report["sections"]["chat_prompts"]["created"] == 2
    assert report["sections"]["settings"]["created"] == 2
    assert snap["provider"][:3] == ("Ollama", "ollama", "http://h:11434")
    assert decrypt(snap["provider"][3]) == "secret-key"   # sealed, not plaintext
    assert snap["provider"][4:] == ("qwen2.5:7b", 45.0)
    assert snap["prompts"] == [("global body", None), ("project body", "p-9")]
    assert snap["settings"] == {"concurrency": {"max_agents": 7},
                                "model_providers": {"timeout_s": 90.0}}
    assert report2["sections"]["model_providers"]["updated"] == 1
    assert decrypt(snap["key_after_secretless"]) == "local-key"  # never wiped by a key-less file
    assert snap["concurrency_after"] == {"max_agents": 7}  # settings take the file's values
