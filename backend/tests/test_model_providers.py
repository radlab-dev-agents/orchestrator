"""Model providers + provider chats: CRUD with the api_key patch semantics,
host-side model fetching (faked HTTP), the connection test for unsaved form
values, streamed replies persisted as SSE, bulk delete, and the
Global/project scope of provider chats."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_mod
from app.api.routes import model_providers as mp_routes
from app.api.routes import projects as projects_routes
from app.api.routes import provider_chats as pc_routes
from app.api.routes import system as system_routes
from app.api.routes.schemas import (
    ActivateVariantIn,
    BulkDeleteIn,
    ModelProviderIn,
    ModelProviderPatchIn,
    ProjectIn,
    ProviderChatIn,
    ProviderChatPatchIn,
    ProviderMessageIn,
    ProviderSettingsIn,
    ProviderTestIn,
    ThinkingSettingsIn,
)
from app.models import ModelProvider, ProviderChat, ProviderMessage
from app.services import model_providers as svc
from app.services.secretbox import decrypt, is_sealed, preview, seal
from app_harness import app_env_fixture, run_app  # noqa: F401


def _provider(**kw):
    base = {"name": "P", "kind": "ollama", "base_url": "http://h:11434", "api_key": ""}
    base.update(kw)
    return SimpleNamespace(**base)


# --- host math ------------------------------------------------------------------- #
def test_api_base_and_normalize_host():
    assert svc.normalize_host("localhost:11434") == "http://localhost:11434"
    assert svc.normalize_host("http://nas:11434/") == "http://nas:11434"
    assert svc.normalize_host("  https://api.openai.com/ ") == "https://api.openai.com"
    assert svc.api_base(_provider(kind="ollama", base_url="nas:11434")) == "http://nas:11434"
    assert svc.api_base(_provider(kind="openai", base_url="https://api.openai.com")) \
        == "https://api.openai.com/v1"
    assert svc.api_base(_provider(kind="openai", base_url="https://gw.example/v1")) \
        == "https://gw.example/v1"                      # never doubled


def test_api_keys_are_sealed_at_rest_and_legacy_plaintext_still_reads():
    """The DB holds a Fernet token; the HTTP layer sees the key, older rows still work."""
    token = seal("k-123")
    assert is_sealed(token) and decrypt(token) == "k-123"
    assert seal(token) == token                       # importing a sealed row twice is safe
    assert seal("") == ""
    assert svc._headers(_provider(kind="openai", api_key=token))["Authorization"] \
        == "Bearer k-123"
    assert svc._headers(_provider(kind="openai", api_key="legacy"))["Authorization"] \
        == "Bearer legacy"                            # written before encryption existed
    assert svc._headers(_provider(kind="openai", api_key="")) == {"Accept": "application/json"}
    assert preview("k-123") == "••••123"


# --- a fresh install starts with no providers --------------------------------------- #
def test_fresh_install_has_no_providers(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        assert await mp_routes.list_model_providers() == []
        return None

    run_app(monkeypatch, scenario)


# --- provider CRUD ------------------------------------------------------------------- #
def test_provider_crud_and_key_patch_semantics(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        created = await mp_routes.create_model_provider(ModelProviderIn(
            name="My Ollama", kind="ollama", base_url="nas:11434", api_key="secret"))
        assert created["base_url"] == "http://nas:11434"     # scheme added for you
        assert created["api_key"] == "••••ret"               # never the key itself
        pid = created["id"]

        with pytest.raises(HTTPException) as exc:
            await mp_routes.create_model_provider(ModelProviderIn(
                name="Bad", kind="anthropic", base_url="http://x"))
        assert exc.value.status_code == 422

        # omitting the key keeps it; "" clears it; a new value replaces it
        kept = await mp_routes.update_model_provider(pid, ModelProviderPatchIn(name="Renamed"))
        assert kept["name"] == "Renamed" and kept["api_key"] == "••••ret"
        async with db_mod.session_scope() as db:
            stored = await db.get(ModelProvider, pid)
            assert is_sealed(stored.api_key) and decrypt(stored.api_key) == "secret"
        cleared = await mp_routes.update_model_provider(pid, ModelProviderPatchIn(api_key=""))
        assert cleared["api_key"] == ""
        reset = await mp_routes.update_model_provider(pid, ModelProviderPatchIn(api_key=" k2 "))
        assert reset["api_key"] == preview("k2")
        async with db_mod.session_scope() as db:
            assert decrypt((await db.get(ModelProvider, pid)).api_key) == "k2"

        listed = await mp_routes.list_model_providers()
        assert listed[0]["chats"] == 0
        return pid

    run_app(monkeypatch, scenario)


# --- fetching models (faked HTTP) ------------------------------------------------------ #
def test_fetch_models_parses_both_hosts(app_env, monkeypatch):
    calls = []

    def fake_ollama(method, url, headers, payload):
        calls.append((method, url, headers))
        return 200, json.dumps({"models": [{"name": "llama3.1:8b"}, {"name": "qwen2.5:7b"},
                                            {"nope": 1}]}).encode()

    def fake_openai(method, url, headers, payload):
        calls.append((method, url, headers))
        return 200, json.dumps({"data": [{"id": "gpt-x"}, {"id": "gpt-y"}]}).encode()

    async def scenario(queue, supervisor):
        ollama = _provider(kind="ollama", base_url="http://h:11434")
        models = await svc.fetch_models(ollama, http=fake_ollama)
        assert [m["id"] for m in models] == ["llama3.1:8b", "qwen2.5:7b"]
        assert calls[-1][1] == "http://h:11434/api/tags"

        openai = _provider(kind="openai", base_url="https://api.openai.com", api_key="sk-1")
        models = await svc.fetch_models(openai, http=fake_openai)
        assert [m["id"] for m in models] == ["gpt-x", "gpt-y"]
        _method, url, headers = calls[-1]
        assert url == "https://api.openai.com/v1/models"
        assert headers["Authorization"] == "Bearer sk-1"

        # an HTTP error surfaces the provider's answer, not a bare status
        def fake_401(method, url, headers, payload):
            return 401, b'{"error": "bad key"}'

        with pytest.raises(svc.ProviderError) as exc:
            await svc.fetch_models(openai, http=fake_401)
        assert "HTTP 401" in str(exc.value) and "bad key" in str(exc.value)
        return None

    run_app(monkeypatch, scenario)


# --- streaming replies (faked HTTP lines) ------------------------------------------------ #
def test_stream_chat_parses_both_wire_formats(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        # Ollama: NDJSON chunks, ends on done:true
        def ollama_lines(url, headers, payload):
            assert url.endswith("/api/chat") and payload["stream"] is True
            yield json.dumps({"message": {"content": "Hel"}, "done": False}) + "\n"
            yield "\n"
            yield json.dumps({"message": {"content": "lo"}, "done": True}) + "\n"
            yield json.dumps({"message": {"content": "IGNORED"}, "done": True}) + "\n"

        deltas = [d async for d in svc.stream_chat(
            _provider(kind="ollama"), "llama", [{"role": "user", "content": "hi"}],
            opener=ollama_lines)]
        assert deltas == ["Hel", "lo"]

        # OpenAI-compatible: SSE data lines, ends on [DONE]
        def openai_lines(url, headers, payload):
            assert url.endswith("/v1/chat/completions")
            yield 'data: {"choices":[{"delta":{"content":"A"}}]}\n\n'
            yield "data: not-json\n\n"
            yield 'data: {"choices":[{"delta":{"content":"B"}}]}\n\n'
            yield "data: [DONE]\n\n"
            yield 'data: {"choices":[{"delta":{"content":"IGNORED"}}]}\n\n'

        deltas = [d async for d in svc.stream_chat(
            _provider(kind="openai", base_url="https://api.openai.com", api_key="k"),
            "gpt-x", [{"role": "user", "content": "hi"}], opener=openai_lines)]
        assert deltas == ["A", "B"]

        # a failed connection says where it failed
        def dead(method, url, headers, payload):
            raise svc._unreachable(url, ConnectionRefusedError(111, "Connection refused"))

        with pytest.raises(svc.ProviderError) as exc:
            await svc.fetch_models(_provider(base_url="http://h:9"), http=dead)
        assert "cannot reach h:9" in str(exc.value)
        return None

    run_app(monkeypatch, scenario)


# --- provider chats ------------------------------------------------------------------------ #
async def _collect_sse(resp) -> list[dict]:
    parts = []
    async for chunk in resp.body_iterator:
        parts.append(chunk if isinstance(chunk, str) else chunk.decode())
    return [json.loads(line[5:]) for line in "".join(parts).splitlines()
            if line.startswith("data:")]


def test_provider_chat_flow_streams_persists_and_titles(app_env, monkeypatch):
    seen_payloads = []
    seen_efforts = []

    async def fake_stream(provider, model, messages, effort=""):
        seen_payloads.append((provider.kind, model, list(messages)))
        seen_efforts.append(effort)
        yield {"type": "thinking", "text": "hmm "}
        yield {"type": "text", "text": "Hello "}
        yield {"type": "text", "text": "there"}

    monkeypatch.setattr(pc_routes, "stream_chat_events", fake_stream)

    async def scenario(queue, supervisor):
        provider = await mp_routes.create_model_provider(ModelProviderIn(
            name="Ollama", kind="ollama", base_url="http://h:11434"))
        project = await projects_routes.create_project(ProjectIn(name="P", root_path="/tmp"))
        glob = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=provider["id"], model="llama3.1:8b", system_prompt="Be terse."))
        assert glob["project_id"] is None and glob["provider_name"] == "Ollama"
        # the UI's Global context travels as '' from some clients: NULL on disk
        empty_ctx = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=provider["id"], model="llama3.1:8b", project_id=""))
        assert empty_ctx["project_id"] is None
        await pc_routes.delete_provider_chat(empty_ctx["id"])
        in_project = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=provider["id"], model="qwen2.5:7b", project_id=project["id"]))

        # scope mirrors the sessions list: global / one project / all
        assert [c["id"] for c in await pc_routes.list_provider_chats(project_id="global")] \
            == [glob["id"]]
        assert [c["id"] for c in await pc_routes.list_provider_chats(
            project_id=project["id"])] == [in_project["id"]]
        assert len(await pc_routes.list_provider_chats()) == 2

        with pytest.raises(HTTPException) as exc:
            await pc_routes.create_provider_chat(ProviderChatIn(
                provider_id="missing", model="m"))
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            await pc_routes.create_provider_chat(ProviderChatIn(
                provider_id=provider["id"], model="m", project_id="missing"))
        assert exc.value.status_code == 422

        # first exchange: streams, persists both sides, titles from the prompt
        resp = await pc_routes.send_provider_message(
            glob["id"], ProviderMessageIn(content="  Hello there world  "))
        events = await _collect_sse(resp)
        assert [e["type"] for e in events] == ["thinking", "delta", "delta", "done"]
        assert events[0] == {"type": "thinking", "text": "hmm "}
        assert events[-1]["message"]["content"] == "Hello there"
        assert events[-1]["title"] == "Hello there world"
        kind, model, payload = seen_payloads[-1]
        assert (kind, model) == ("ollama", "llama3.1:8b")
        assert payload == [
            {"role": "system", "content": "Be terse."},
            {"role": "user", "content": "Hello there world"},
        ]

        detail = await pc_routes.get_provider_chat(glob["id"])
        assert detail["chat"]["title"] == "Hello there world"
        assert [(m["role"], m["content"]) for m in detail["messages"]] == [
            ("user", "Hello there world"), ("assistant", "Hello there")]
        assert detail["messages"][1]["thinking"] == "hmm "      # reasoning kept with the reply

        # second exchange: the history (system + both prior turns) rides along,
        # now with an effort picked in the composer bar
        await pc_routes.update_provider_chat(
            glob["id"], ProviderChatPatchIn(effort="high"))
        resp = await pc_routes.send_provider_message(
            glob["id"], ProviderMessageIn(content="again"))
        await _collect_sse(resp)
        assert seen_efforts[-1] == "high"
        _, _, payload = seen_payloads[-1]
        assert payload == [
            {"role": "system", "content": "Be terse."},
            {"role": "user", "content": "Hello there world"},
            {"role": "assistant", "content": "Hello there"},
            {"role": "user", "content": "again"},
        ]
        return glob["id"], provider["id"], in_project["id"]

    _chat_id, _provider_id, _project_chat = run_app(monkeypatch, scenario)


def test_provider_chat_errors_and_partial_saves(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        provider = await mp_routes.create_model_provider(ModelProviderIn(
            name="Ollama", kind="ollama", base_url="http://h:11434"))
        chat = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=provider["id"], model="llama"))

        # unreachable provider: an error event, the user turn stays, no reply
        async def dead_stream(provider, model, messages, effort=""):
            raise svc.ProviderError("cannot reach h:11434 (refused)")
            yield ""  # unreachable; keeps this an async generator

        monkeypatch.setattr(pc_routes, "stream_chat_events", dead_stream)
        resp = await pc_routes.send_provider_message(
            chat["id"], ProviderMessageIn(content="anyone there?"))
        events = await _collect_sse(resp)
        assert events == [{"type": "error",
                           "message": "cannot reach h:11434 (refused)"}]
        detail = await pc_routes.get_provider_chat(chat["id"])
        assert [(m["role"], m["content"]) for m in detail["messages"]] == [
            ("user", "anyone there?")]

        # a reply that dies midway keeps the part that arrived
        async def dying_stream(provider, model, messages, effort=""):
            yield {"type": "thinking", "text": "pondering"}
            yield {"type": "text", "text": "partial "}
            yield {"type": "text", "text": "answer"}
            raise svc.ProviderError("connection reset")

        monkeypatch.setattr(pc_routes, "stream_chat_events", dying_stream)
        resp = await pc_routes.send_provider_message(
            chat["id"], ProviderMessageIn(content="try again"))
        events = await _collect_sse(resp)
        assert [e["type"] for e in events] == ["thinking", "delta", "delta", "error"]
        detail = await pc_routes.get_provider_chat(chat["id"])
        assert detail["messages"][-1] == {
            **detail["messages"][-1], "role": "assistant", "content": "partial answer"}
        assert detail["messages"][-1]["thinking"] == "pondering"

        # whitespace-only messages are refused before anything is stored
        with pytest.raises(HTTPException) as exc:
            await pc_routes.send_provider_message(
                chat["id"], ProviderMessageIn(content="   "))
        assert exc.value.status_code == 422

        # switching model/provider + rename through PATCH; unknown provider 404s
        other = await mp_routes.create_model_provider(ModelProviderIn(
            name="GW", kind="openai", base_url="https://gw.example", api_key="k"))
        updated = await pc_routes.update_provider_chat(chat["id"], ProviderChatPatchIn(
            provider_id=other["id"], model="gpt-x", title="Renamed"))
        assert updated["provider_name"] == "GW" and updated["model"] == "gpt-x"
        with pytest.raises(HTTPException) as exc:
            await pc_routes.update_provider_chat(
                chat["id"], ProviderChatPatchIn(provider_id="missing"))
        assert exc.value.status_code == 404

        # deleting the provider takes its chats (and their messages) along
        result = await mp_routes.delete_model_provider(other["id"])
        assert result["chats"] == 1
        async with db_mod.session_scope() as db:
            assert await db.get(ProviderChat, chat["id"]) is None
            assert (await db.execute(sa.select(sa.func.count()).select_from(
                ProviderMessage))).scalar() == 0
        return None

    run_app(monkeypatch, scenario)


# --- the form's connection test (unsaved values) ---------------------------------------- #
def test_test_connection_uses_form_values_and_stored_key_fallback(app_env, monkeypatch):
    seen = []

    async def fake_fetch(provider, *, timeout=svc.CONNECT_TIMEOUT):
        seen.append(provider)
        return [{"id": "m1", "label": "m1"}]

    monkeypatch.setattr(svc, "fetch_models", fake_fetch)

    async def scenario(queue, supervisor):
        saved = await mp_routes.create_model_provider(ModelProviderIn(
            name="Saved", kind="openai", base_url="https://gw.example", api_key="stored-key"))

        # unsaved values with an explicit key
        r = await mp_routes.test_provider_connection(ProviderTestIn(
            kind="openai", base_url="https://other.example", api_key="typed"))
        assert r["ok"] and r["models"] == [{"id": "m1", "label": "m1"}]
        assert seen[-1].api_key == "typed"
        assert seen[-1].base_url == "https://other.example"
        assert seen[-1].kind == "openai"

        # edit-form semantics: blank key = the stored one
        r = await mp_routes.test_provider_connection(ProviderTestIn(
            kind="openai", base_url="https://gw.example",
            api_key=None, provider_id=saved["id"]))
        assert r["ok"] and seen[-1].api_key == "stored-key"

        # an explicit empty string means no key
        r = await mp_routes.test_provider_connection(ProviderTestIn(
            kind="ollama", base_url="http://h:11434", api_key=""))
        assert r["ok"] and seen[-1].api_key == ""

        with pytest.raises(HTTPException) as exc:
            await mp_routes.test_provider_connection(ProviderTestIn(
                kind="ollama", base_url="http://h", provider_id="missing"))
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            await mp_routes.test_provider_connection(ProviderTestIn(
                kind="anthropic", base_url="http://h"))
        assert exc.value.status_code == 422
        return None

    run_app(monkeypatch, scenario)


def test_test_connection_reports_provider_errors(app_env, monkeypatch):
    async def fake_fetch(provider, *, timeout=svc.CONNECT_TIMEOUT):
        raise svc.ProviderError("cannot reach gw.example (refused)")

    monkeypatch.setattr(svc, "fetch_models", fake_fetch)

    async def scenario(queue, supervisor):
        r = await mp_routes.test_provider_connection(ProviderTestIn(
            kind="openai", base_url="https://gw.example"))
        assert r == {"ok": False,
                     "error": "cannot reach gw.example (refused)", "models": []}
        return None

    run_app(monkeypatch, scenario)


def test_saved_test_forwards_and_clamps_the_probe_timeout(app_env, monkeypatch):
    seen = []

    async def fake_fetch(provider, *, timeout=svc.CONNECT_TIMEOUT):
        seen.append(timeout)
        return []

    monkeypatch.setattr(svc, "fetch_models", fake_fetch)

    async def scenario(queue, supervisor):
        saved = await mp_routes.create_model_provider(ModelProviderIn(
            name="P", kind="ollama", base_url="http://h:11434"))
        await mp_routes.test_model_provider(saved["id"], timeout=4.0)
        assert seen[-1] == 4.0
        await mp_routes.test_model_provider(saved["id"], timeout=999.0)
        assert seen[-1] == 30.0          # clamped to the sane range
        return None

    run_app(monkeypatch, scenario)


# --- bulk delete (the Chats list multi-select) ------------------------------------------ #
def test_bulk_delete_provider_chats(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        provider = await mp_routes.create_model_provider(ModelProviderIn(
            name="Ollama", kind="ollama", base_url="http://h:11434"))
        chats = []
        for _i in range(3):
            chats.append(await pc_routes.create_provider_chat(ProviderChatIn(
                provider_id=provider["id"], model="llama")))
        async with db_mod.session_scope() as db:
            db.add(ProviderMessage(chat_id=chats[0]["id"], role="user", content="hi"))

        result = await pc_routes.bulk_delete_provider_chats(BulkDeleteIn(
            ids=[chats[0]["id"], chats[2]["id"], chats[0]["id"], "missing"]))
        assert result == {"ok": True, "deleted": 2}
        remaining = await pc_routes.list_provider_chats()
        assert [c["id"] for c in remaining] == [chats[1]["id"]]
        async with db_mod.session_scope() as db:
            assert (await db.execute(sa.select(sa.func.count()).select_from(
                ProviderMessage))).scalar() == 0
        with pytest.raises(ValidationError):   # ids needs min_length=1
            BulkDeleteIn(ids=[])
        return None

    run_app(monkeypatch, scenario)


# --- the default model ------------------------------------------------------------------- #
def test_default_model_round_trips(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        created = await mp_routes.create_model_provider(ModelProviderIn(
            name="GW", kind="openai", base_url="https://gw.example",
            default_model="gpt-x"))
        assert created["default_model"] == "gpt-x"
        pid = created["id"]
        # patch sets it, and "" unsets it (the Models list picker)
        updated = await mp_routes.update_model_provider(
            pid, ModelProviderPatchIn(default_model="gpt-y"))
        assert updated["default_model"] == "gpt-y"
        cleared = await mp_routes.update_model_provider(
            pid, ModelProviderPatchIn(default_model=""))
        assert cleared["default_model"] == ""
        # omitting the field leaves it alone
        await mp_routes.update_model_provider(
            pid, ModelProviderPatchIn(default_model="gpt-z"))
        renamed = await mp_routes.update_model_provider(
            pid, ModelProviderPatchIn(name="GW2"))
        assert renamed["default_model"] == "gpt-z"
        return None

    run_app(monkeypatch, scenario)


# --- bulk delete providers (the Providers view select bar) -------------------------------- #
def test_bulk_delete_providers_takes_chats_along(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        keep = await mp_routes.create_model_provider(ModelProviderIn(
            name="Keep", kind="ollama", base_url="http://h:11434"))
        drop_a = await mp_routes.create_model_provider(ModelProviderIn(
            name="DropA", kind="ollama", base_url="http://h:11435"))
        drop_b = await mp_routes.create_model_provider(ModelProviderIn(
            name="DropB", kind="openai", base_url="https://gw.example"))
        doomed_chat = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=drop_a["id"], model="llama"))
        kept_chat = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=keep["id"], model="llama"))
        async with db_mod.session_scope() as db:
            db.add(ProviderMessage(chat_id=doomed_chat["id"], role="user", content="hi"))

        result = await mp_routes.bulk_delete_model_providers(BulkDeleteIn(
            ids=[drop_a["id"], drop_b["id"], drop_a["id"], "missing"]))
        assert result == {"ok": True, "deleted": 2, "chats": 1}
        assert [r["id"] for r in await mp_routes.list_model_providers()] == [keep["id"]]
        assert [c["id"] for c in await pc_routes.list_provider_chats()] == [kept_chat["id"]]
        async with db_mod.session_scope() as db:
            assert await db.get(ModelProvider, drop_a["id"]) is None
            assert (await db.execute(sa.select(sa.func.count()).select_from(
                ProviderMessage))).scalar() == 0
        return None

    run_app(monkeypatch, scenario)


# --- reasoning chunks ride their own event kind --------------------------------------------- #
def test_stream_chat_events_carry_thinking(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        def ollama_lines(url, headers, payload):
            yield json.dumps({"message": {"thinking": "Let me ", "content": ""},
                              "done": False}) + "\n"
            yield json.dumps({"message": {"thinking": "think.", "content": "Ans"},
                              "done": False}) + "\n"
            yield json.dumps({"message": {"content": "wer"}, "done": True}) + "\n"

        events = [e async for e in svc.stream_chat_events(
            _provider(kind="ollama"), "llama", [], opener=ollama_lines)]
        assert events == [
            {"type": "thinking", "text": "Let me "},
            {"type": "thinking", "text": "think."},
            {"type": "text", "text": "Ans"},
            {"type": "text", "text": "wer"},
        ]

        # OpenAI dialect: reasoning_content (and the text-only view drops it)
        def openai_lines(url, headers, payload):
            yield 'data: {"choices":[{"delta":{"reasoning_content":"secret","content":"hi"}}]}\n\n'
            yield "data: [DONE]\n\n"

        texts = [d async for d in svc.stream_chat(
            _provider(kind="openai", base_url="https://gw.example"), "m", [],
            opener=openai_lines)]
        assert texts == ["hi"]
        events = [e async for e in svc.stream_chat_events(
            _provider(kind="openai", base_url="https://gw.example"), "m", [],
            opener=openai_lines)]
        assert events[0] == {"type": "thinking", "text": "secret"}
        return None

    run_app(monkeypatch, scenario)


# --- timeouts: the Settings default and the per-provider override -------------------------- #
def test_provider_timeout_settings_round_trip(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            assert await svc.get_default_timeout(db) == 30.0      # out of the box
            assert await svc.set_default_timeout(db, 45) == 45.0
            assert await svc.set_default_timeout(db, 99999) == 600.0   # clamped
            await svc.set_default_timeout(db, 45)
        saved = await system_routes.save_provider_settings(
            ProviderSettingsIn(timeout_s=60))
        assert saved == {"timeout_s": 60.0}
        info = await system_routes.system_info()
        assert info["provider_timeout_s"] == 60.0
        return None

    run_app(monkeypatch, scenario)


def test_fetch_models_uses_the_resolved_timeout(app_env, monkeypatch):
    seen = []

    def fake_http_json(method, url, headers, payload, timeout=0):
        seen.append(timeout)
        return 200, b'{"models": []}'

    monkeypatch.setattr(svc, "_http_json", fake_http_json)

    async def scenario(queue, supervisor):
        async with db_mod.session_scope() as db:
            await svc.set_default_timeout(db, 25)
        await svc.fetch_models(_provider(kind="ollama"))
        assert seen[-1] == 25.0                                # Settings default
        await svc.fetch_models(_provider(kind="ollama", timeout_s=9))
        assert seen[-1] == 9.0                                 # provider override
        await svc.fetch_models(_provider(kind="ollama", timeout_s=9), timeout=3)
        assert seen[-1] == 3.0                                 # explicit probe wins
        return None

    run_app(monkeypatch, scenario)


def test_provider_timeout_field_round_trips(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        created = await mp_routes.create_model_provider(ModelProviderIn(
            name="Slow", kind="ollama", base_url="http://h:11434", timeout_s=120))
        assert created["timeout_s"] == 120.0
        pid = created["id"]
        kept = await mp_routes.update_model_provider(
            pid, ModelProviderPatchIn(name="Slow2"))
        assert kept["timeout_s"] == 120.0          # omitted = untouched
        reset = await mp_routes.update_model_provider(
            pid, ModelProviderPatchIn(timeout_s=0))
        assert reset["timeout_s"] == 0.0           # back to the Settings default
        return None

    run_app(monkeypatch, scenario)


# --- regeneration variants + message deletion -------------------------------------------------- #
def test_regenerate_variants_and_message_deletion(app_env, monkeypatch):
    replies = iter(["answer one", "answer two", "answer three", "answer four"])
    seen_payloads = []

    async def fake_stream(provider, model, messages, effort=""):
        seen_payloads.append(list(messages))
        yield {"type": "text", "text": next(replies)}

    monkeypatch.setattr(pc_routes, "stream_chat_events", fake_stream)

    async def scenario(queue, supervisor):
        provider = await mp_routes.create_model_provider(ModelProviderIn(
            name="Ollama", kind="ollama", base_url="http://h:11434"))
        chat = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=provider["id"], model="llama"))
        cid = chat["id"]

        await _collect_sse(await pc_routes.send_provider_message(
            cid, ProviderMessageIn(content="first question")))
        await _collect_sse(await pc_routes.send_provider_message(
            cid, ProviderMessageIn(content="second question")))
        detail = await pc_routes.get_provider_chat(cid)
        first_reply = detail["messages"][1]
        assert first_reply["content"] == "answer one"
        assert first_reply["fork_of_id"] is None

        # regenerating the FIRST reply replays only up to its question
        events = await _collect_sse(await pc_routes.regenerate_provider_message(
            cid, first_reply["id"]))
        assert events[-1]["type"] == "done"
        assert events[-1]["root_id"] == first_reply["id"]
        assert events[-1]["message"]["content"] == "answer three"
        assert events[-1]["message"]["fork_of_id"] == first_reply["id"]
        assert seen_payloads[-1] == [{"role": "user", "content": "first question"}]

        detail = await pc_routes.get_provider_chat(cid)
        root = next(m for m in detail["messages"] if m["id"] == first_reply["id"])
        assert root["active_variant_id"] == events[-1]["message"]["id"]

        # switching back to the original variant
        back = await pc_routes.activate_provider_variant(
            cid, first_reply["id"], ActivateVariantIn(variant_id=first_reply["id"]))
        assert back["active_variant_id"] == first_reply["id"]
        with pytest.raises(HTTPException) as exc:
            await pc_routes.activate_provider_variant(
                cid, first_reply["id"], ActivateVariantIn(variant_id="missing"))
        assert exc.value.status_code == 404

        # a fresh send now builds history from the ACTIVE variant
        await _collect_sse(await pc_routes.send_provider_message(
            cid, ProviderMessageIn(content="third question")))
        assert {"role": "assistant", "content": "answer one"} in seen_payloads[-1]

        # regenerate refuses user messages and unknown ids
        user_msg = (await pc_routes.get_provider_chat(cid))["messages"][0]
        with pytest.raises(HTTPException) as exc:
            await pc_routes.regenerate_provider_message(cid, user_msg["id"])
        assert exc.value.status_code == 422
        with pytest.raises(HTTPException) as exc:
            await pc_routes.regenerate_provider_message(cid, "missing")
        assert exc.value.status_code == 404

        # deleting one (inactive) variant leaves the slot intact
        detail = await pc_routes.get_provider_chat(cid)
        variant = next(m for m in detail["messages"]
                       if m["fork_of_id"] == first_reply["id"])
        assert await pc_routes.delete_provider_message(cid, variant["id"]) == {"deleted": 1}
        detail = await pc_routes.get_provider_chat(cid)
        root = next(m for m in detail["messages"] if m["id"] == first_reply["id"])
        assert root["active_variant_id"] == first_reply["id"]
        assert not any(m["fork_of_id"] for m in detail["messages"])

        # deleting a user message takes its reply with it (this message only)
        second_user = next(m for m in detail["messages"]
                           if m["role"] == "user" and m["content"] == "second question")
        assert await pc_routes.delete_provider_message(
            cid, second_user["id"]) == {"deleted": 2}
        contents = [m["content"] for m in
                    (await pc_routes.get_provider_chat(cid))["messages"]]
        assert contents == ["first question", "answer one",
                            "third question", "answer four"]

        # cascade: this and later
        first_user = next(m for m in (await pc_routes.get_provider_chat(cid))["messages"]
                          if m["role"] == "user")
        assert await pc_routes.delete_provider_message(
            cid, first_user["id"], cascade=True) == {"deleted": 4}
        assert (await pc_routes.get_provider_chat(cid))["messages"] == []
        return None

    run_app(monkeypatch, scenario)


def test_cascade_delete_is_slot_based_and_variant_aware(app_env, monkeypatch):
    """'This and later' rewinds by SLOT: the chosen variant plus every
    later message — sibling variants of the chosen slot survive, and a
    variant regenerated late (stamped after later messages) still drops
    the messages that followed its question, not whatever was stamped
    after it. Deleting the root variant promotes the earliest survivor."""
    replies = iter(["a1", "a2", "a3", "a1v2", "a2v2", "a1v3"])

    async def fake_stream(provider, model, messages, effort=""):
        yield {"type": "text", "text": next(replies)}

    monkeypatch.setattr(pc_routes, "stream_chat_events", fake_stream)

    async def scenario(queue, supervisor):
        provider = await mp_routes.create_model_provider(ModelProviderIn(
            name="Ollama", kind="ollama", base_url="http://h:11434"))
        chat = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=provider["id"], model="llama"))
        cid = chat["id"]
        for q in ("q1", "q2", "q3"):
            await _collect_sse(await pc_routes.send_provider_message(
                cid, ProviderMessageIn(content=q)))
        detail = await pc_routes.get_provider_chat(cid)
        root1 = next(m for m in detail["messages"]
                     if m["role"] == "assistant" and m["content"] == "a1")
        root2 = next(m for m in detail["messages"]
                     if m["role"] == "assistant" and m["content"] == "a2")

        # regenerate both early answers AFTER q3 exists: their variant rows
        # carry the newest timestamps but belong to slots 2 and 4
        await _collect_sse(await pc_routes.regenerate_provider_message(
            cid, root1["id"]))
        events = await _collect_sse(await pc_routes.regenerate_provider_message(
            cid, root2["id"]))
        variant2 = events[-1]["message"]
        assert variant2["content"] == "a2v2"

        detail = await pc_routes.get_provider_chat(cid)
        v1 = next(m for m in detail["messages"] if m["content"] == "a1v2")

        # cascade-delete the ACTIVE a1 variant: it and its children go
        # (U2, A2 whole family, U3, A3 = 5 rows), the a1 root survives
        assert await pc_routes.delete_provider_message(
            cid, v1["id"], cascade=True) == {"deleted": 6}
        detail = await pc_routes.get_provider_chat(cid)
        assert [m["content"] for m in detail["messages"]] == ["q1", "a1"]
        root = detail["messages"][1]
        assert root["active_variant_id"] == root["id"]

        # regenerate once more, switch back to the root, delete the root
        # only: the variant is promoted to root and becomes the answer
        await _collect_sse(await pc_routes.regenerate_provider_message(
            cid, root["id"]))
        await pc_routes.activate_provider_variant(
            cid, root["id"], ActivateVariantIn(variant_id=root["id"]))
        assert await pc_routes.delete_provider_message(
            cid, root["id"]) == {"deleted": 1}
        detail = await pc_routes.get_provider_chat(cid)
        assert [m["content"] for m in detail["messages"]] == ["q1", "a1v3"]
        promoted = detail["messages"][1]
        assert promoted["fork_of_id"] is None
        assert promoted["active_variant_id"] == promoted["id"]
        assert not any(m["fork_of_id"] for m in detail["messages"])
        return None

    run_app(monkeypatch, scenario)


def test_generation_survives_leaving_and_stop_settles_partial(app_env, monkeypatch):
    """A reply keeps generating in the background when its reader goes
    away: the chat payload flags `generating`, /stream-state snapshots
    the partial, a second send (and message deletion) is a 409, stop
    persists the partial, and a later reply completes unread."""
    release = asyncio.Event()

    async def gated(provider, model, messages, effort=""):
        yield {"type": "thinking", "text": "hmm "}
        yield {"type": "delta", "text": "partial "}
        await release.wait()
        yield {"type": "delta", "text": "rest"}

    monkeypatch.setattr(pc_routes, "stream_chat_events", gated)

    async def scenario(queue, supervisor):
        provider = await mp_routes.create_model_provider(ModelProviderIn(
            name="Ollama", kind="ollama", base_url="http://h:11434"))
        chat = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=provider["id"], model="llama"))
        cid = chat["id"]

        resp = await pc_routes.send_provider_message(
            cid, ProviderMessageIn(content="hello"))
        state = {}
        for _ in range(100):
            state = await pc_routes.provider_chat_stream_state(cid)
            if state["text"] == "partial ":
                break
            await asyncio.sleep(0.05)
        assert state == {"generating": True, "thinking": "hmm ",
                         "text": "partial ", "error": None, "fork_of_id": None}
        detail = await pc_routes.get_provider_chat(cid)
        assert detail["generating"] is True

        with pytest.raises(HTTPException) as exc:
            await pc_routes.send_provider_message(
                cid, ProviderMessageIn(content="again"))
        assert exc.value.status_code == 409
        with pytest.raises(HTTPException) as exc:
            await pc_routes.delete_provider_message(cid, detail["messages"][0]["id"])
        assert exc.value.status_code == 409

        assert await pc_routes.stop_provider_generation(cid) == {
            "ok": True, "stopped": True}
        assert (await pc_routes.provider_chat_stream_state(cid))["generating"] is False
        detail = await pc_routes.get_provider_chat(cid)
        assert detail["generating"] is False
        assert [(m["role"], m["content"], m["thinking"])
                for m in detail["messages"]] == [
                    ("user", "hello", ""), ("assistant", "partial ", "hmm ")]
        with pytest.raises(HTTPException) as exc:
            await pc_routes.stop_provider_generation(cid)
        assert exc.value.status_code == 404
        await asyncio.wait_for(_collect_sse(resp), timeout=5)

        # and a reply nobody reads still runs to completion and persists
        resp = await pc_routes.send_provider_message(
            cid, ProviderMessageIn(content="again"))
        release.set()
        for _ in range(100):
            state = await pc_routes.provider_chat_stream_state(cid)
            if not state["generating"]:
                break
            await asyncio.sleep(0.05)
        assert state["generating"] is False
        await asyncio.wait_for(_collect_sse(resp), timeout=5)
        detail = await pc_routes.get_provider_chat(cid)
        assert [m["content"] for m in detail["messages"]] == [
            "hello", "partial ", "again", "partial rest"]
        return None

    run_app(monkeypatch, scenario)


def test_provider_chat_effort_levels(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        provider = await mp_routes.create_model_provider(ModelProviderIn(
            name="Ollama", kind="ollama", base_url="http://h:11434"))
        chat = None
        for level in ("low", "medium", "high", "xhigh", "max"):
            chat = await pc_routes.create_provider_chat(ProviderChatIn(
                provider_id=provider["id"], model="m", effort=level))
            assert chat["effort"] == level
        patched = await pc_routes.update_provider_chat(
            chat["id"], ProviderChatPatchIn(effort="xhigh"))
        assert patched["effort"] == "xhigh"
        with pytest.raises(HTTPException) as exc:
            await pc_routes.create_provider_chat(ProviderChatIn(
                provider_id=provider["id"], model="m", effort="turbo"))
        assert exc.value.status_code == 422
        with pytest.raises(HTTPException) as exc:
            await pc_routes.update_provider_chat(
                chat["id"], ProviderChatPatchIn(effort="maxx"))
        assert exc.value.status_code == 422

    run_app(monkeypatch, scenario)

def test_provider_chat_list_flags_the_generating_chat(app_env, monkeypatch):
    release = asyncio.Event()

    async def gated(provider, model, messages, effort=""):
        yield {"type": "delta", "text": "partial "}
        await release.wait()
        yield {"type": "delta", "text": "rest"}

    monkeypatch.setattr(pc_routes, "stream_chat_events", gated)

    async def scenario(queue, supervisor):
        provider = await mp_routes.create_model_provider(ModelProviderIn(
            name="Ollama", kind="ollama", base_url="http://h:11434"))
        chat = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=provider["id"], model="llama"))
        idle = await pc_routes.create_provider_chat(ProviderChatIn(
            provider_id=provider["id"], model="llama"))
        await pc_routes.send_provider_message(
            chat["id"], ProviderMessageIn(content="hello"))
        rows = {}
        for _ in range(100):
            rows = {r["id"]: r for r in await pc_routes.list_provider_chats()}
            if rows[chat["id"]]["generating"]:
                break
            await asyncio.sleep(0.05)
        assert rows[chat["id"]]["generating"] is True
        assert rows[idle["id"]]["generating"] is False
        release.set()
        for _ in range(100):
            state = await pc_routes.provider_chat_stream_state(chat["id"])
            if not state["generating"]:
                break
            await asyncio.sleep(0.05)
        rows = {r["id"]: r for r in await pc_routes.list_provider_chats()}
        assert rows[chat["id"]]["generating"] is False

    run_app(monkeypatch, scenario)

def test_thinking_display_settings_round_trip(app_env, monkeypatch):
    async def scenario(queue, supervisor):
        info = await system_routes.system_info()
        assert info["thinking_max_chars"] is None        # unlimited out of the box
        saved = await system_routes.save_thinking_settings(
            ThinkingSettingsIn(max_chars=0))
        assert saved == {"thinking_max_chars": 0}         # 0 = hidden entirely
        info = await system_routes.system_info()
        assert info["thinking_max_chars"] == 0
        saved = await system_routes.save_thinking_settings(
            ThinkingSettingsIn(max_chars=500))
        assert saved == {"thinking_max_chars": 500}       # newest N characters
        saved = await system_routes.save_thinking_settings(
            ThinkingSettingsIn(max_chars=None))
        assert saved == {"thinking_max_chars": None}      # back to unlimited
        info = await system_routes.system_info()
        assert info["thinking_max_chars"] is None
        return None

    run_app(monkeypatch, scenario)
