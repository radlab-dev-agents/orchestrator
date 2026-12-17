"""Application entry point: FastAPI + dispatcher + flow supervisor."""
from __future__ import annotations

import asyncio
import contextlib
import logging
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
from .runner import runner

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    datefmt="%H:%M:%S")
log = logging.getLogger("orchestrator")

BASE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE / "templates"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    retention = asyncio.create_task(maintenance.retention_loop())
    # Safety net: if the model changed since the last start (a new column),
    # we add it automatically — otherwise the ORM would raise "no such column".
    try:
        from .migrate import plan as _migrate_plan
        report = await _migrate_plan()
        for item in report["applied"]:
            log.info("migracja: %s", item)
    except Exception as exc:  # noqa: BLE001 — startup must never fail because of a migration
        log.warning("automatic migration failed: %s (run ./migrate.sh)", exc)
    await runner.start()
    await supervisor.start()
    log.info("application ready: http://%s:%s", settings.host, settings.port)
    try:
        yield
    finally:
        retention.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await retention
        await supervisor.stop()
        await runner.stop()
        await dispose_db()


app = FastAPI(title="Agent Orchestrator", version="0.1.0", lifespan=lifespan)

# The sandbox iframe preview has a foreign origin — without this the UI fetch is blocked.
# The app is local anyway and demands a token whenever APP_TOKEN is set.
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_credentials=False,
    allow_methods=["*"], allow_headers=["*"])

app.include_router(routes.router)
app.include_router(ws.router)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")


@app.middleware("http")
async def token_guard(request: Request, call_next):
    """Optional token: when APP_TOKEN is set, /api requires the header."""
    if settings.auth_token and request.url.path.startswith("/api"):
        token = request.headers.get("x-app-token") or request.query_params.get("token")
        if token != settings.auth_token:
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
