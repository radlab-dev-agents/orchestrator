"""Notification channels and rules: who is told what, by which channel, and what stays silent."""
from __future__ import annotations

import asyncio
import contextlib
import email.message
import http.server
import itertools
import subprocess
import threading
import urllib.error

import httpx
import pytest
import sqlalchemy as sa
from app import db as db_mod
from app.config import settings
from app.flows import engine as engine_mod
from app.main import app
from app.models import AppSetting, ChatSession, Flow, FlowChain, FlowRun, NodeRun, NotifyRule, PlanRun
from app.services import notifications, notify_rules, transfer
from app.services.decide_links import link_for
from app_harness import app_env_fixture, make_agent, make_flow, run_app  # noqa: F401

REAL_POST = notifications._post
A, B, C = (f"https://example.org/{x}" for x in "abc")


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    """Three channels, and every message they get as (letter, body)."""
    monkeypatch.setitem(settings.__dict__, "auth_token", "")
    monkeypatch.setitem(settings.__dict__, "notify_webhook_url", "")
    monkeypatch.setattr(notify_rules, "TOGETHER_S", 0.3)
    out: list[tuple[str, dict]] = []
    monkeypatch.setattr(notifications, "_post", lambda url, body, auth=None: out.append((url[-1], body)))
    notifications._saved.clear()
    notifications._status.clear()
    use()
    yield out
    notifications._saved.clear()


def use(rule: dict | None = None, **fields) -> None:
    notifications._saved.update({"rule": rule or {}, "channels": [
        notifications._channel({"id": i, "name": i.upper(), "url": url, **fields})
        for i, url in (("a", A), ("b", B), ("c", C))]})


def kinds(sent, channel: str = "a") -> list[str]:
    return [body["kind"] for where, body in sent if where == channel]


def script(key: str, command: str = "true", **more) -> dict:
    return {"key": key, "kind": "script", "label": key.title(), "command": command, **more}


def line(*nodes) -> dict:
    return {"nodes": list(nodes), "edges": [
        {"from": a["key"], "to": b["key"]} for a, b in itertools.pairwise(nodes)]}


@contextlib.asynccontextmanager
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


async def until(check, seconds: float = 30):
    """Polls `check` (may be async); a test that stands still fails here, with its line."""
    async with asyncio.timeout(seconds):
        while True:
            value = check()
            if asyncio.iscoroutine(value):
                value = await value
            if value:
                return value
            await asyncio.sleep(0.05)


async def settle() -> None:
    """Until nothing is on its way any more."""
    await asyncio.sleep(0.1)
    loop = asyncio.get_running_loop()
    await until(lambda: not [t for t in notifications._background if t.get_loop() is loop])


async def run(http, flow_id: str, **body) -> str:
    answer = await http.post(f"/api/flows/{flow_id}/runs", json=body)
    assert answer.status_code < 300, answer.text
    return answer.json()["id"]


async def over(run_id: str, model=FlowRun) -> str:
    async def status():
        async with db_mod.session_scope() as s:
            now = (await s.get(model, run_id)).status
        return now if now in ("succeeded", "failed", "cancelled") else None
    ended = await until(status)
    await settle()
    return ended


# ------------------------------------------------------------------ channels
def test_addresses_are_stored_encrypted_and_come_back(app_env, monkeypatch):
    async def scenario(*_):
        async with client() as http:
            saved = (await http.patch("/api/system/notifications", json={"channels": [
                {"name": "Phone", "url": "https://ntfy.sh/secret-topic", "buttons": True},
                {"url": "https://discord.com/api/webhooks/1/x", "answer": False, "enabled": False}],
                "rule": {"start": True, "channels": ["gone"]}})).json()
            assert [(c["name"], c["kind"]) for c in saved["channels"]] == [
                ("Phone", "ntfy"), ("Discord", "discord")]
            assert saved["rule"] == {"start": True}              # an unknown channel is dropped
            async with db_mod.session_scope() as s:
                assert "secret-topic" not in str((await s.get(AppSetting, "notifications")).value)
                notifications._saved.clear()
                await notifications.load(s)
            assert notifications.channels()[0]["url"] == "https://ntfy.sh/secret-topic"
            assert [c["name"] for c in notifications.chosen()] == ["Phone"]
            # nobody but Settings needs an address
            assert "secret-topic" not in (await http.get("/api/notify-channels")).text

    run_app(monkeypatch, scenario)


