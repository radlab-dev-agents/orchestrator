"""Outbound notifications: the channels set in Settings (or the one in `NOTIFY_WEBHOOK_URL`).

A channel is an address the app POSTs to: an ntfy topic, a Slack or Discord webhook, or
anything that takes JSON. This module knows the channels and how to speak to each; what is
told, and through which of them, is decided in `services/notify_rules.py`.

What waits for a decision carries a link of its own (`services/decide_links.py`): it opens on
a phone and shows what is asked, with the buttons to answer. Whoever has that link can answer,
so a channel gets it only when it is allowed to (`answer`); the others get a link to the app.

No channel disables everything. A failing receiver is logged, remembered for the Settings page
and swallowed: a notification must never break the run that triggered it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Iterable
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

from ..config import settings
from ..models import AppSetting, new_id
from .secretbox import decrypt, seal

log = logging.getLogger("syqenza.notify")

TIMEOUT_S = 8.0
RETRY_MAX_S = 20.0                      # how long a "too many messages" answer is waited out
KEY = "notifications"
FORMATS = ("auto", "json", "ntfy", "slack", "discord")
ENV_CHANNEL = "env"                     # the id of the address from .env

_saved: dict = {}                       # what Settings stored, addresses readable; {} = only .env
_status: dict[str, dict] = {}           # channel id -> {at, error}: its last message
_background: set[asyncio.Task] = set()  # kept here, or the loop may drop a running task
_lines: dict[str, tuple] = {}           # channel id -> (loop, lock): one message at a time


# --------------------------------------------------------------------------- #
#  The channels
# --------------------------------------------------------------------------- #
def _readable(value: dict) -> dict:
    """The stored settings with the addresses decrypted. One that cannot be read is left empty."""
    channels = []
    for item in value.get("channels") or []:
        try:
            url = decrypt(item.get("url") or "")
        except ValueError:
            url = ""
        channels.append({**item, "url": url})
    return {**value, **({"channels": channels} if "channels" in value else {})}


async def load(db) -> None:
    """Read the stored settings into memory (once, at startup)."""
    row = await db.get(AppSetting, KEY)
    _saved.clear()
    _saved.update(_readable((row.value or {}) if row else {}))


async def save(db, channels: list[dict], rule: dict) -> None:
    """Store the channels (addresses encrypted) and the general rule."""
    row = await db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY, value={})
        db.add(row)
    clean = [_channel(item) for item in channels]
    row.value = {"channels": [{**item, "url": seal(item["url"])} for item in clean],
                 "rule": rule}
    await db.flush()
    _saved.clear()
    _saved.update({"channels": clean, "rule": rule})
    for gone in set(_status) - {item["id"] for item in clean}:
        _status.pop(gone, None)


def _channel(item: dict) -> dict:
    url = (item.get("url") or "").strip()
    fmt = item.get("format") if item.get("format") in FORMATS else "auto"
    return {"id": item.get("id") or new_id(), "name": (item.get("name") or "").strip()
            or default_name(url, fmt), "url": url, "format": fmt,
            "enabled": item.get("enabled") is not False,
            "answer": bool(item.get("answer", True)), "buttons": bool(item.get("buttons"))}


def default_name(url: str, fmt: str = "auto") -> str:
    kind = detect_format(url) if fmt == "auto" else fmt
    return {"ntfy": "ntfy", "slack": "Slack", "discord": "Discord"}.get(
        kind, urlsplit(url).hostname or "Webhook")


def channels() -> list[dict]:
    """Every channel, switched off ones included: Settings first, then the environment."""
    if "channels" in _saved:
        return list(_saved["channels"])
    if "url" in _saved:                 # saved when there was only one address
        url, fmt, ident = (_saved.get("url") or "").strip(), _saved.get("format") or "auto", "first"
    else:
        url, fmt, ident = (settings.notify_webhook_url or "").strip(), "auto", ENV_CHANNEL
    return [_channel({"id": ident, "url": url, "format": fmt})] if url else []


def general_rule() -> dict:
    return dict(_saved.get("rule") or {})


def chosen(ids: Iterable[str] | None = None) -> list[dict]:
    """The channels that are on, of these ids (None = of all)."""
    wanted = None if ids is None else set(ids)
    return [c for c in channels() if c["enabled"] and c["url"]
            and (wanted is None or c["id"] in wanted)]


def status(channel_id: str) -> dict | None:
    """{at, error} of the last message since the start of the app; "" = it went out."""
    return _status.get(channel_id)


# --------------------------------------------------------------------------- #
#  Speaking to a receiver
# --------------------------------------------------------------------------- #
def detect_format(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if host == "hooks.slack.com":
        return "slack"
    if host in ("discord.com", "discordapp.com") and "/api/webhooks/" in url:
        return "discord"
    if host.split(".")[0] == "ntfy":
        return "ntfy"
    return "json"


def _slack_text(text: str) -> str:
    """Names of steps and errors are not markup: `<!channel>` in one must not call everybody."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_LABELS = {"approval.pending": "Decide", "flow.ready_to_merge": "Review & merge",
           "plan.ready_to_merge": "Review & merge"}


