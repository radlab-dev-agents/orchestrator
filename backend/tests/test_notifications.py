"""Outbound webhook notifications (D1).

`NOTIFY_WEBHOOK_URL` points at a local HTTP server that records what it got;
with the setting empty the whole thing is a no-op, and a broken URL must never
take down the run that triggered it.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings
from app.services import notifications as notify_mod


class _Capture(BaseHTTPRequestHandler):
    received: ClassVar[list] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        _Capture.received.append(json.loads(body))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):  # silence the stdlib logger
        pass


@pytest.fixture()
def webhook():
    server = HTTPServer(("127.0.0.1", 0), _Capture)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Capture.received.clear()
    previous = settings.notify_webhook_url
    object.__setattr__(settings, "notify_webhook_url",
                       f"http://127.0.0.1:{server.server_port}/hook")
    yield _Capture.received
    object.__setattr__(settings, "notify_webhook_url", previous)
    server.shutdown()


def test_notify_posts_the_documented_shape(webhook):
    asyncio.run(notify_mod.notify(
        "flow.finished", "Flow «demo» succeeded",
        {"flow_run_id": "f1", "status": "succeeded"}))
    assert len(webhook) == 1
    payload = webhook[0]
    assert payload["kind"] == "flow.finished"
    assert payload["title"] == "Flow «demo» succeeded"
    assert payload["data"] == {"flow_run_id": "f1", "status": "succeeded"}
    assert payload["app"] == "Agent Orchestrator"
    assert payload["at"] and isinstance(payload["url"], str)


def test_empty_url_is_a_noop():
    previous = settings.notify_webhook_url
    object.__setattr__(settings, "notify_webhook_url", "")
    try:
        asyncio.run(notify_mod.notify("approval.pending", "x", {}))   # no raise
    finally:
        object.__setattr__(settings, "notify_webhook_url", previous)


def test_a_broken_webhook_is_swallowed():
    previous = settings.notify_webhook_url
    object.__setattr__(settings, "notify_webhook_url",
                       "http://127.0.0.1:9/hook")   # nothing listens there
    try:
        asyncio.run(notify_mod.notify("plan.finished", "x", {}))      # no raise
    finally:
        object.__setattr__(settings, "notify_webhook_url", previous)
