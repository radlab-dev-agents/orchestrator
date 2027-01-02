"""A decision from a phone: the signed link, its page, and the message that carries it."""
from __future__ import annotations

import asyncio
import contextlib

import httpx
import pytest
import sqlalchemy as sa
from app import db as db_mod
from app.api.routes.schemas import NotifyChannelIn
from app.config import settings
from app.main import app
from app.models import Approval, ChatSession, FlowRun, NodeRun, Turn
from app.services import notifications
from app.services.decide_links import link_for, open_link
from app_harness import app_env_fixture, make_agent, make_flow, run_app  # noqa: F401

GATED = {"nodes": [
    {"key": "work", "kind": "script", "label": "Build", "command": "echo 'built <b>it</b>'"},
    {"key": "gate", "kind": "approval", "label": "Ship it", "message": "Ready for prod?"},
    {"key": "after", "kind": "script", "command": "echo shipped"}],
    "edges": [{"from": "work", "to": "gate"}, {"from": "gate", "to": "after"}]}


@pytest.fixture(autouse=True)
def _plain_settings(monkeypatch):
    """No token and no address, whatever the .env of this machine says."""
    monkeypatch.setitem(settings.__dict__, "auth_token", "")
    monkeypatch.setitem(settings.__dict__, "notify_webhook_url", "")
    notifications._saved.clear()
    yield
    notifications._saved.clear()


@contextlib.asynccontextmanager
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


def path_of(link: str) -> str:
    return link.removeprefix(settings.base_url)


async def start(supervisor, flow_id: str) -> str:
    async with db_mod.session_scope() as s:
        run = FlowRun(flow_id=flow_id, status="pending", inputs={"task": "Release 2"})
        s.add(run)
        await s.flush()
        run_id = run.id
    supervisor.launch(run_id)
    return run_id


async def waiting_gate(run_id: str) -> str:
    while True:
        async with db_mod.session_scope() as s:
            row = (await s.execute(sa.select(NodeRun.id).where(
                NodeRun.flow_run_id == run_id, NodeRun.status == "waiting"))).scalar()
        if row:
            return row
        await asyncio.sleep(0.05)


async def ended(run_id: str) -> str:
    while True:
        async with db_mod.session_scope() as s:
            status = (await s.get(FlowRun, run_id)).status
        if status in ("succeeded", "failed", "cancelled"):
            return status
        await asyncio.sleep(0.05)


def test_only_a_genuine_link_opens(app_env):
    token = link_for("gate", "abc").rsplit("/", 1)[1]
    assert open_link(token) == ("gate", "abc")
    signature = token.rsplit(".", 1)[1]
    for forged in (f"g.abd.{signature}", f"t.abc.{signature}", "g.abc.", "g.abc", "", "x.abc.y",
                   token + "a", f"g.abc.ż{signature}"):
        assert open_link(forged) is None, forged


def test_a_gate_is_decided_from_its_link(app_env, monkeypatch):
    sent = []
    monkeypatch.setattr("app.flows.engine.notify_soon",
                        lambda *args, **_: sent.append(args))
    # The page works without the app token, and only the page does.
    monkeypatch.setitem(settings.__dict__, "auth_token", "secret")

    async def scenario(_queue, supervisor):
        await make_agent(app_env, "A")
        run_id = await start(supervisor, await make_flow("Release", GATED))
        gate = await waiting_gate(run_id)
        await asyncio.sleep(0.2)
        kind, title, data, link = sent[0]
        assert (kind, title) == ("approval.pending", "Release: Ship it")
        assert data["message"] == "Ready for prod?" and data["node_run_id"] == gate
        async with client() as http:
            assert (await http.get("/api/approvals/pending")).status_code == 401
            page = await http.get(path_of(link))
            assert page.status_code == 200
            for text in ("Ship it", "Ready for prod?", "Release 2", "Approve", "Reject"):
                assert text in page.text
            assert "built &lt;b&gt;it&lt;/b&gt;" in page.text        # escaped
            assert page.headers["referrer-policy"] == "no-referrer"
            # opening it decided nothing
            assert await waiting_gate(run_id) == gate
            done = await http.post(path_of(link), data={"decision": "yes", "note": "go"})
            assert done.status_code == 303
            assert "Approved." in (await http.get(path_of(link))).text
            # a second answer changes nothing
            await http.post(path_of(link), data={"decision": "no"})
            assert "Approved." in (await http.get(path_of(link))).text
            assert (await http.post(path_of(link), data={"decision": "maybe"})).status_code == 422
            assert (await http.get("/a/g.nope.nope")).status_code == 404
        assert await ended(run_id) == "succeeded"

    run_app(monkeypatch, scenario)


