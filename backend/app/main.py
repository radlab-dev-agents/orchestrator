"""Application entry point: FastAPI + dispatcher + flow supervisor."""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import secrets
import signal
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import maintenance
from .api import decide, routes, ws
from .config import app_version, settings
from .db import dispose_db, init_db
from .flows.engine import supervisor
from .flows.plans import supervisor as plan_supervisor
from .runner import runner
from .services import share_links
from .services.triggers import scheduler_loop

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    datefmt="%H:%M:%S")
log = logging.getLogger("syqenza")

BASE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE / "templates"))


def _ensure_auth_for_exposed_host(env_path: Path | None = None) -> None:
    """A network-exposed app must never run without a token.

    If APP_HOST points outside loopback — or SYQENZA_LAN=1 exposes the app on
    the network regardless of APP_HOST — and APP_TOKEN is empty, we generate
    a token, persist it into .env (so the next start uses the same one) and
    switch it on for this process. Loopback-only installs keep working
    token-free.
    """
    host = (settings.host or "").strip()
    is_loopback = host in {"127.0.0.1", "localhost", "::1"} or host.startswith("127.")
    if settings.auth_token or (is_loopback and not settings.lan):
        return
    token = secrets.token_urlsafe(24)
    if env_path is None:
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
    reason = ("SYQENZA_LAN=1 exposes the app on the network"
              if settings.lan else f"APP_HOST={host} exposes the app on the network")
    log.warning(
        "%s — APP_TOKEN was empty. Generated one (saved to .env): %s", reason, token)


async def _backfill_project_scope() -> None:
    """Flows and plans written before the project layer get a project.

    The API refuses to create one without a project, so legacy rows (created
    when flows were global) are assigned to the first project — or to a
    "Default" project created for them. Chat sessions are left alone: a session
    without a project is a valid global chat.
    """
    import sqlalchemy as sa

    from .db import session_scope
    from .models import Flow, FlowChain, Project

    async with session_scope() as db:
        flowless = (await db.execute(sa.select(Flow.id).where(Flow.project_id.is_(None)))
                    ).scalars().all()
        chainless = (await db.execute(sa.select(FlowChain.id)
                                      .where(FlowChain.project_id.is_(None)))
                     ).scalars().all()
        if not flowless and not chainless:
            return
        project = (await db.execute(sa.select(Project).order_by(Project.created_at).limit(1))
                   ).scalars().first()
        if project is None:
            project = Project(name="Default",
                              root_path=str(Path.cwd()),
                              description="Created automatically for flows/plans "
                                          "that predate the project layer.")
            db.add(project)
            await db.flush()
        if flowless:
            await db.execute(sa.update(Flow).where(Flow.project_id.is_(None))
                             .values(project_id=project.id))
        if chainless:
            await db.execute(sa.update(FlowChain).where(FlowChain.project_id.is_(None))
                             .values(project_id=project.id))
        log.info("project scope: assigned %d flow(s) and %d plan(s) to project %r",
                 len(flowless), len(chainless), project.name)


async def _backfill_main_branches() -> None:
    """Every chat gets its 'main' branch row (adopting the session's recorded
    engine session id, so CLI continuity survives the upgrade untouched)."""
    import sqlalchemy as sa

    from .db import session_scope
    from .models import ChatBranch, ChatSession
    async with session_scope() as db:
        have = set((await db.execute(
            sa.select(ChatBranch.session_id).where(
                ChatBranch.branch_id == "main"))).scalars().all())
        sessions = (await db.execute(sa.select(ChatSession))).scalars().all()
        for session in sessions:
            if session.id not in have:
                db.add(ChatBranch(session_id=session.id, branch_id="main",
                                  name="main",
                                  engine_session_id=session.engine_session_id))


async def _lift_step_files() -> None:
    """Files used to be attached to single steps; now they belong to the flow."""
    from .db import session_scope
    from .services.agent_files import lift_step_files

    async with session_scope() as db:
        moved = await lift_step_files(db)
    if moved:
        log.info("moved the step files of %d flow(s) to the flows", moved)