def build(url: str, fmt: str, payload: dict, buttons: list[dict] | None = None) -> tuple[str, dict]:
    """The address and the body in the shape the receiver understands.

    `buttons` ([{label, decision}]) answer from inside an ntfy message, without opening the page.
    """
    fmt = detect_format(url) if fmt == "auto" else fmt
    text = str((payload["data"] or {}).get("message")
               or (payload["data"] or {}).get("reason") or "").strip()
    title, link, kind = payload["title"], payload["url"], payload["kind"]
    if fmt == "slack":
        return url, {"text": "\n".join(p for p in (
            f"*{_slack_text(title)}*", _slack_text(text), f"<{link}|Open>") if p)}
    if fmt == "discord":
        body = "\n".join(p for p in (f"**{title}**", text) if p)
        return url, {"content": f"{body[:1900 - len(link)]}\n{link}",
                     "allowed_mentions": {"parse": []}}
    if fmt == "ntfy":
        # ntfy takes JSON at its root, with the topic inside the body.
        parts = urlsplit(url)
        base, _, topic = parts.path.rstrip("/").rpartition("/")
        root = urlunsplit((parts.scheme, parts.netloc, base + "/", parts.query, ""))
        actions = [{"action": "view", "label": _LABELS.get(kind, "Open"), "url": link}]
        actions += [{"action": "http", "label": b["label"], "url": link, "method": "POST",
                     "headers": {"Content-Type": "application/x-www-form-urlencoded"},
                     "body": f"decision={b['decision']}", "clear": True} for b in buttons or []]
        priority = 4 if kind == "approval.pending" else 2 if kind == "step.update" else 3
        return root, {"topic": topic, "title": title, "message": (text or title)[:3500],
                      "click": link, "priority": priority, "actions": actions}
    return url, payload


def _post(address: str, body: dict) -> None:
    request = urllib.request.Request(
        address, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "agent-orchestrator"},
        method="POST")
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        if not 200 <= response.status < 300:
            raise urllib.error.HTTPError(address, response.status, "bad status",
                                         response.headers, None)


def _retry_after(exc: Exception) -> float | None:
    """Seconds to wait when the receiver says "too many messages", None for anything else."""
    if not isinstance(exc, urllib.error.HTTPError) or exc.code != 429:
        return None
    try:
        return min(RETRY_MAX_S, max(0.5, float(exc.headers.get("Retry-After") or 2)))
    except ValueError:
        return 2.0


def _line(channel_id: str) -> asyncio.Lock:
    """Messages of one channel go out one after another, in the order they came."""
    loop = asyncio.get_running_loop()
    known = _lines.get(channel_id)
    if known is None or known[0] is not loop:
        known = _lines[channel_id] = (loop, asyncio.Lock())
    return known[1]


async def deliver(channel: dict, kind: str, title: str, data: dict | None = None, link: str = "",
                  app_link: str = "", buttons: list[dict] | None = None) -> str:
    """POSTs one message to one channel. Returns "" on success, or why it did not go out.

    `link` may be a permission to decide; a channel that is not trusted with it gets `app_link`.
    """
    trusted = channel["answer"] or not app_link
    address, body = build(channel["url"], channel["format"], {
        "kind": kind,                    # see the table in README, "Outbound notifications"
        "title": title,
        "app": "Syqenza",
        "at": datetime.now(UTC).isoformat(),
        "url": (link if trusted else app_link) or settings.base_url,
        "data": data or {},
    }, buttons if trusted and channel["buttons"] else None)
    async with _line(channel["id"]):
        error = ""
        for last in (False, True):
            try:
                # stdlib only (no httpx in requirements) — a blocking socket is fine in a worker
                # thread; the timeout keeps a dead receiver waiting at most TIMEOUT_S seconds.
                await asyncio.to_thread(_post, address, body)
                error = ""
                break
            except Exception as exc:  # noqa: BLE001 — a notification never breaks a run
                # URLError wraps the real reason: "Connection refused", a timeout, a bad name.
                reason = getattr(exc, "reason", None) if not isinstance(
                    exc, urllib.error.HTTPError) else None
                error = getattr(reason, "strerror", None) or str(reason or exc) or type(exc).__name__
                wait = _retry_after(exc)
                if wait is None or last:
                    break
                await asyncio.sleep(wait)
    _status[channel["id"]] = {"at": datetime.now(UTC).isoformat(), "error": error}
    if error:
        # The address is a secret of its own (a topic, a webhook key): only its host is logged.
        log.warning("notification %s to %s failed: %s", kind,
                    urlsplit(channel["url"]).hostname, error)
    return error


async def notify(kind: str, title: str, data: dict | None = None, link: str = "", *,
                 channels: Iterable[str] | None = None, app_link: str = "",
                 buttons: list[dict] | None = None) -> bool:
    """One message to every channel meant (ids; None = all that are on), side by side."""
    targets = chosen(channels)
    errors = await asyncio.gather(*(deliver(c, kind, title, data, link, app_link, buttons)
                                    for c in targets))
    return bool(targets) and not any(errors)


def soon(work) -> None:
    """Run a coroutine beside whoever tells: a slow receiver must not hold up a run."""
    async def guarded() -> None:
        try:
            await work
        except Exception:
            log.exception("a notification could not be prepared")
    task = asyncio.create_task(guarded())
    _background.add(task)
    task.add_done_callback(_background.discard)


def notify_soon(kind: str, title: str, data: dict | None = None, link: str = "", **how) -> None:
    """`notify` without waiting."""
    if chosen(how.get("channels")):
        soon(notify(kind, title, data, link, **how))


async def drain(timeout: float = 3.0) -> None:
    """Before the app stops: let out what is already on its way."""
    loop = asyncio.get_running_loop()
    mine = [t for t in _background if t.get_loop() is loop]
    if mine:
        await asyncio.wait(mine, timeout=timeout)