def test_a_tool_call_is_denied_from_its_link(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        agent = await make_agent(app_env, "Coder")
        async with db_mod.session_scope() as s:
            chat = ChatSession(agent_id=agent, title="Fix login")
            s.add(chat)
            await s.flush()
            turn = Turn(session_id=chat.id, prompt="x", status="running")
            s.add(turn)
            await s.flush()
            row = Approval(turn_id=turn.id, tool_name="Bash", status="pending",
                           tool_input={"command": "rm -rf build"}, note="cleaning")
            s.add(row)
            await s.flush()
            ident = row.id
        path = path_of(link_for("tool", ident))
        async with client() as http:
            page = (await http.get(path)).text
            assert "Coder wants to use Bash" in page and "rm -rf build" in page
            assert "Fix login" in page and "cleaning" in page
            await http.post(path, data={"decision": "no", "note": "keep it"})
            assert "Rejected." in (await http.get(path)).text
        async with db_mod.session_scope() as s:
            row = await s.get(Approval, ident)
            assert (row.status, row.note) == ("denied", "keep it")

    run_app(monkeypatch, scenario)


def test_a_clash_of_changes_cannot_be_waved_through(app_env, monkeypatch):
    async def scenario(_queue, supervisor):
        await make_agent(app_env, "A")
        run_id = await start(supervisor, await make_flow("Release", GATED))
        gate = await waiting_gate(run_id)
        async with db_mod.session_scope() as s:
            (await s.get(NodeRun, gate)).outputs = {"merge_conflict": {"files": ["a.py"]}}
        async with client() as http:
            answer = await http.post(f"/api/node-runs/{gate}/approve", json={"decision": "approved"})
            assert answer.status_code == 409
            assert (await http.get("/api/approvals/pending")).json()[0]["merge"] is True
            page = (await http.get(path_of(link_for("gate", gate)))).text
            assert "<form" not in page

    run_app(monkeypatch, scenario)


@pytest.mark.parametrize("url,fmt", [
    ("https://ntfy.sh/topic", "ntfy"), ("https://ntfy.home.lan/topic", "ntfy"),
    ("https://hooks.slack.com/services/x", "slack"),
    ("https://discord.com/api/webhooks/1/x", "discord"), ("https://example.org/hook", "json")])
def test_the_receiver_is_recognised(url, fmt):
    assert notifications.detect_format(url) == fmt


def test_each_receiver_gets_its_own_shape():
    payload = {"kind": "approval.pending", "title": "T", "url": "http://h/a/x",
               "data": {"message": "why"}}
    address, body = notifications.build("https://ntfy.sh/my-topic?auth=k", "auto", payload)
    assert address == "https://ntfy.sh/?auth=k"
    assert body["topic"] == "my-topic" and body["click"] == "http://h/a/x"
    assert "http://h/a/x" in notifications.build("https://x.y", "slack", payload)[1]["text"]
    assert "why" in notifications.build("https://x.y", "discord", payload)[1]["content"]
    assert notifications.build("https://x.y/h", "auto", payload) == ("https://x.y/h", payload)


def test_settings_store_the_address_and_test_it(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        async with client() as http:
            saved = (await http.patch("/api/system/notifications",
                                      json={"channels": [{"url": " http://127.0.0.1:9/x "}]})).json()
            assert saved["channels"][0]["url"] == "http://127.0.0.1:9/x"
            assert saved["link_local"] is True
            result = (await http.post("/api/system/notifications/test",
                                      json=NotifyChannelIn(url="http://127.0.0.1:9/x").model_dump())).json()
            assert result["ok"] is False and result["error"]
            bad = await http.patch("/api/system/notifications", json={"channels": [{"url": "file:///etc/passwd"}]})
            assert bad.status_code == 422
            # a page opened before the update must not empty the list
            old = await http.patch("/api/system/notifications", json={"url": ""})
            assert old.status_code == 422
            notifications._saved.clear()                       # a restart
            async with db_mod.session_scope() as s:
                await notifications.load(s)
            assert [c["url"] for c in notifications.chosen()] == ["http://127.0.0.1:9/x"]
            # emptied in Settings = off, whatever .env says
            await http.patch("/api/system/notifications", json={"channels": []})
            monkeypatch.setitem(settings.__dict__, "notify_webhook_url", "http://env")
            assert notifications.chosen() == []

    run_app(monkeypatch, scenario)