@contextlib.contextmanager
def _told_at_once():
    """Tell the runner and the flows about the stop signal the moment it comes.

    The server closes its connections first and only then calls the shutdown below. By then
    the engines and the links to other machines may be gone, and turns that were only cut
    off would count as failed instead of going on after the next start.
    """
    if threading.current_thread() is not threading.main_thread():
        yield                                  # a test client: no signals here
        return
    before = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    def told(sig, frame):
        runner.going_down()
        supervisor.going_down()
        if callable(before[sig]):
            before[sig](sig, frame)

    changed = [sig for sig, handler in before.items() if callable(handler)]
    for sig in changed:
        signal.signal(sig, told)
    try:
        yield
    finally:
        for sig in changed:
            if signal.getsignal(sig) is told:
                signal.signal(sig, before[sig])


@asynccontextmanager
async def lifespan(app: FastAPI):
    with _told_at_once():
        async with _running(app):
            yield


@asynccontextmanager
async def _running(app: FastAPI):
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
    try:
        await _backfill_project_scope()
    except Exception as exc:  # noqa: BLE001 — never block startup on a data fix-up
        log.warning("project scope backfill failed: %s", exc)
    try:
        from .db import session_scope as _spend_scope
        from .services import budgets
        async with _spend_scope() as _db:
            await budgets.backfill(_db)
    except Exception as exc:  # noqa: BLE001 — older costs only miss from this month's sum
        log.warning("reading the costs of earlier turns failed: %s", exc)
    try:
        await _lift_step_files()
    except Exception as exc:  # noqa: BLE001
        log.warning("moving step files to their flows failed: %s", exc)
    try:
        await _backfill_main_branches()
    except Exception as exc:  # noqa: BLE001 — branches backfill must never block startup
        log.warning("main-branch backfill failed: %s", exc)
    try:
        from .db import session_scope as _computer_scope
        from .services import this_computer
        async with _computer_scope() as _db:
            await this_computer.load(_db)
    except Exception as exc:  # noqa: BLE001 — what .env says still works
        log.warning("reading the settings of this computer failed: %s", exc)
    try:
        from .db import session_scope as _notify_scope
        from .services import notifications
        async with _notify_scope() as _db:
            await notifications.load(_db)
    except Exception as exc:  # noqa: BLE001 — the address in .env still works
        log.warning("reading the notification settings failed: %s", exc)
    try:
        from .db import session_scope as _scope
        from .services.chat_prompts import seed_chat_prompts
        async with _scope() as _db:
            await seed_chat_prompts(_db)
    except Exception as exc:  # noqa: BLE001 — the starter prompts are a convenience, not a boot requirement
        log.warning("seeding chat prompts failed: %s", exc)
    await runner.start()
    await supervisor.start()
    await plan_supervisor.start()      # plans that were mid-flight when we stopped
    log.info("application ready: http://%s:%s", settings.host, settings.port)
    try:
        yield
    finally:
        share_links.stop_all()
        for task in (retention, cron_scheduler):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await plan_supervisor.stop()       # stop waiting for flows before they stop
        await supervisor.stop()
        await runner.stop()
        with contextlib.suppress(Exception):
            from .services import notifications
            await notifications.drain()
        await dispose_db()


app = FastAPI(title="Syqenza", version=app_version(), lifespan=lifespan)

# The sandbox iframe preview has a foreign origin — without this the UI fetch is blocked.
# No credentials are accepted cross-origin (allow_credentials=False), and /api still
# demands the APP_TOKEN header whenever a token is configured — see token_guard below.
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_credentials=False,
    allow_methods=["*"], allow_headers=["*"])

app.include_router(routes.router)
app.include_router(routes.hook_router)   # /hooks/{id} — trigger-secret auth, no APP_TOKEN
app.include_router(ws.router)
app.include_router(decide.router)        # /a/{link} — a signed link to one decision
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


@app.middleware("http")
async def upload_error_diagnostics(request: Request, call_next):
    if request.method != "POST" or request.url.path.rstrip("/") not in {
        "/api/agent-files", "/api/run-files",
    }:
        return await call_next(request)
    try:
        return await call_next(request)
    except Exception:
        reference = secrets.token_hex(8)
        log.exception("upload request failed: %s reference=%s", request.url.path, reference)
        return JSONResponse(
            {"detail": f"Upload failed unexpectedly. Error reference: {reference}. "
                       "Check the server log.", "reference": reference},
            status_code=500,
        )


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(
        request, "index.html",
        {"auth_required": bool(settings.auth_token),
         "max_concurrent": settings.max_concurrent_turns})


@app.get("/healthz")
async def healthz():
    return {"ok": True}
