"""Application entry point: FastAPI + dispatcher + flow supervisor."""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import maintenance
from .api import routes, ws
from .config import settings
from .db import dispose_db, init_db
from .flows.engine import supervisor
from .flows.plans import supervisor as plan_supervisor
from .runner import runner
from .services.triggers import scheduler_loop

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    datefmt="%H:%M:%S")
log = logging.getLogger("orchestrator")

BASE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE / "templates"))


def _ensure_auth_for_exposed_host() -> None:
    """A network-exposed app must never run without a token.

    If APP_HOST points outside loopback and APP_TOKEN is empty, we generate a
    token, persist it into .env (so the next start uses the same one) and switch
    it on for this process. Loopback-only installs keep working token-free.
    """
    host = (settings.host or "").strip()
    is_loopback = host in {"127.0.0.1", "localhost", "::1"} or host.startswith("127.")
    if is_loopback or settings.auth_token:
        return
    token = secrets.token_urlsafe(24)
    env_path = Path(__file__).resolve().parents[2] / ".env"
    try:
        if env_path.exists():
            lines = env_path.read_text(encoding="utf-8").splitlines()
            replaced = False
            for i, line in enumerate(lines):
                if line.strip().startswith("APP_TOKEN="):
                    lines[i] = f"APP_TOKEN={token}"
                    replaced = True
            if not replaced:
                lines.append(f"APP_TOKEN={token}")
            env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        else:
            env_path.write_text(f"APP_TOKEN={token}\n", encoding="utf-8")
    except OSError as exc:
        log.warning("could not save APP_TOKEN to .env: %s", exc)
    object.__setattr__(settings, "auth_token", token)   # settings is frozen
    log.warning(
        "APP_HOST=%s exposes the app on the network — APP_TOKEN was empty. "
        "Generated one (saved to .env): %s", host, token)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _ensure_auth_for_exposed_host()
    await init_db()
    retention = asyncio.create_task(maintenance.retention_loop())
    cron_scheduler = asyncio.create_task(scheduler_loop())
    # Safety net: if the model changed since the last start (a new column),
    # we add it automatically — otherwise the ORM would raise "no such column".
    try:
        from .migrate import plan as _migrate_plan
        report = await _migrate_plan()
        for item in report["applied"]:
            log.info("migrate: %s", item)
    except Exception as exc:  # noqa: BLE001 — startup must never fail because of a migration
        log.warning("automatic migration failed: %s (run ./migrate.sh)", exc)
    await runner.start()
    await supervisor.start()
    await plan_supervisor.start()      # plans that were mid-flight when we stopped
    log.info("application ready: http://%s:%s", settings.host, settings.port)
    try:
        yield
    finally:
        for task in (retention, cron_scheduler):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await plan_supervisor.stop()       # stop waiting for flows before they stop
        await supervisor.stop()
        await runner.stop()
        await dispose_db()


app = FastAPI(title="Agent Orchestrator", version="0.1.0", lifespan=lifespan)

# The sandbox iframe preview has a foreign origin — without this the UI fetch is blocked.
# No credentials are accepted cross-origin (allow_credentials=False), and /api still
# demands the APP_TOKEN header whenever a token is configured — see token_guard below.
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_credentials=False,
    allow_methods=["*"], allow_headers=["*"])

app.include_router(routes.router)
app.include_router(routes.hook_router)   # /hooks/{id} — trigger-secret auth, no APP_TOKEN
app.include_router(ws.router)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")


@app.middleware("http")
async def token_guard(request: Request, call_next):
    """Optional token: when APP_TOKEN is set, /api requires the header.

    Comparison is constant-time (the worker secret check does the same).
    """
    if settings.auth_token and request.url.path.startswith("/api"):
        token = request.headers.get("x-app-token") or request.query_params.get("token") or ""
        if not hmac.compare_digest(token, settings.auth_token):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return await call_next(request)


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(
        request, "index.html",
        {"auth_required": bool(settings.auth_token),
         "max_concurrent": settings.max_concurrent_turns})


@app.get("/healthz")
async def healthz():
    return {"ok": True}
