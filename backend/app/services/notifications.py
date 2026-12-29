"""Outbound notifications: one address, set in Settings (or `NOTIFY_WEBHOOK_URL`).

The app POSTs to it when something a human usually wants to know about happens:

  * something waits for a decision — an approval step of a flow, a tool call, a merge,
  * a flow run finished (any status),
  * a plan run finished (any status).

What waits for a decision carries a link of its own (`services/decide_links.py`): it
opens on a phone and shows what is asked, with the buttons to answer.

An empty address disables everything. A failing receiver is logged and swallowed: a
notification must never break the run that triggered it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

from ..config import settings
from ..models import AppSetting

log = logging.getLogger("syqenza.notify")

TIMEOUT_S = 8.0
KEY = "notifications"
FORMATS = ("auto", "json", "ntfy", "slack", "discord")

_saved: dict = {}                       # what Settings stored; {} = only the environment
_background: set[asyncio.Task] = set()  # kept here, or the loop may drop a running task


async def load(db) -> None:
    """Read the stored settings into memory (once, at startup)."""
    row = await db.get(AppSetting, KEY)
    _saved.clear()
    _saved.update((row.value or {}) if row else {})


async def save(db, url: str, fmt: str) -> None:
    row = await db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY, value={})
        db.add(row)
    row.value = {"url": url, "format": fmt}
    await db.flush()
    _saved.clear()
    _saved.update(row.value)


def target() -> tuple[str, str]:
    """(address, format) in force: Settings first, then the environment."""
    if "url" in _saved:
        return (_saved.get("url") or "").strip(), _saved.get("format") or "auto"
    return (settings.notify_webhook_url or "").strip(), "auto"


def detect_format(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if host == "hooks.slack.com":
        return "slack"
    if host in ("discord.com", "discordapp.com") and "/api/webhooks/" in url:
        return "discord"
    if host.split(".")[0] == "ntfy":
        return "ntfy"
    return "json"


def build(url: str, fmt: str, payload: dict) -> tuple[str, dict]:
    """The address and the body in the shape the receiver understands."""
    fmt = detect_format(url) if fmt == "auto" else fmt
    text = str((payload["data"] or {}).get("message")
               or (payload["data"] or {}).get("reason") or "").strip()
    title, link = payload["title"], payload["url"]
    if fmt == "slack":
        return url, {"text": "\n".join(p for p in (f"*{title}*", text, f"<{link}|Open>") if p)}
    if fmt == "discord":
        return url, {"content": "\n".join(p for p in (f"**{title}**", text, link) if p)[:1900]}
    if fmt == "ntfy":
        # ntfy takes JSON at its root, with the topic inside the body.
        parts = urlsplit(url)
        base, _, topic = parts.path.rstrip("/").rpartition("/")
        root = urlunsplit((parts.scheme, parts.netloc, base + "/", parts.query, ""))
        waiting = payload["kind"] == "approval.pending"
        return root, {"topic": topic, "title": title, "message": text or title, "click": link,
                      "priority": 4 if waiting else 3,
                      "actions": [{"action": "view", "label": "Decide" if waiting else "Open",
                                   "url": link}]}
    return url, payload


async def send(kind: str, title: str, data: dict | None = None, link: str = "") -> str:
    """POSTs one notification. Returns "" on success, or why it did not go out."""
    url, fmt = target()
    if not url:
        return "no address is set"
    address, body = build(url, fmt, {
        "kind": kind,                    # approval.pending | flow.finished | plan.finished
        "title": title,
        "app": "Syqenza",
        "at": datetime.now(UTC).isoformat(),
        "url": link or settings.base_url,
        "data": data or {},
    })

    def _post() -> None:
        request = urllib.request.Request(
            address, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "User-Agent": "agent-orchestrator"},
            method="POST")
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            if not 200 <= response.status < 300:
                raise urllib.error.HTTPError(address, response.status, "bad status",
                                             response.headers, None)

    try:
        # stdlib only (no httpx in requirements) — a blocking socket is fine in
        # a worker thread; the timeout above keeps a dead receiver waiting at
        # most TIMEOUT_S seconds.
        await asyncio.to_thread(_post)
        return ""
    except Exception as exc:  # noqa: BLE001 — a notification never breaks a run
        # The address is a secret of its own (a topic, a webhook key): only its host is logged.
        log.warning("notification %s to %s failed: %s", kind, urlsplit(url).hostname, exc)
        return str(exc) or type(exc).__name__


async def notify(kind: str, title: str, data: dict | None = None, link: str = "") -> bool:
    """`send`, for callers that only need to know whether it went out."""
    return not await send(kind, title, data, link)


def notify_soon(kind: str, title: str, data: dict | None = None, link: str = "") -> None:
    """`notify` without waiting: a slow receiver must not hold up whoever asks a human."""
    if not target()[0]:
        return
    task = asyncio.create_task(notify(kind, title, data, link))
    _background.add(task)
    task.add_done_callback(_background.discard)
