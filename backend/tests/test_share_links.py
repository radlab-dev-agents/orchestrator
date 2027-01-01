"""One flow on the network for a few minutes: nothing else, and only until it is fetched."""
from __future__ import annotations

import asyncio
import json
import socket
from urllib.parse import urlsplit

import pytest
from app.config import settings
from app.services import gallery, share_links
from app_harness import app_env_fixture, make_agent, make_flow, run_app  # noqa: F401
from test_decide_links import client


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setitem(settings.__dict__, "auth_token", "")
    monkeypatch.setitem(settings.__dict__, "lan", False)
    monkeypatch.setitem(settings.__dict__, "share_port", port)
    monkeypatch.setattr(share_links, "addresses", lambda: ["127.0.0.1"])
    share_links._links.clear()
    yield
    share_links._server = None
    share_links._links.clear()


async def ask(path: str, method: str = "GET") -> tuple[int, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", settings.share_port)
    writer.write(f"{method} {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    answer = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    head, _, body = answer.partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), body


async def closed() -> bool:
    for _ in range(50):
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", settings.share_port)
            writer.close()
        except OSError:
            return True
        await asyncio.sleep(0.02)
    return False


async def _flow(app_env, name="Nightly checks") -> str:
    agent = await make_agent(app_env, f"Agent of {name}")
    return await make_flow(name, {"nodes": [{"key": "s", "kind": "agent", "agent_id": agent, "prompt": "Do it"}],
                                  "edges": []})


def test_a_link_gives_the_flow_once_and_nothing_else(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        flow = await _flow(app_env)
        async with client() as http:
            assert (await http.get(f"/api/flows/{flow}/share-link")).json() is None
            link = (await http.post(f"/api/flows/{flow}/share-link", json={"minutes": 5})).json()
            path = urlsplit(link["links"][0]).path
            assert flow not in path and path.endswith("/nightly-checks.flow.json")
            for other in ("/", "/api/flows", f"/api/flows/{flow}/share", path + "x", path.rsplit("/", 1)[0]):
                assert (await ask(other))[0] == 404
            assert (await ask(path, "POST"))[0] == 404
            assert await ask(path, "HEAD") == (200, b"")              # a preview does not use it up
            status, body = await ask(path)
            assert status == 200 and gallery.read(json.loads(body))["name"] == "Nightly checks"
            assert await closed()
            after = (await http.get(f"/api/flows/{flow}/share-link")).json()
            assert (after["state"], after["fetched_by"], after["links"]) == ("fetched", "127.0.0.1", [])

    run_app(monkeypatch, scenario)


def test_the_port_closes_with_the_last_link(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        one, two = await _flow(app_env, "One"), await _flow(app_env, "Two")
        async with client() as http:
            async def share(flow):
                answer = await http.post(f"/api/flows/{flow}/share-link", json={"minutes": 5})
                return urlsplit(answer.json()["links"][0]).path

            first, second = await share(one), await share(two)
            again = await share(one)                                  # a new link replaces the old one
            assert (await ask(first))[0] == 404 and (await ask(again, "HEAD"))[0] == 200
            await http.delete(f"/api/flows/{one}/share-link")
            assert (await ask(again))[0] == 404 and (await ask(second, "HEAD"))[0] == 200
            share_links._end(share_links._links[two], "expired")      # its time is up
            assert await closed()
            assert (await http.get(f"/api/flows/{two}/share-link")).json()["state"] == "expired"

    run_app(monkeypatch, scenario)


def test_a_taken_port_is_explained(app_env, monkeypatch):
    async def scenario(_queue, _supervisor):
        flow = await _flow(app_env)
        with socket.socket() as other:
            other.bind(("127.0.0.1", settings.share_port))
            other.listen()
            async with client() as http:
                answer = await http.post(f"/api/flows/{flow}/share-link", json={})
        assert answer.status_code == 409 and "SYQENZA_SHARE_PORT" in answer.json()["detail"]

    run_app(monkeypatch, scenario)


def test_a_link_of_the_own_network_is_read_after_a_yes_to_that_computer(app_env, monkeypatch):
    asked = []

    def download(address, near=""):
        gallery._public(address, near)
        asked.append(address)
        return json.dumps({"format": "syqenza.flow", "version": 1, "name": "F",
                           "roles": [{"key": "a", "name": "Coder"}], "edges": [],
                           "nodes": [{"key": "s", "kind": "agent", "role": "a", "prompt": "Do it"}]}).encode()

    monkeypatch.setattr(gallery, "_download", download)

    async def scenario(_queue, _supervisor):
        url = "http://192.168.1.10:8081/x/f.flow.json"
        async with client() as http:
            async def look(**body):
                return await http.post("/api/gallery/look", json=body)

            first = await look(url=url)
            assert first.status_code == 409 and first.json()["detail"]["near"] == "192.168.1.10:8081"
            assert (await look(url=url, near="192.168.1.11:8081")).status_code == 409     # a yes to another one
            assert not asked
            seen = await look(url=url, near="192.168.1.10:8081")
            assert seen.status_code == 200 and asked == [url]
            # this computer and the addresses of cloud secrets are not somebody sharing a flow
            for host in ("127.0.0.1:8080", "169.254.169.254:80"):
                answer = await look(url=f"http://{host}/f", near=host)
                assert answer.status_code == 422, answer.text

    run_app(monkeypatch, scenario)


def test_a_yes_to_one_computer_does_not_cover_a_redirect_to_another():
    handler = gallery._CheckedRedirects()
    handler.near = "192.168.1.10:8081"
    request = gallery.urllib.request.Request("http://192.168.1.10:8081/f")
    with pytest.raises(gallery.GalleryError):
        handler.redirect_request(request, None, 302, "Found", {}, "http://192.168.1.1/admin")
