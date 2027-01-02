"""Helper: settings round-trip, kind templates through a fake provider
stream, structured-result parsing, and the catalog-aware draft prompt."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from datetime import UTC

from app import db as db_mod
from app.api.routes import helper as helper_routes
from app.api.routes.schemas import HelperApplyStepIn, HelperCompleteIn, HelperSettingsIn
from app.models import (Agent, AgentEnvSet, AppSetting, CommandDef, EnvSet,
                        Flow, ModelProvider, Runner, SharedMap)
from app.services import helper as helper_svc
from app_harness import app_env_fixture, run_app  # noqa: F401


def _fake_stream(captured, replies):
    async def fake(provider, model, messages, effort=""):
        captured.append({"provider": provider, "model": model,
                         "messages": messages, "effort": effort})
        for text in replies:
            yield {"type": "delta", "text": text}

    return fake


async def _make_provider(db, name="Ollama"):
    provider = ModelProvider(name=name, kind="ollama",
                             base_url="http://h:11434")
    db.add(provider)
    await db.flush()
    return provider.id


def test_helper_settings_round_trip(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        settings = await helper_routes.get_helper_settings()
        assert settings["provider_id"] is None
        assert settings["model"] == ""
        assert settings["auto_titles"] is True        # automations default on
        assert settings["explain_errors"] is True
        assert settings["suggest_next"] is True
        # every per-feature toggle defaults on too
        for key in ("rewrite", "expand", "translate", "explain", "tasks",
                    "summarize", "draft_flow", "add_step", "node_prompt",
                    "node_review", "names", "description"):
            assert settings[key] is True, key

        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)

        saved = await helper_routes.save_helper_settings(HelperSettingsIn(
            provider_id=pid, model="llama3.1", system_prompt="Be terse",
            effort="high", auto_titles=False))
        assert saved["provider_id"] == pid
        assert saved["model"] == "llama3.1"
        assert saved["effort"] == "high"
        assert saved["auto_titles"] is False
        assert saved["explain_errors"] is True        # untouched flag stays on
        assert saved["rewrite"] is True               # new keys default on

        with pytest.raises(HTTPException) as err:
            await helper_routes.save_helper_settings(HelperSettingsIn(
                provider_id="no-such-provider", model="x"))
        assert err.value.status_code == 404

        with pytest.raises(HTTPException) as err:
            await helper_routes.save_helper_settings(HelperSettingsIn(
                provider_id=pid, model="x", effort="ludicrous"))
        assert err.value.status_code == 422
        return None

    run_app(monkeypatch, scenario)


def test_helper_settings_migrate_from_legacy_key(app_env, monkeypatch):
    """Settings saved before the helper rename live under the legacy key:
    they are read from there, and the next save moves them to `helper`."""
    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
            db.add(AppSetting(key=helper_svc.LEGACY_KEY, value={
                "provider_id": pid, "model": "old-model", "explain": False}))
            await db.flush()

        settings = await helper_routes.get_helper_settings()
        assert settings["provider_id"] == pid
        assert settings["model"] == "old-model"
        assert settings["explain"] is False

        await helper_routes.save_helper_settings(HelperSettingsIn(
            provider_id=pid, model="new-model"))
        async with db_mod.session_scope() as db:
            assert await db.get(AppSetting, helper_svc.LEGACY_KEY) is None
            assert (await db.get(AppSetting, helper_svc.KEY)).value["model"] == "new-model"
        return None

    run_app(monkeypatch, scenario)


def test_helper_complete_uses_the_kind_template(app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(helper_svc, "stream_chat_events",
                        _fake_stream(captured, ["Rewritten ", "text."]))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
        await helper_routes.save_helper_settings(HelperSettingsIn(
            provider_id=pid, model="llama3.1", effort="medium",
            system_prompt="Extra style rule"))
        async with db_mod.session_scope() as db:
            text = await helper_svc.complete_text(
                db, "rewrite", {"text": "fix bug"})
        assert text == "Rewritten text."
        call = captured[-1]
        assert call["model"] == "llama3.1"
        assert call["effort"] == "medium"
        system = call["messages"][0]["content"]
        assert "Extra style rule" in system
        assert "Rewrite the user's instruction" in system
        assert call["messages"][1] == {"role": "user", "content": "fix bug"}
        return None

    run_app(monkeypatch, scenario)


def test_helper_without_configuration_answers_409(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        with pytest.raises(HTTPException) as err:
            await helper_routes.helper_complete(HelperCompleteIn(
                kind="title", prompt="hi", answer="hello"))
        assert err.value.status_code == 409
        return None

    run_app(monkeypatch, scenario)


def test_helper_error_help_is_split_into_explanation_and_fix(
        app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(helper_svc, "stream_chat_events", _fake_stream(
        captured, ["EXPLANATION:\nThe file was missing.\n"
                   "FIXED_PROMPT:\nCheck the file exists, then fix it."]))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
        await helper_routes.save_helper_settings(HelperSettingsIn(
            provider_id=pid, model="m"))
        result = await helper_routes.helper_complete(HelperCompleteIn(
            kind="error_help", prompt="fix it", answer="",
            error="FileNotFoundError: x.py"))
        assert result["explanation"] == "The file was missing."
        assert result["fixed_prompt"] == "Check the file exists, then fix it."
        assert "FileNotFoundError" in captured[-1]["messages"][1]["content"]
        return None

    run_app(monkeypatch, scenario)


def test_helper_draft_prompt_carries_the_catalog(app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(helper_svc, "stream_chat_events",
                        _fake_stream(captured, ['{"name": "Audit"}']))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
            db.add(Agent(name="SecAgent", slug="sec1", engine="demo"))
            await db.flush()
        await helper_routes.save_helper_settings(HelperSettingsIn(
            provider_id=pid, model="m"))
        async with db_mod.session_scope() as db:
            text = await helper_svc.complete_text(
                db, "draft_flow", {"goal": "audit the repo", "scope": "global"})
        assert text == '{"name": "Audit"}'
        system = captured[-1]["messages"][0]["content"]
        user = captured[-1]["messages"][1]["content"]
        assert "agent_key" in system
        assert "SecAgent" in user
        assert "audit the repo" in user
        return None

    run_app(monkeypatch, scenario)


def test_helper_draft_prompt_carries_enriched_catalog(app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(helper_svc, "stream_chat_events",
                        _fake_stream(captured, ['{"name": "Audit"}']))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
            db.add(Agent(name="SecAgent", slug="sec1", engine="demo",
                         description="Audits repos for leaked secrets",
                         capabilities={"ingest": {"folder": ""}}))
            db.add(CommandDef(name="Port scan", description="Scans TCP ports",
                              command="nmap -sV target", timeout_s=60))
            db.add(Flow(name="Per item", description="Handles one file",
                        graph={"nodes": [], "edges": []}))
            db.add(SharedMap(key="files", path="maps/files.md",
                             entries={"STATUS": "status.md"}))
            db.add(EnvSet(name="CI tokens", description=""))
            await db.flush()
        await helper_routes.save_helper_settings(HelperSettingsIn(
            provider_id=pid, model="m"))
        async with db_mod.session_scope() as db:
            await helper_svc.complete_text(
                db, "draft_flow", {"goal": "audit the repo", "scope": "global"})
        user = captured[-1]["messages"][1]["content"]
        # Full entries, not id+name: descriptions and capabilities let the
        # model pick by fit, and definitions can name real runners/maps/env.
        assert "Audits repos for leaked secrets" in user
        assert "ingest" in user
        assert "Scans TCP ports" in user and "nmap -sV target" in user
        assert "Handles one file" in user
        assert "files" in user and "STATUS" in user
        assert "CI tokens" in user
        return None

    run_app(monkeypatch, scenario)


def test_helper_draft_prompt_has_schema_fewshots_and_full_definitions():
    system = helper_svc.INSTRUCTIONS["draft_flow"]
    # The single-source schema from flow_draft, not a hand-written sketch.
    assert '"$schema"' in system
    assert '"definitions"' in system and '"join"' in system
    assert '"rivals"' in system and '"isolate"' in system
    # Few-shot examples, shape-only, from the chat draft contract.
    assert "Few-shot" in system and "Example: decision-gate" in system
    # definitions.agents aligned with DraftAgentIn, not {key,name,engine}.
    for field in ("system_prompt", "skill_prompt", "concurrency_limit",
                  "max_budget_usd", "engine_opts", "env_set_ids", "env_sets",
                  "capabilities", "map_keys", "runner_id"):
        assert field in system, field
    for field in ("timeout_s", "runner_id"):
        assert field in system, field
    assert "DraftMapIn" in system and '"entries"' in system


def test_parse_result_draft_flow_returns_a_structured_draft():
    draft = {"name": "Audit", "nodes": [
        {"key": "scan", "kind": "agent", "label": "Scan target",
         "agent_id": "a-1", "prompt": "Scan it."}], "edges": []}
    fenced = "Here you go:\n```json\n" + __import__("json").dumps(draft) + "\n```"
    result = helper_svc.parse_result("draft_flow", fenced)
    assert result["draft"] == draft
    assert result["text"] == fenced
    # Not draft-shaped (or not JSON at all) → draft None, text preserved,
    # so the caller can offer one repair instead of saving a non-draft.
    assert helper_svc.parse_result("draft_flow", "not json")["draft"] is None
    assert helper_svc.parse_result(
        "draft_flow", '{"name": "Audit"}')["draft"] is None
    assert helper_svc.parse_result("draft_flow", "prose only")["text"] == "prose only"


def test_helper_complete_draft_flow_returns_the_parsed_draft(
        app_env, monkeypatch):
    captured = []
    draft = {"name": "Audit", "nodes": [
        {"key": "scan", "kind": "agent", "label": "Scan target",
         "agent_id": "a-1", "prompt": "Scan it."}], "edges": []}
    monkeypatch.setattr(helper_svc, "stream_chat_events",
                        _fake_stream(captured, [__import__("json").dumps(draft)]))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
        await helper_routes.save_helper_settings(HelperSettingsIn(
            provider_id=pid, model="m"))
        result = await helper_routes.helper_complete(HelperCompleteIn(
            kind="draft_flow", goal="audit the repo", scope="global"))
        assert result["draft"]["name"] == "Audit"
        assert result["draft"]["nodes"][0]["key"] == "scan"
        return None

    run_app(monkeypatch, scenario)


def test_helper_draft_repair_prompt_carries_problems_and_previous_draft(
        app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(helper_svc, "stream_chat_events",
                        _fake_stream(captured, ['{"name": "Fixed"}']))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
        await helper_routes.save_helper_settings(HelperSettingsIn(
            provider_id=pid, model="m"))
        previous = {"name": "Broken", "nodes": [
            {"key": "scan", "kind": "agent", "label": "Scan"}]}
        async with db_mod.session_scope() as db:
            await helper_svc.complete_text(db, "draft_flow", {
                "goal": "audit the repo", "scope": "global",
                "repair_problems": ["node 'scan': empty prompt template"],
                "previous_draft": previous})
        user = captured[-1]["messages"][1]["content"]
        assert "Repair" in user
        assert "empty prompt template" in user
        assert '"name": "Broken"' in user or '"name":"Broken"' in user
        assert "COMPLETE corrected draft" in user
        return None

    run_app(monkeypatch, scenario)


def test_helper_description_kind_writes_a_flow_description(
        app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(helper_svc, "stream_chat_events", _fake_stream(
        captured, ["Scans the target's ports and writes a report."]))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
        await helper_routes.save_helper_settings(HelperSettingsIn(
            provider_id=pid, model="m"))
        result = await helper_routes.helper_complete(HelperCompleteIn(
            kind="description", text="Port audit\nScan ports → Report"))
        assert result["description"] == (
            "Scans the target's ports and writes a report.")
        assert "2-4 sentences" in captured[-1]["messages"][0]["content"]
        assert captured[-1]["messages"][1] == {
            "role": "user", "content": "Port audit\nScan ports → Report"}
        return None

    run_app(monkeypatch, scenario)
def test_helper_add_step_returns_the_parsed_step(app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(helper_svc, "stream_chat_events", _fake_stream(
        captured, ['{"kind": "script", "label": "Scan ports", '
                   '"command_key": null, "agent_key": null, "prompt": "", '
                   '"definition": {"type": "command", "name": "Scan ports", '
                   '"command": "nmap target"}}']))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
        await helper_routes.save_helper_settings(HelperSettingsIn(
            provider_id=pid, model="m"))
        result = await helper_routes.helper_complete(HelperCompleteIn(
            kind="add_step", text="scan the target ports",
            scope="global",
            nodes=[{"key": "a1", "kind": "agent", "label": "Probe"}]))
        assert result["step"]["kind"] == "script"
        assert result["step"]["definition"]["command"] == "nmap target"
        user = captured[-1]["messages"][1]["content"]
        assert "scan the target ports" in user
        assert "Probe" in user
        system = captured[-1]["messages"][0]["content"]
        assert "add ONE step" in system
        return None

    run_app(monkeypatch, scenario)


def test_normalize_step_aliases_and_decision_hygiene():
    script = helper_svc.normalize_step_proposal(
        {"kind": "command", "label": "Scan ports",
         "definition": {"type": "command", "name": "Scan ports",
                        "command": "nmap target"}})
    assert script["kind"] == "script"
    assert script["mode"] == "new_definition"
    assert script["definition"]["command"] == "nmap target"

    decision = helper_svc.normalize_step_proposal(
        {"kind": "warunek", "cases": [
            {"label": "default", "when": "nodes.scan.output.critical > 0"},
            {"label": "default", "when": "nodes.ghost.output.x == 1"}]},
        nodes=[{"key": "scan", "kind": "agent", "label": "Scan"}])
    assert decision["kind"] == "decision"
    assert [c["label"] for c in decision["cases"]] == ["default_case",
                                                       "default_case_2"]
    assert any("unknown node 'ghost'" in w for w in decision["warnings"])

    note = helper_svc.normalize_step_proposal(
        {"kind": "notatka", "note": "tymczasowe, bo #123"})
    assert note["kind"] == "note" and note["note"] == "tymczasowe, bo #123"


def test_normalize_step_resolves_names_to_ids_with_scope_precedence():
    catalog = {"agents": [
        {"id": "global-1", "name": "Tester", "project_id": None},
        {"id": "proj-1", "name": "Tester", "project_id": "p1"}]}
    step = helper_svc.normalize_step_proposal(
        {"kind": "agent", "agent_key": "tester", "prompt": "run tests"},
        catalog=catalog, project_id="p1")
    assert step["agent_id"] == "proj-1"          # project member wins
    assert step["mode"] == "existing"

    missing = helper_svc.normalize_step_proposal(
        {"kind": "agent", "agent_key": "Nope", "prompt": "x"},
        catalog=catalog)
    assert missing["agent_id"] is None           # never silently agents[0]
    assert missing["warnings"]


def test_helper_add_step_prompt_carries_catalog_ids_and_context(
        app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(helper_svc, "stream_chat_events",
                        _fake_stream(captured, ['{"kind": "note"}']))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
            agent = Agent(name="SecAgent", slug="sec1", engine="demo")
            db.add(agent)
            db.add(Flow(name="Deploy", description="ship it",
                        graph={"nodes": [], "edges": []}))
            await db.flush()
            agent_id = agent.id
        await helper_routes.save_helper_settings(
            HelperSettingsIn(provider_id=pid, model="m"))
        async with db_mod.session_scope() as db:
            await helper_svc.complete_text(db, "add_step", {
                "text": "warunek po skanie", "scope": "global",
                "kind_hint": "decision", "preference": "existing",
                "current_flow_id": "flow-1",
                "flow": {"name": "Audit", "description": "d",
                         "inputs": ["target"]},
                "nodes": [{"key": "scan", "kind": "agent", "label": "Scan",
                           "agent_id": agent_id, "prompt": "scan it"}],
                "edges": [{"from": "scan", "to": "report",
                           "condition": "on_success"}],
                "insertion": {"type": "on_edge", "from": "scan",
                              "to": "report"}})
        user = captured[-1]["messages"][1]["content"]
        system = captured[-1]["messages"][0]["content"]
        assert '"kind_hint": "decision"' in user
        assert '"type": "on_edge"' in user and '"from": "scan"' in user
        assert "Deploy" in user and agent_id in user   # flows + agent IDs
        assert "target" in user                        # flow inputs context
        assert "decision" in system and "approval" in system
        return None

    run_app(monkeypatch, scenario)


def test_helper_complete_add_step_resolves_agent_name_to_id(
        app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(helper_svc, "stream_chat_events", _fake_stream(
        captured, ['{"kind": "agent", "agent_key": "SecAgent", '
                   '"prompt": "audit deeply"}']))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
            agent = Agent(name="SecAgent", slug="sec1", engine="demo")
            db.add(agent)
            await db.flush()
            agent_id = agent.id
        await helper_routes.save_helper_settings(
            HelperSettingsIn(provider_id=pid, model="m"))
        result = await helper_routes.helper_complete(HelperCompleteIn(
            kind="add_step", text="audyt bezpieczeństwa", scope="global"))
        assert result["step"]["kind"] == "agent"
        assert result["step"]["agent_id"] == agent_id
        assert result["step"]["prompt"] == "audit deeply"
        return None

    run_app(monkeypatch, scenario)


def test_helper_apply_creates_then_reuses_a_specialized_agent(
        app_env, monkeypatch):
    step = {
        "kind": "agent", "label": "Audyt bezpieczeństwa",
        "mode": "new_definition",
        "definition": {"type": "agent", "name": "Security Auditor",
                       "description": "Audits repos for leaked secrets",
                       "engine": "claude",
                       "system_prompt": "You are a security auditor. "
                                        "Report findings with evidence.",
                       "max_turns": 0},
        "prompt": "Audit {{ inputs.repo_path }} for leaked secrets. "
                  "Done when every finding cites a file.",
    }

    async def scenario(queue, supervisor):
        first = await helper_routes.helper_apply_step(
            HelperApplyStepIn(step=dict(step), scope="global"))
        assert first["created"] is True and first["reused"] is False
        assert first["agent"]["name"] == "Security Auditor"
        assert first["agent"]["engine"] == "claude"
        assert first["agent"]["max_turns"] == 0              # no limit, not the default 40
        assert first["step"]["agent_id"] == first["agent"]["id"]

        second = await helper_routes.helper_apply_step(
            HelperApplyStepIn(step=dict(step), scope="global"))
        assert second["created"] is False and second["reused"] is True
        assert second["step"]["agent_id"] == first["agent"]["id"]

        async with db_mod.session_scope() as db:
            import sqlalchemy as sa
            rows = (await db.execute(sa.select(Agent).where(
                Agent.name == "Security Auditor"))).scalars().all()
            assert len(rows) == 1
        return None

    run_app(monkeypatch, scenario)


def test_helper_apply_command_reuse_and_missing_subflow_rejected(
        app_env, monkeypatch):
    async def scenario(queue, supervisor):
        cmd_step = {"kind": "script", "label": "Ports", "mode": "new_definition",
                    "definition": {"type": "command", "name": "Port scan",
                                   "command": "nmap target", "timeout_s": 60}}
        first = await helper_routes.helper_apply_step(
            HelperApplyStepIn(step=dict(cmd_step), scope="global"))
        assert first["created"] is True
        assert first["command"]["command"] == "nmap target"
        second = await helper_routes.helper_apply_step(
            HelperApplyStepIn(step=dict(cmd_step), scope="global"))
        assert second["reused"] is True
        assert second["step"]["command_id"] == first["command"]["id"]

        with pytest.raises(HTTPException) as err:
            await helper_routes.helper_apply_step(HelperApplyStepIn(
                step={"kind": "subflow", "label": "Nope",
                      "flow_id": "no-such-flow"}, scope="global"))
        assert err.value.status_code == 400

        decided = await helper_routes.helper_apply_step(HelperApplyStepIn(
            step={"kind": "decision", "label": "Gate", "cases": [
                {"label": "on_success", "when": "nodes.a.output.x > 0"}]},
            scope="global"))
        assert decided["step"]["cases"][0]["label"] == "on_success_case"
        return None

    run_app(monkeypatch, scenario)


def test_helper_apply_agent_with_existing_map_and_env_set(
        app_env, monkeypatch):
    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            env = EnvSet(name="CI tokens", description="")
            db.add(env)
            db.add(SharedMap(
                key="files", path="maps/files.md",
                entries={"STATUS": "status.md"},
                file_ref={"batch": "att-test", "path": "maps/files.md"}))
            await db.flush()
            env_id = env.id
        result = await helper_routes.helper_apply_step(HelperApplyStepIn(
            step={"kind": "agent", "label": "Mapper", "mode": "new_definition",
                  "definition": {"type": "agent", "name": "Map Keeper",
                                 "engine": "claude",
                                 "system_prompt": "Keep file names consistent.",
                                 "map_keys": ["files"],
                                 "env_set_ids": [env_id]},
                  "prompt": "Write the status file."},
            scope="global"))
        assert result["created"] is True
        agent = result["agent"]
        assert 'Shared map "files"' in agent["skill_prompt"]
        assert agent["files"] and agent["files"][0]["path"] == "maps/files.md"
        assert agent["capabilities"].get("ingest") == {"folder": ""}
        async with db_mod.session_scope() as db:
            import sqlalchemy as sa
            links = (await db.execute(sa.select(AgentEnvSet).where(
                AgentEnvSet.agent_id == agent["id"]))).scalars().all()
            assert [link.env_set_id for link in links] == [env_id]
        return None

    run_app(monkeypatch, scenario)


def test_normalize_step_never_keeps_a_revoked_or_unknown_runner():
    catalog = {"engines": ["claude"], "runners": [
        {"id": "on-1", "name": "Build", "status": "online"},
        {"id": "off-1", "name": "Old", "status": "offline"},
        {"id": "rev-1", "name": "Gone", "status": "revoked"}]}

    def agent_with(runner_id):
        return helper_svc.normalize_step_proposal(
            {"kind": "agent", "label": "X", "prompt": "do it",
             "definition": {"type": "agent", "name": "X", "engine": "claude",
                            "system_prompt": "role", "runner_id": runner_id}},
            catalog=catalog)

    revoked = agent_with("rev-1")
    assert revoked["definition"]["runner_id"] is None
    assert any("revoked" in w for w in revoked["warnings"])

    unknown = agent_with("Ghost")
    assert unknown["definition"]["runner_id"] is None
    assert any("not an available machine" in w for w in unknown["warnings"])

    offline = agent_with("off-1")
    assert offline["definition"]["runner_id"] == "off-1"
    assert any("offline" in w for w in offline["warnings"])

    by_name = agent_with("Build")
    assert by_name["definition"]["runner_id"] == "on-1"

    dead_catalog = {"engines": ["claude"], "runners": catalog["runners"],
                    "agents": [{"id": "a-dead", "name": "Dead Tester",
                                "runner_id": "rev-1", "project_id": None}]}
    dead_agent = helper_svc.normalize_step_proposal(
        {"kind": "agent", "label": "T", "agent_key": "Dead Tester",
         "prompt": "test"}, catalog=dead_catalog)
    assert dead_agent["agent_id"] == "a-dead"      # pick kept, preview warns
    assert any("revoked or unavailable" in w for w in dead_agent["warnings"])

    command = helper_svc.normalize_step_proposal(
        {"kind": "script", "label": "Scan",
         "definition": {"type": "command", "name": "Scan",
                        "command": "nmap x", "runner_id": "rev-1"}},
        catalog=catalog)
    assert command["definition"]["runner_id"] is None


def test_catalog_never_offers_a_revoked_runner(app_env, monkeypatch):
    from datetime import datetime

    captured = []
    monkeypatch.setattr(helper_svc, "stream_chat_events",
                        _fake_stream(captured, ['{"kind": "note"}']))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
            dead = Runner(name="Deadbox", secret_hash="revoked:test", status="revoked",
                          revoked_at=datetime.now(UTC))
            db.add(dead)
            db.add(Runner(name="Buildbox", secret_hash="test", status="online"))
            await db.flush()
            dead_id = dead.id
            cat = await helper_svc.flow_draft.catalog(db, scope="global")
        names = [r["name"] for r in cat["runners"]]
        assert names == ["Buildbox"]          # revoked never reaches a model
        assert cat["runners"][0]["status"] in ("online", "offline")
        await helper_routes.save_helper_settings(
            HelperSettingsIn(provider_id=pid, model="m"))
        async with db_mod.session_scope() as db:
            await helper_svc.complete_text(
                db, "add_step", {"text": "note hi", "scope": "global"})
        user = captured[-1]["messages"][1]["content"]
        system = captured[-1]["messages"][0]["content"]
        assert "Deadbox" not in user and dead_id not in user
        assert "Buildbox" in user
        assert "revoked machines" in system
        section = helper_svc.flow_draft.catalog_section(cat)
        assert "Deadbox" not in section and "revoked machines are never" in section
        return None

    run_app(monkeypatch, scenario)


def test_helper_apply_never_assigns_a_revoked_runner(app_env, monkeypatch):
    from datetime import datetime

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            dead = Runner(name="Deadbox", secret_hash="revoked:test", status="revoked",
                          revoked_at=datetime.now(UTC))
            idle = Runner(name="Idlebox", secret_hash="test", status="offline")
            db.add_all([dead, idle])
            await db.flush()
            dead_id, idle_id = dead.id, idle.id

        agent = await helper_routes.helper_apply_step(HelperApplyStepIn(
            step={"kind": "agent", "label": "A", "mode": "new_definition",
                  "definition": {"type": "agent", "name": "Local Agent",
                                 "engine": "claude", "system_prompt": "role",
                                 "runner_id": dead_id},
                  "prompt": "work"},
            scope="global"))
        assert agent["created"] is True
        assert agent["agent"]["runner_id"] is None
        assert any("revoked" in w for w in agent["warnings"])

        command = await helper_routes.helper_apply_step(HelperApplyStepIn(
            step={"kind": "script", "label": "C", "mode": "new_definition",
                  "definition": {"type": "command", "name": "Local Cmd",
                                 "command": "true", "runner_id": dead_id}},
            scope="global"))
        assert command["command"]["runner_id"] is None

        offline = await helper_routes.helper_apply_step(HelperApplyStepIn(
            step={"kind": "agent", "label": "B", "mode": "new_definition",
                  "definition": {"type": "agent", "name": "Idle Agent",
                                 "engine": "claude", "system_prompt": "role",
                                 "runner_id": idle_id},
                  "prompt": "work"},
            scope="global"))
        assert offline["agent"]["runner_id"] == idle_id
        assert any("offline" in w for w in offline["warnings"])
        return None

    run_app(monkeypatch, scenario)
