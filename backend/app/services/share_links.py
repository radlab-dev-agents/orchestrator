"""A link to one flow for somebody on the same network, for a few minutes.

The app itself stays on this computer. A link opens a small listener of its own on
`SYQENZA_SHARE_PORT`, which knows one thing: the flow, as a file (`services/gallery.py`:
without agents, keys and files), at an address nobody guesses. It closes when the flow has
been fetched, when the time is up, or when the user says so. Kept in memory only.
"""
from __future__ import annotations

import asyncio
import errno
import hmac
import ipaddress
import json
import logging
import re
import secrets
import socket
from dataclasses import dataclass, field
from datetime import timedelta

from ..config import settings
from ..models import utcnow

log = logging.getLogger("syqenza.share")

MAX_MINUTES = 60
MAX_CONNECTIONS = 32
HEAD_BYTES = 8192
PATIENCE_S = 10
# Nothing is sent to these: asking the system how it would get there tells the address this
# computer has in that network (the internet, private ranges, a VPN such as Tailscale).
_ROUTES = ("192.0.2.1", "192.168.255.254", "10.255.255.254", "172.31.255.254", "100.100.100.100")


class ShareError(Exception):
    """The link could not be opened; the message says why."""


@dataclass
class Link:
    flow_id: str
    path: str
    body: bytes
    until: str                                # ISO time it ends at
    addresses: list[str]
    state: str = "open"                       # open | fetched | expired | stopped
    fetched_by: str = ""
    sending: bool = False
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)

    def out(self) -> dict:
        return {"state": self.state, "until": self.until, "fetched_by": self.fetched_by,
                "links": [f"http://{host}:{settings.share_port}{self.path}" for host in self.addresses]
                if self.state == "open" else []}


_links: dict[str, Link] = {}                  # flow id -> its last link
_server: asyncio.Server | None = None
_bound: list[str] = []
_connections = 0


def addresses() -> list[str]:
    """The addresses of this computer in its networks, the usual one first."""
    found: list[str] = []
    for target in _ROUTES:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            try:
                probe.connect((target, 9))
                address = probe.getsockname()[0]
            except OSError:                   # no way there
                continue
        ip = ipaddress.ip_address(address)
        if address not in found and not (ip.is_loopback or ip.is_unspecified):
            found.append(address)
    return found


async def open_link(flow_id: str, document: dict, minutes: int) -> dict:
    """A new link to this flow; the one it had stops working."""
    close_link(flow_id)
    await _listen()
    slug = re.sub(r"[^a-z0-9]+", "-", str(document.get("name") or "").lower()).strip("-")[:60] or "flow"
    link = Link(flow_id=flow_id, path=f"/{secrets.token_urlsafe(24)}/{slug}.flow.json",
                body=json.dumps(document, ensure_ascii=False).encode(),
                until=(utcnow() + timedelta(minutes=minutes)).isoformat(), addresses=list(_bound))
    link.timer = asyncio.get_running_loop().call_later(minutes * 60, _end, link, "expired")
    _links[flow_id] = link
    return link.out()


def current(flow_id: str) -> dict | None:
    link = _links.get(flow_id)
    return link.out() if link else None


def close_link(flow_id: str) -> None:
    if link := _links.get(flow_id):
        _end(link, "stopped")


def stop_all() -> None:
    for link in _links.values():
        _end(link, "stopped")
    _links.clear()


def _end(link: Link, state: str) -> None:
    if link.state != "open":
        return
    link.state = state
    link.body = b""
    if link.timer:
        link.timer.cancel()
    _stop_if_idle()


def _stop_if_idle() -> None:
    global _server
    if _server is not None and not any(link.state == "open" for link in _links.values()):
        _server.close()
        _server = None
        _bound.clear()


async def _listen() -> None:
    global _server
    if _server is not None and _server.is_serving():
        return
    found = await asyncio.to_thread(addresses)
    if not found:
        raise ShareError("this computer is not connected to any network")
    try:
        _server = await asyncio.start_server(_serve, host=found, port=settings.share_port, limit=HEAD_BYTES)
    except OSError as exc:
        taken = exc.errno == errno.EADDRINUSE
        raise ShareError(f"port {settings.share_port} is taken by another program. Set a free one as "
                         "SYQENZA_SHARE_PORT in .env" if taken
                         else f"could not open port {settings.share_port}: {exc.strerror or exc}") from exc
    _bound[:] = found
    log.info("sharing a flow on %s, port %s", ", ".join(found), settings.share_port)


def _find(target: bytes) -> Link | None:
    return next((link for link in _links.values() if link.state == "open"
                 and hmac.compare_digest(link.path.encode(), target)), None)


def _answer(status: str, body: bytes, extra: str = "") -> bytes:
    return (f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\n{extra}"
            "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
            "Connection: close\r\n\r\n").encode()


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    global _connections
    link, done = None, False
    _connections += 1
    try:
        if _connections > MAX_CONNECTIONS:
            return
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), PATIENCE_S)
        method, target = [*head.split(b"\r\n", 1)[0].split(b" "), b"", b""][:2]
        found = _find(target)
        if found is None or found.sending or method not in (b"GET", b"HEAD"):
            body = b"There is no flow here, or it has been fetched already.\n"
            writer.write(_answer("404 Not Found", body, "Content-Type: text/plain\r\n")
                         + (b"" if method == b"HEAD" else body))
            await asyncio.wait_for(writer.drain(), PATIENCE_S)
            return
        name = found.path.rsplit("/", 1)[1]
        answer = _answer("200 OK", found.body, "Content-Type: application/json\r\n"
                                               f'Content-Disposition: attachment; filename="{name}"\r\n')
        if method == b"HEAD":                 # a look at the link is not a download
            writer.write(answer)
            await asyncio.wait_for(writer.drain(), PATIENCE_S)
            return
        link, link_body = found, found.body
        link.sending = True
        writer.write(answer + link_body)
        await asyncio.wait_for(writer.drain(), PATIENCE_S * 6)
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), PATIENCE_S * 6)
        done = True
    except (TimeoutError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass                                  # the other side went away: the link still works
    finally:
        _connections -= 1
        if link is not None:
            link.sending = False
            if done:
                link.fetched_by = (writer.get_extra_info("peername") or [""])[0]
                _end(link, "fetched")
        writer.close()