def test_the_address_of_before_is_the_first_channel(monkeypatch):
    notifications._saved.clear()
    notifications._saved.update({"url": A, "format": "auto"})
    [old] = notifications.channels()
    assert (old["id"], old["url"], old["answer"]) == ("first", A, True)
    notifications._saved.clear()
    monkeypatch.setitem(settings.__dict__, "notify_webhook_url", B)
    assert [c["id"] for c in notifications.channels()] == ["env"]


def test_one_dead_channel_does_not_stop_the_others(sent, monkeypatch):
    def post(url, body, _auth=None):
        if url == A:
            raise OSError("nobody listens")
        sent.append((url[-1], body))
    monkeypatch.setattr(notifications, "_post", post)
    assert asyncio.run(notifications.notify("test", "T")) is False
    assert sorted(where for where, _ in sent) == ["b", "c"]
    assert "nobody listens" in notifications.status("a")["error"]
    assert notifications.status("b")["error"] == ""


def test_too_many_messages_are_waited_out_once(sent, monkeypatch):
    tries = []

    def post(url, body, _auth=None):
        tries.append(url)
        if len(tries) == 1:
            headers = email.message.Message()
            headers["Retry-After"] = "0.5"
            raise urllib.error.HTTPError(url, 429, "slow down", headers, None)
    monkeypatch.setattr(notifications, "_post", post)
    assert asyncio.run(notifications.notify("test", "T", channels=["a"])) is True
    assert len(tries) == 2


def test_only_a_trusted_channel_gets_the_link_that_decides(sent):
    use(answer=False)
    asyncio.run(notifications.notify("approval.pending", "T", {}, "http://h/a/secret",
                                     app_link="http://h/#/runs/1"))
    assert {body["url"] for _, body in sent} == {"http://h/#/runs/1"}


def test_ntfy_answers_from_the_message_only_when_allowed():
    payload = {"kind": "approval.pending", "title": "T", "url": "http://h/a/x", "data": {}}
    yes = [{"label": "Approve", "decision": "yes"}]
    actions = notifications.build("https://ntfy.sh/t", "auto", payload, yes)[1]["actions"]
    assert [a["action"] for a in actions] == ["view", "http"]
    assert (actions[1]["method"], actions[1]["body"]) == ("POST", "decision=yes")
    assert len(notifications.build("https://ntfy.sh/t", "auto", payload)[1]["actions"]) == 1


def test_a_name_cannot_call_a_whole_slack_or_discord():
    payload = {"kind": "x", "title": "<!channel> @everyone", "url": "http://h", "data": {}}
    assert "<!channel>" not in notifications.build("https://x.y", "slack", payload)[1]["text"]
    assert notifications.build("https://x.y", "discord", payload)[1]["allowed_mentions"] == {"parse": []}


def test_a_backup_carries_the_addresses_only_with_secrets(app_env, monkeypatch):
    async def scenario(*_):
        async with client() as http:
            await http.patch("/api/system/notifications", json={"channels": [
                {"id": "p", "name": "Phone", "url": "https://ntfy.sh/secret-topic"}]})
            async with db_mod.session_scope() as s:
                full = await transfer.build_export(s, only=["settings"])
                bare = await transfer.build_export(s, only=["settings"], include_secrets=False)
            assert "secret-topic" in str(full) and "secret-topic" not in str(bare)
            # without the address in the file, the one that is here stays
            answer = await http.post("/api/transfer/import", json={"document": bare})
            assert answer.status_code == 200, answer.text
            assert notifications.channels()[0]["url"] == "https://ntfy.sh/secret-topic"
            await http.patch("/api/system/notifications", json={"channels": []})
            await http.post("/api/transfer/import", json={"document": full})
            assert notifications.channels()[0]["url"] == "https://ntfy.sh/secret-topic"
            async with db_mod.session_scope() as s:
                assert "secret-topic" not in str((await s.get(AppSetting, "notifications")).value)

    run_app(monkeypatch, scenario)


async def patch(http, **channel):
    return await http.patch("/api/system/notifications", json={"channels": [
        {"id": "p", "name": "Phone", "url": "https://ntfy.example.org/t", **channel}]})


