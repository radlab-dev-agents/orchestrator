"""Outbound notifications: one webhook, JSON payloads, nothing to configure per flow.

Set `NOTIFY_WEBHOOK_URL` (Slack/Discord/ntfy/generic receiver) and the app POSTs a
small JSON document when something a human usually wants to know about happens:

  * an approval card is waiting for a decision,
  * a flow run finished (any status),
  * a plan run finished (any status).

An empty URL disables everything — the feature costs nothing when off. A failing
webhook is logged and swallowed: a notification must never break the run that
triggered it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
from datetime import UTC, datetime

from ..config import settings

log = logging.getLogger("orchestrator.notify")

TIMEOUT_S = 8.0


async def notify(kind: str, title: str, data: dict | None = None) -> bool:
    """POSTs one notification. Returns True when the receiver answered 2xx."""
    url = (settings.notify_webhook_url or "").strip()
    if not url:
        return False
    payload = {
        "kind": kind,                    # approval.pending | flow.finished | plan.finished
        "title": title,
        "app": "Agent Orchestrator",
        "at": datetime.now(UTC).isoformat(),
        "url": settings.base_url,
        "data": data or {},
    }

    def _post() -> None:
        request = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "User-Agent": "agent-orchestrator"},
            method="POST")
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            if not 200 <= response.status < 300:
                raise urllib.error.HTTPError(url, response.status, "bad status",
                                             response.headers, None)

    try:
        # stdlib only (no httpx in requirements) — a blocking socket is fine in
        # a worker thread; the timeout above keeps a dead receiver waiting at
        # most TIMEOUT_S seconds.
        await asyncio.to_thread(_post)
        return True
    except Exception as exc:  # noqa: BLE001 — a notification never breaks a run
        log.warning("notification %s to %s failed: %s", kind, url, exc)
        return False
