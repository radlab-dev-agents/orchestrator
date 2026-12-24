"""Copilot: settings round-trip, kind templates through a fake provider
stream, structured-result parsing, and the catalog-aware draft prompt."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db as db_mod
from app.api.routes import copilot as copilot_routes
from app.api.routes.schemas import CopilotCompleteIn, CopilotSettingsIn
from app.models import Agent, ModelProvider
from app.services import copilot as copilot_svc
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


def test_copilot_settings_round_trip(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        settings = await copilot_routes.get_copilot_settings()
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

        saved = await copilot_routes.save_copilot_settings(CopilotSettingsIn(
            provider_id=pid, model="llama3.1", system_prompt="Be terse",
            effort="high", auto_titles=False))
        assert saved["provider_id"] == pid
        assert saved["model"] == "llama3.1"
        assert saved["effort"] == "high"
        assert saved["auto_titles"] is False
        assert saved["explain_errors"] is True        # untouched flag stays on
        assert saved["rewrite"] is True               # new keys default on

        with pytest.raises(HTTPException) as err:
            await copilot_routes.save_copilot_settings(CopilotSettingsIn(
                provider_id="no-such-provider", model="x"))
        assert err.value.status_code == 404

        with pytest.raises(HTTPException) as err:
            await copilot_routes.save_copilot_settings(CopilotSettingsIn(
                provider_id=pid, model="x", effort="ludicrous"))
        assert err.value.status_code == 422
        return None

    run_app(monkeypatch, scenario)


def test_copilot_complete_uses_the_kind_template(app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(copilot_svc, "stream_chat_events",
                        _fake_stream(captured, ["Rewritten ", "text."]))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
        await copilot_routes.save_copilot_settings(CopilotSettingsIn(
            provider_id=pid, model="llama3.1", effort="medium",
            system_prompt="Extra style rule"))
        async with db_mod.session_scope() as db:
            text = await copilot_svc.complete_text(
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


def test_copilot_without_configuration_answers_409(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        with pytest.raises(HTTPException) as err:
            await copilot_routes.copilot_complete(CopilotCompleteIn(
                kind="title", prompt="hi", answer="hello"))
        assert err.value.status_code == 409
        return None

    run_app(monkeypatch, scenario)


def test_copilot_error_help_is_split_into_explanation_and_fix(
        app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(copilot_svc, "stream_chat_events", _fake_stream(
        captured, ["EXPLANATION:\nThe file was missing.\n"
                   "FIXED_PROMPT:\nCheck the file exists, then fix it."]))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
        await copilot_routes.save_copilot_settings(CopilotSettingsIn(
            provider_id=pid, model="m"))
        result = await copilot_routes.copilot_complete(CopilotCompleteIn(
            kind="error_help", prompt="fix it", answer="",
            error="FileNotFoundError: x.py"))
        assert result["explanation"] == "The file was missing."
        assert result["fixed_prompt"] == "Check the file exists, then fix it."
        assert "FileNotFoundError" in captured[-1]["messages"][1]["content"]
        return None

    run_app(monkeypatch, scenario)


def test_copilot_draft_prompt_carries_the_catalog(app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(copilot_svc, "stream_chat_events",
                        _fake_stream(captured, ['{"name": "Audit"}']))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
            db.add(Agent(name="SecAgent", slug="sec1", engine="demo"))
            await db.flush()
        await copilot_routes.save_copilot_settings(CopilotSettingsIn(
            provider_id=pid, model="m"))
        async with db_mod.session_scope() as db:
            text = await copilot_svc.complete_text(
                db, "draft_flow", {"goal": "audit the repo", "scope": "global"})
        assert text == '{"name": "Audit"}'
        system = captured[-1]["messages"][0]["content"]
        user = captured[-1]["messages"][1]["content"]
        assert "agent_key" in system
        assert "SecAgent" in user
        assert "audit the repo" in user
        return None

    run_app(monkeypatch, scenario)
def test_copilot_description_kind_writes_a_flow_description(
        app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(copilot_svc, "stream_chat_events", _fake_stream(
        captured, ["Scans the target's ports and writes a report."]))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
        await copilot_routes.save_copilot_settings(CopilotSettingsIn(
            provider_id=pid, model="m"))
        result = await copilot_routes.copilot_complete(CopilotCompleteIn(
            kind="description", text="Port audit\nScan ports → Report"))
        assert result["description"] == (
            "Scans the target's ports and writes a report.")
        assert "2-4 sentences" in captured[-1]["messages"][0]["content"]
        assert captured[-1]["messages"][1] == {
            "role": "user", "content": "Port audit\nScan ports → Report"}
        return None

    run_app(monkeypatch, scenario)
def test_copilot_add_step_returns_the_parsed_step(app_env, monkeypatch):
    captured = []
    monkeypatch.setattr(copilot_svc, "stream_chat_events", _fake_stream(
        captured, ['{"kind": "script", "label": "Scan ports", '
                   '"command_key": null, "agent_key": null, "prompt": "", '
                   '"definition": {"type": "command", "name": "Scan ports", '
                   '"command": "nmap target"}}']))

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            pid = await _make_provider(db)
        await copilot_routes.save_copilot_settings(CopilotSettingsIn(
            provider_id=pid, model="m"))
        result = await copilot_routes.copilot_complete(CopilotCompleteIn(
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