def test_a_token_is_sent_kept_and_never_shown(app_env, monkeypatch):
    used = []
    monkeypatch.setattr(notifications, "_post", lambda url, body, auth=None: used.append(auth))

    async def scenario(*_):
        async with client() as http:
            async def told():
                used.clear()
                await notifications.notify("test", "T")
                return used[0]
            made = await patch(http, auth="bearer", secret=" Bearer tk_verysecret ")
            assert made.status_code == 200, made.text
            shown = (await http.get("/api/system/notifications")).text
            assert "verysecret" not in made.text + shown and "••••ret" in shown
            async with db_mod.session_scope() as s:
                assert "verysecret" not in str((await s.get(AppSetting, "notifications")).value)
                notifications._saved.clear()                    # a restart
                await notifications.load(s)
            assert await told() == ("Authorization", "Bearer tk_verysecret")
            # the page saves without it, and so does a page from before tokens
            for again in ({"auth": "bearer", "name": "New"}, {}):
                assert (await patch(http, **again)).status_code == 200
                assert await told() == ("Authorization", "Bearer tk_verysecret")
            # another server does not get it, neither saved nor in a test
            away = {"id": "p", "url": "https://evil.example.org/t", "auth": "bearer"}
            assert (await patch(http, **away)).status_code == 400
            assert (await http.post("/api/system/notifications/test", json=away)).status_code == 400
            async with db_mod.session_scope() as s:
                full = await transfer.build_export(s, only=["settings"])
                bare = await transfer.build_export(s, only=["settings"], include_secrets=False)
            assert "verysecret" in str(full) and "verysecret" not in str(bare)
            await http.post("/api/transfer/import", json={"document": bare})
            assert await told() == ("Authorization", "Bearer tk_verysecret")
            assert (await patch(http, auth="none")).status_code == 200
            assert await told() is None
            # a file from elsewhere without the token: said plainly, and nothing else is blocked
            await http.post("/api/transfer/import", json={"document": bare})
            full["sections"]["settings"][0]["value"]["channels"][0]["secret"] = ""
            await http.post("/api/transfer/import", json={"document": full})
            assert await notifications.notify("test", "T") is False
            assert "missing" in notifications.status("p")["error"]
            assert (await patch(http, auth="bearer", enabled=False)).status_code == 200

    run_app(monkeypatch, scenario)


@pytest.mark.parametrize("given,header", [
    ({"auth": "basic", "auth_name": "me", "secret": "zażółć"}, ("Authorization", "Basic bWU6emHFvMOzxYLEhw==")),
    ({"auth": "header", "auth_name": "X-Api-Key", "secret": "k"}, ("X-Api-Key", "k"))])
def test_a_login_and_an_own_header(given, header):
    assert notifications.auth_header(notifications.from_form({"url": A, **given})) == header


@pytest.mark.parametrize("given", [
    {"auth": "bearer"}, {"auth": "bearer", "secret": "a\r\nX: y"}, {"auth": "bearer", "secret": "ż"},
    {"auth": "basic", "secret": "x"}, {"auth": "basic", "auth_name": "a:b", "secret": "x"},
    {"auth": "header", "auth_name": "Host", "secret": "x"},
    {"auth": "header", "auth_name": "X: y", "secret": "x"}])
def test_what_cannot_be_sent_is_refused(given):
    with pytest.raises(ValueError):
        notifications.from_form({"url": A, **given})


