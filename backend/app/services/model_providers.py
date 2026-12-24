"""Model providers: LLM endpoints the chat talks to directly (a local Ollama
server, or any OpenAI-compatible API). Providers are global; chats pick one.

HTTP is stdlib-only (the app carries no httpx): blocking calls run in a
worker thread, streaming lines are bridged into the event loop through a
queue. The `_http_json` / `_http_lines` seams are module-level functions so
tests can fake a provider without a network.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import urllib.error
import urllib.request
from urllib.parse import urlparse

import sqlalchemy as sa

from ..models import ModelProvider

log = logging.getLogger(__name__)

KINDS = ("ollama", "openai")
CONNECT_TIMEOUT = 10.0

DEFAULT_PROVIDERS = [
    {"name": "Ollama", "kind": "ollama", "base_url": "http://localhost:11434",
     "api_key": ""},
    {"name": "OpenAI-compatible", "kind": "openai",
     "base_url": "https://api.openai.com", "api_key": ""},
]


class ProviderError(Exception):
    """A provider call failed in a way the user should see verbatim."""


def normalize_host(base_url: str) -> str:
    """`localhost:11434` or `http://nas:11434/` -> a clean scheme-ful base."""
    url = (base_url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    return url


def api_base(provider) -> str:
    """The versioned root: OpenAI-compatible APIs live under /v1 (added when
    the configured host does not already end with it); Ollama is root-level."""
    url = normalize_host(provider.base_url)
    if provider.kind == "openai" and not url.endswith("/v1"):
        url += "/v1"
    return url


def _headers(provider) -> dict:
    headers = {"Accept": "application/json"}
    if provider.kind == "openai" and provider.api_key:
        headers["Authorization"] = f"Bearer {provider.api_key}"
    return headers


def _unreachable(url: str, exc: BaseException) -> ProviderError:
    reason = getattr(exc, "reason", None) or exc
    host = urlparse(url).netloc or url
    return ProviderError(
        f"cannot reach {host} ({reason}) — is the server running at that address?")


def _http_json(method: str, url: str, headers: dict,
               payload: dict | None) -> tuple[int, bytes]:
    """One blocking JSON call; returns (status, body) even for HTTP errors."""
    data = json.dumps(payload).encode() if payload is not None else None
    hdrs = {**headers, "Content-Type": "application/json"} if data else headers
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=CONNECT_TIMEOUT) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:  # noqa: BLE001 — the status alone still tells the story
            body = b""
        return exc.code, body
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise _unreachable(url, exc) from None


def _http_lines(url: str, headers: dict, payload: dict):
    """Blocking line iterator over a streaming POST (runs in a thread)."""
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=data, headers={**headers, "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=CONNECT_TIMEOUT) as resp:
            for raw in resp:
                yield raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            body = ""
        raise ProviderError(f"provider answered HTTP {exc.code}: {body}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise _unreachable(url, exc) from None


def _json_or_error(status: int, body: bytes, provider) -> dict:
    text = body.decode("utf-8", "replace")
    if status != 200:
        raise ProviderError(
            f"{provider.name or 'provider'} answered HTTP {status}: {text[:300]}")
    try:
        data = json.loads(text or "{}")
    except ValueError:
        raise ProviderError(
            f"{provider.name or 'provider'} returned invalid JSON") from None
    if not isinstance(data, dict):
        raise ProviderError(f"{provider.name or 'provider'} returned unexpected data")
    return data


async def fetch_models(provider, *, http=None) -> list[dict]:
    """The provider's model list as [{id, label}] (each host serves its own)."""
    call = http or _http_json
    headers = _headers(provider)
    if provider.kind == "ollama":
        url = f"{api_base(provider)}/api/tags"
        status, body = await asyncio.to_thread(call, "GET", url, headers, None)
        data = _json_or_error(status, body, provider)
        return [{"id": str(m.get("name")), "label": str(m.get("name"))}
                for m in data.get("models") or [] if isinstance(m, dict) and m.get("name")]
    url = f"{api_base(provider)}/models"
    status, body = await asyncio.to_thread(call, "GET", url, headers, None)
    data = _json_or_error(status, body, provider)
    return [{"id": str(m.get("id")), "label": str(m.get("id"))}
            for m in data.get("data") or [] if isinstance(m, dict) and m.get("id")]


async def _thread_lines(open_fn):
    """Run a blocking line iterator in a thread, yielding lines to the loop.
    A disconnect simply abandons the queue; the daemon thread ends with the
    response."""
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def worker() -> None:
        try:
            for line in open_fn():
                loop.call_soon_threadsafe(queue.put_nowait, line)
        except BaseException as exc:  # noqa: BLE001 — forwarded to the consumer
            loop.call_soon_threadsafe(queue.put_nowait, exc)
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    threading.Thread(target=worker, daemon=True).start()
    while True:
        item = await queue.get()
        if item is None:
            return
        if isinstance(item, BaseException):
            raise item
        yield item


async def stream_chat(provider, model: str, messages: list[dict], *, opener=None):
    """Yield reply-text deltas for a chat completion against the provider."""
    open_lines = opener or _http_lines
    headers = _headers(provider)
    if provider.kind == "ollama":
        url = f"{api_base(provider)}/api/chat"
        payload = {"model": model, "messages": messages, "stream": True}
        async for raw in _thread_lines(lambda: open_lines(url, headers, payload)):
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("error"):
                raise ProviderError(str(obj["error"])[:300]) from None
            delta = ((obj.get("message") or {}).get("content") or "") if isinstance(obj, dict) else ""
            if delta:
                yield delta
            if isinstance(obj, dict) and obj.get("done"):
                break
        return
    url = f"{api_base(provider)}/chat/completions"
    payload = {"model": model, "messages": messages, "stream": True}
    async for raw in _thread_lines(lambda: open_lines(url, headers, payload)):
        line = raw.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            obj = json.loads(data)
        except ValueError:
            continue
        choices = obj.get("choices") or []
        if not choices:
            if isinstance(obj, dict) and obj.get("error"):
                err = obj["error"]
                raise ProviderError(
                    str(err.get("message") if isinstance(err, dict) else err)[:300]) from None
            continue
        delta = ((choices[0].get("delta") or {}).get("content") or "")
        if delta:
            yield delta


async def seed_model_providers(db) -> int:
    """Insert the two default providers while the table is empty (afterwards
    the list belongs to the user, like the prompt library)."""
    existing = (await db.execute(
        sa.select(sa.func.count()).select_from(ModelProvider))).scalar() or 0
    if existing:
        return 0
    for item in DEFAULT_PROVIDERS:
        db.add(ModelProvider(**item))
    await db.flush()
    log.info("seeded %d default model provider(s)", len(DEFAULT_PROVIDERS))
    return len(DEFAULT_PROVIDERS)
