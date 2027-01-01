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
import threading
import urllib.error
import urllib.request
from urllib.parse import urlparse

from . import secretbox

KINDS = ("ollama", "openai")
CONNECT_TIMEOUT = 30.0          # fallback until the Settings default is read
EFFORTS = ("", "low", "medium", "high", "xhigh", "max")
PREFS_KEY = "model_providers"


def _clamp_timeout(value, default: float = CONNECT_TIMEOUT) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return default
    return min(max(seconds, 1.0), 600.0)


async def get_default_timeout(db) -> float:
    """The Settings-wide provider timeout (app_settings), 30s until saved."""
    from ..models import AppSetting

    row = await db.get(AppSetting, PREFS_KEY)
    stored = (row.value or {}) if row else {}
    return _clamp_timeout(stored.get("timeout_s"))


async def set_default_timeout(db, seconds: float) -> float:
    from ..models import AppSetting

    value = _clamp_timeout(seconds)
    row = await db.get(AppSetting, PREFS_KEY)
    if row is None:
        row = AppSetting(key=PREFS_KEY, value={})
        db.add(row)
    row.value = {**(row.value or {}), "timeout_s": value}
    await db.flush()
    return value


async def resolve_timeout(provider, timeout: float | None = None) -> float:
    """Explicit probe timeout wins, then the provider's own, then Settings."""
    if timeout is not None:
        return float(timeout)
    own = getattr(provider, "timeout_s", 0) or 0
    if own:
        return _clamp_timeout(own)
    try:
        from ..db import session_scope

        async with session_scope() as db:
            return await get_default_timeout(db)
    except Exception:  # noqa: BLE001 — a settings read must never break a chat
        return CONNECT_TIMEOUT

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
    try:
        key = secretbox.decrypt(getattr(provider, "api_key", "") or "")
    except ValueError as exc:       # a sealed key whose encryption key changed
        raise ProviderError(str(exc)) from None
    if provider.kind == "openai" and key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _unreachable(url: str, exc: BaseException) -> ProviderError:
    reason = getattr(exc, "reason", None) or exc
    host = urlparse(url).netloc or url
    return ProviderError(
        f"cannot reach {host} ({reason}) — is the server running at that address?")


def _http_json(method: str, url: str, headers: dict,
               payload: dict | None, timeout: float = CONNECT_TIMEOUT) -> tuple[int, bytes]:
    """One blocking JSON call; returns (status, body) even for HTTP errors."""
    data = json.dumps(payload).encode() if payload is not None else None
    hdrs = {**headers, "Content-Type": "application/json"} if data else headers
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:  # noqa: BLE001 — the status alone still tells the story
            body = b""
        return exc.code, body
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise _unreachable(url, exc) from None


def _http_lines(url: str, headers: dict, payload: dict,
                timeout: float = CONNECT_TIMEOUT):
    """Blocking line iterator over a streaming POST (runs in a thread).
    The timeout bounds each wait for the next chunk — a reasoning model that
    goes quiet mid-thought trips it, so it comes from the resolved setting."""
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=data, headers={**headers, "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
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


async def fetch_models(provider, *, http=None, timeout: float | None = None) -> list[dict]:
    """The provider's model list as [{id, label}] (each host serves its own).
    `timeout` bounds the whole call (the Providers view probes each card with
    a short one for its online/offline pill); when omitted, the provider's
    own timeout or the Settings default applies."""
    headers = _headers(provider)
    resolved = await resolve_timeout(provider, timeout)

    async def get(url: str) -> tuple[int, bytes]:
        if http is not None:      # tests fake the seam with a 4-arg callable
            return await asyncio.to_thread(http, "GET", url, headers, None)
        return await asyncio.to_thread(_http_json, "GET", url, headers, None, resolved)

    if provider.kind == "ollama":
        url = f"{api_base(provider)}/api/tags"
        status, body = await get(url)
        data = _json_or_error(status, body, provider)
        return [{"id": str(m.get("name")), "label": str(m.get("name"))}
                for m in data.get("models") or [] if isinstance(m, dict) and m.get("name")]
    url = f"{api_base(provider)}/models"
    status, body = await get(url)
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


async def stream_chat_events(provider, model: str, messages: list[dict], *,
                             opener=None, effort: str = ""):
    """Yield {'type': 'text' | 'thinking', 'text': delta} chunks for a chat
    completion. Reasoning models stream their thinking separately (Ollama's
    message.thinking, the OpenAI dialect's delta.reasoning_content/reasoning);
    both ride along so the UI can show them live and keep them with the reply.
    `effort` (low/medium/high/xhigh/max) rides along as the provider's reasoning knob:
    Ollama's think level, the OpenAI dialect's reasoning_effort."""
    timeout = await resolve_timeout(provider)
    open_lines = opener or (lambda u, h, p: _http_lines(u, h, p, timeout))
    headers = _headers(provider)
    if provider.kind == "ollama":
        url = f"{api_base(provider)}/api/chat"
        payload = {"model": model, "messages": messages, "stream": True,
                   **({"think": effort} if effort else {})}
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
            if isinstance(obj, dict):
                thinking = (obj.get("message") or {}).get("thinking") or ""
                if thinking:
                    yield {"type": "thinking", "text": thinking}
            if delta:
                yield {"type": "text", "text": delta}
            if isinstance(obj, dict) and obj.get("done"):
                break
        return
    url = f"{api_base(provider)}/chat/completions"
    payload = {"model": model, "messages": messages, "stream": True,
               **({"reasoning_effort": effort} if effort else {})}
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
        delta_obj = choices[0].get("delta") or {}
        thinking = delta_obj.get("reasoning_content") or delta_obj.get("reasoning") or ""
        if thinking:
            yield {"type": "thinking", "text": thinking}
        delta = delta_obj.get("content") or ""
        if delta:
            yield {"type": "text", "text": delta}




async def stream_chat(provider, model: str, messages: list[dict], *,
                      opener=None, effort: str = ""):
    """Reply-text deltas only (reasoning dropped) — the simple view."""
    async for event in stream_chat_events(provider, model, messages,
                                          opener=opener, effort=effort):
        if event["type"] == "text":
            yield event["text"]