def test_a_redirect_does_not_carry_the_token_away():
    """Against real servers: the first one wants a token and sends the app on to the second."""
    seen = []

    class Server(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(302 if self.headers.get("Authorization") else 401)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        address = f"http://127.0.0.1:{server.server_port}/hook"
        REAL_POST(address, {}, ("Authorization", "Bearer t"))
        assert seen == [("/hook", "Bearer t"), ("/elsewhere", None)]
        with pytest.raises(urllib.error.HTTPError, match="401"):
            REAL_POST(address, {})
    finally:
        server.shutdown()
        server.server_close()


# ------------------------------------------------------------------ rules
def test_the_closest_rule_wins(app_env, monkeypatch):
    async def scenario(*_):
        await make_agent(app_env, "A")
        flow = await make_flow("F", line(script("one")))
        async with db_mod.session_scope() as s:
            project = (await s.get(Flow, flow)).project_id
        async with client() as http:
            async def put(kind, ident, rule):
                answer = await http.put(f"/api/notify-rules/{kind}/{ident}", json=rule)
                assert answer.status_code == 200, answer.text
                return answer.json()
            await put("project", project, {"start": True, "channels": ["b"]})
            await put("flow", flow, {"channels": ["c"], "end": "failed"})
            out = (await http.get(f"/api/notify-rules/flow/{flow}")).json()
            assert out["rule"] == {"channels": ["c"], "end": "failed"}
            assert out["inherited"]["channels"] == ["b"] and out["inherited"]["start"] is True
            assert [c["id"] for c in out["channels"]] == ["a", "b", "c"] and "url" not in out["channels"][0]
            run_id = await run(http, flow, notify={"end": "always"})
            await over(run_id)
            async with db_mod.session_scope() as s:
                rule = await notify_rules.in_force(s, "run", await s.get(FlowRun, run_id))
            assert (rule["start"], rule["end"], rule["channels"]) == (True, "always", ["c"])
            # an empty rule is no row: back to the level above
            await put("flow", flow, {})
            async with db_mod.session_scope() as s:
                assert await s.get(NotifyRule, ("flow", flow)) is None
            assert (await http.get("/api/notify-rules/flow/nope")).status_code == 404
            assert (await http.get(f"/api/notify-rules/word/{flow}")).status_code == 404
            # a deleted flow leaves nothing behind
            await put("flow", flow, {"start": True})
            assert (await http.delete(f"/api/flows/{flow}")).status_code < 300
            async with db_mod.session_scope() as s:
                left = (await s.execute(sa.select(NotifyRule.entity_type))).scalars().all()
            assert left == ["project"]

    run_app(monkeypatch, scenario)


def test_a_channel_switched_off_never_hides_a_question():
    use()
    notifications._saved["channels"][1]["enabled"] = False
    rule = notify_rules.merge({"decision_channels": ["b"]})
    assert notify_rules._for_decision(rule) is None            # None = every channel
    assert notify_rules._for_decision(rule, ["c"]) == ["c"]


# ------------------------------------------------------------------ runs and steps
def test_by_default_only_the_end_of_a_run_is_told(app_env, monkeypatch, sent):
    async def scenario(*_):
        await make_agent(app_env, "A")
        flow = await make_flow("F", line(script("one"), script("two")))
        async with client() as http:
            await over(await run(http, flow))
        assert kinds(sent) == kinds(sent, "b") == ["flow.finished"]
        assert "2 of 2 steps done" in sent[0][1]["data"]["message"]

    run_app(monkeypatch, scenario)


def test_a_run_can_tell_its_start_and_every_step(app_env, monkeypatch, sent):
    async def scenario(*_):
        await make_agent(app_env, "A")
        flow = await make_flow("F", line(script("one"), script("two", "echo broken >&2; exit 3")))
        async with client() as http:
            await over(await run(http, flow, notify={
                "start": True, "step_start": True, "step_end": "always",
                "channels": ["a"], "step_channels": ["b"]}))
        assert kinds(sent) == ["flow.started", "flow.finished"]
        assert sent[0][1]["kind"] == "flow.started"             # in the order it happened
        assert set(kinds(sent, "b")) == {"step.update"} and not kinds(sent, "c")
        lines = [(s["key"], s["event"]) for w, b in sent if w == "b" for s in b["data"]["steps"]]
        assert lines == [("one", "started"), ("one", "succeeded"), ("two", "started"), ("two", "failed")]
        assert sent[-1][1]["data"]["status"] == "failed"

    run_app(monkeypatch, scenario)


def test_a_step_has_the_last_word(app_env, monkeypatch, sent):
    async def scenario(*_):
        await make_agent(app_env, "A")
        graph = line(script("one", notify={"start": True, "end": "always", "channels": ["c"]}),
                     script("two", notify={"end": "never"}))
        async with client() as http:
            made = await http.post("/api/flows", json={"name": "F", **graph})
            assert made.status_code < 300, made.text
            kept = {n["key"]: n.get("notify") for n in made.json()["graph"]["nodes"]}
            assert kept["one"] == {"start": True, "end": "always", "channels": ["c"]}
            await over(await run(http, made.json()["id"], notify={"end": "never"}))
            assert kinds(sent, "a") == [] and set(kinds(sent, "c")) == {"step.update"}
            sent.clear()
            await over(await run(http, made.json()["id"], notify={"end": "never", "step_end": "always"}))
            assert {s["key"] for _, b in sent for s in b["data"]["steps"]} == {"one"}

    run_app(monkeypatch, scenario)


def test_only_failures_when_asked(app_env, monkeypatch, sent):
    async def scenario(*_):
        await make_agent(app_env, "A")
        good, bad = [await make_flow(n, line(script("one", cmd)))
                     for n, cmd in (("Good", "true"), ("Bad", "exit 1"))]
        async with client() as http:
            await over(await run(http, good, notify={"end": "failed", "step_end": "failed"}))
            assert sent == []
            await over(await run(http, bad, notify={"end": "failed", "step_end": "failed"}))
        assert kinds(sent) == ["step.update", "flow.finished"]

    run_app(monkeypatch, scenario)


def test_a_sub_flow_says_nothing_of_its_own(app_env, monkeypatch, sent):
    async def scenario(*_):
        await make_agent(app_env, "A")
        inner = await make_flow("Inner", line(script("in")))
        outer = await make_flow("Outer", line(
            {"key": "sub", "kind": "subflow", "label": "Sub", "flow_id": inner}))
        async with client() as http:
            await http.put(f"/api/notify-rules/flow/{inner}", json={"start": True, "step_end": "always"})
            await over(await run(http, outer, notify={"start": True, "step_end": "always"}))
        assert kinds(sent) == ["flow.started", "step.update", "flow.finished"]
        assert all("Inner" not in body["title"] for _, body in sent)

    run_app(monkeypatch, scenario)


def test_the_start_is_told_again_after_a_rerun_but_not_after_a_restart(app_env, monkeypatch, sent):
    async def scenario(_queue, supervisor):
        await make_agent(app_env, "A")
        flow = await make_flow("F", line(script("one"), script("two", "sleep 2")))
        async with client() as http:
            run_id = await run(http, flow, notify={"start": True, "step_start": True})

            async def second_works():
                async with db_mod.session_scope() as s:
                    return (await s.execute(sa.select(NodeRun.status).where(
                        NodeRun.flow_run_id == run_id, NodeRun.node_key == "two"))).scalar() == "running"
            await until(second_works)
            await settle()
            await supervisor.stop()                             # the app goes down and comes back
            again = engine_mod.FlowSupervisor()
            for name in ("app.flows.engine", "app.api.routes.flows"):
                monkeypatch.setattr(f"{name}.supervisor", again)
            again.launch(run_id)
            await over(run_id)
            assert kinds(sent).count("flow.started") == 1
            # the step that was cut off begins once more, and that is told
            assert [x["key"] for w, b in sent if w == "a" and b["kind"] == "step.update"
                    for x in b["data"]["steps"]] == ["one", "two", "two"]
            sent.clear()
            answer = await http.post(f"/api/flow-runs/{run_id}/rerun", json={"node_key": "one"})
            assert answer.status_code < 300, answer.text
            await over(run_id)
            assert kinds(sent)[0] == "flow.started" and kinds(sent)[-1] == "flow.finished"
            await again.stop()

    run_app(monkeypatch, scenario)


def test_a_step_channel_gets_the_question(app_env, monkeypatch, sent):
    async def scenario(*_):
        await make_agent(app_env, "A")
        flow = await make_flow("F", line(
            {"key": "gate", "kind": "approval", "label": "Ship", "notify": {"channels": ["b"]}},
            script("one")))
        async with client() as http:
            run_id = await run(http, flow, notify={"end": "never", "decision_channels": ["c"]})
            await until(lambda: sent)
            await settle()
            assert [w for w, _ in sent] == ["b"] and "/a/" in sent[0][1]["url"]
            await http.post(sent[0][1]["url"].removeprefix(settings.base_url), data={"decision": "yes"})
            assert await over(run_id) == "succeeded"

    run_app(monkeypatch, scenario)


def test_a_plan_is_told_once_and_its_flows_as_they_say(app_env, monkeypatch, sent):
    async def scenario(*_):
        await make_agent(app_env, "A")
        flows = [await make_flow(n, line(script("one"))) for n in ("First", "Second")]
        for flow_id, rule in zip(flows, ({"end": "never"}, {"start": True}), strict=True):
            async with client() as http:
                await http.put(f"/api/notify-rules/flow/{flow_id}", json=rule)
        async with db_mod.session_scope() as s:
            chain = FlowChain(name="Night", steps=[{"flow_id": i} for i in flows])
            s.add(chain)
            await s.flush()
            chain_id = chain.id
        async with client() as http:
            await http.put(f"/api/notify-rules/plan/{chain_id}", json={"start": True})
            answer = await http.post(f"/api/flow-chains/{chain_id}/run", json={
                "notify": {"step_end": "always", "channels": ["a"]}})
            assert answer.status_code < 300, answer.text
            await over(answer.json()["plan_run_id"], PlanRun)
        assert [b["title"] for w, b in sent if w == "a" and b["kind"] != "step.update"] == [
            "Plan «Night» started", "«Night» → «Second» started", "«Night» → «Second» succeeded",
            "Plan «Night» succeeded"]
        assert kinds(sent)[-1] == "plan.finished" and not kinds(sent, "b")
        assert "«Night» → «First»" in next(b["title"] for _, b in sent if b["kind"] == "step.update")

    run_app(monkeypatch, scenario)


def test_an_answer_in_a_chat_is_told_when_asked(app_env, monkeypatch, sent):
    async def scenario(*_):
        agent = await make_agent(app_env, "Coder")
        async with db_mod.session_scope() as s:
            chat = ChatSession(agent_id=agent, title="Login", working_dir=str(app_env / "project"))
            s.add(chat)
            await s.flush()
            chat_id = chat.id
        async with client() as http:
            async def ask():
                made = await http.post(f"/api/sessions/{chat_id}/turns", json={"prompt": "hello"})
                assert made.status_code < 300, made.text
                while True:
                    turns = (await http.get(f"/api/sessions/{chat_id}/turns")).json()
                    turns = turns["turns"] if isinstance(turns, dict) else turns
                    if all(t["status"] not in ("queued", "running") for t in turns):
                        return await settle()
                    await asyncio.sleep(0.05)
            await ask()
            assert sent == []
            await http.put(f"/api/notify-rules/session/{chat_id}",
                           json={"chat_end": "always", "channels": ["b"]})
            await ask()
        assert [(w, b["kind"], b["title"]) for w, b in sent] == [
            ("b", "chat.answered", "Answer ready: Login")]

    run_app(monkeypatch, scenario)


# ------------------------------------------------------------------ merging from the message
def git(*args: str, cwd) -> str:
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.org", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _repo(path) -> None:
    git("init", "-q", "-b", "main", cwd=path)
    (path / "a.txt").write_text("one\n")
    git("add", ".", cwd=path)
    git("commit", "-qm", "first", cwd=path)


def test_a_run_is_merged_from_the_link_in_its_message(app_env, monkeypatch, sent):
    project = app_env / "project"
    _repo(project)

    async def scenario(*_):
        await make_agent(app_env, "A")
        flow = await make_flow("F", line(script("one", "echo \"$(date +%N) two\" > a.txt")),
                               target_branch="main")
        async with client() as http:
            async def ready() -> tuple[str, str]:
                sent.clear()
                run_id = await run(http, flow, isolate=True)
                assert await over(run_id) == "succeeded"
                assert kinds(sent) == ["flow.ready_to_merge"], sent
                return run_id, sent[0][1]["url"].removeprefix(settings.base_url)
            run_id, path = await ready()
            page = (await http.get(path)).text
            assert "Merge into main" in page and "a.txt" in page and ">Merge<" in page
            assert 'value="no"' not in page and 'name="note"' not in page
            # unsaved work in the project is not pushed aside by a tap on a phone
            (project / "mine.txt").write_text("draft")
            assert "unsaved changes" in (await http.post(path, data={"decision": "yes"})).text
            assert (project / "mine.txt").exists() and "two" not in (project / "a.txt").read_text()
            (project / "mine.txt").unlink()
            assert (await http.post(path, data={"decision": "yes"})).status_code == 303
            assert "Merged." in (await http.get(path)).text and "two" in (project / "a.txt").read_text()
            head = git("rev-parse", "HEAD", cwd=project)
            await http.post(path, data={"decision": "yes"})     # a second tap merges nothing
            assert git("rev-parse", "HEAD", cwd=project) == head

            run_id, path = await ready()
            (project / "a.txt").write_text("mine\n")
            git("commit", "-qam", "meanwhile", cwd=project)
            assert "has changed since" in (await http.get(path)).text
            answer = (await http.post(path, data={"decision": "yes"})).text
            assert "nothing was merged" in answer and "a.txt" in answer
            assert git("status", "--porcelain", cwd=project) == ""
            assert (project / "a.txt").read_text() == "mine\n"
            async with db_mod.session_scope() as s:
                assert (await s.get(FlowRun, run_id)).git_status == "ready-to-merge"
            assert (await http.get(link_for("merge_run", "nope").removeprefix(
                settings.base_url))).status_code == 404

    run_app(monkeypatch, scenario)
