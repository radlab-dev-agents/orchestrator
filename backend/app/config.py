"""Application configuration — no external dependencies (os.environ + a tiny .env parser)."""
from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("syqenza.config")

BASE_DIR = Path(__file__).resolve().parent.parent      # .../syqenza
REPO_DIR = BASE_DIR.parent


def load_dotenv(path: Path) -> None:
    """Minimal .env loader (no python-dotenv). Never overwrites existing variables."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_dotenv(REPO_DIR / ".env")


def _flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _host_from_env() -> str:
    """The bind host. An explicit APP_HOST always wins; with SYQENZA_LAN=1
    and no APP_HOST the server listens on all interfaces, otherwise loopback."""
    raw = os.environ.get("APP_HOST", "").strip()
    if raw:
        return raw
    return "0.0.0.0" if _flag("SYQENZA_LAN", False) else "127.0.0.1"


def inside_repository(path: Path) -> bool:
    """Does `path` (which may not exist yet) lie in a git checkout?"""
    return any((folder / ".git").exists() for folder in (path, *path.parents))


_lan_public_url_warned = False


def _warn_lan_missing_public_url() -> None:
    """Warn once per process that LAN mode has no SYQENZA_PUBLIC_URL."""
    global _lan_public_url_warned
    if _lan_public_url_warned:
        return
    _lan_public_url_warned = True
    log.warning(
        "SYQENZA_LAN=1 but SYQENZA_PUBLIC_URL is empty — links generated for "
        "other machines will not be reachable from the LAN. Set "
        "SYQENZA_PUBLIC_URL to this machine's address (e.g. "
        "http://192.168.0.10:8080).")


def app_version() -> str:
    """The app version — read from the repository's `.version` file (single source).

    `GET /api/system`, the OpenAPI docs and Settings all report this value; the file is
    the only place a release bumps it. The fallback matches the file so a missing or
    empty file can never make the endpoints disagree with each other.
    """
    try:
        text = (REPO_DIR / ".version").read_text(encoding="utf-8").strip()
    except OSError:
        return "0.1.0"
    return text or "0.1.0"


@dataclass(frozen=True)
class Settings:
    # --- database ----------------------------------------------------------
    database_url: str = field(default_factory=lambda: os.environ.get(
        "DATABASE_URL", "sqlite+aiosqlite:///./data/orchestrator.db"))
    # --- server ------------------------------------------------------------
    # --- security ----------------------------------------------------------
    # The app executes CLI agents with filesystem access. By default we bind to
    # loopback only; exposing the app (APP_HOST=0.0.0.0, or SYQENZA_LAN=1)
    # REQUIRES an APP_TOKEN — enforced at startup in main.py (the token is
    # generated into .env if missing).
    # Opt-in LAN mode: listen on all interfaces unless APP_HOST says otherwise.
    lan: bool = field(default_factory=lambda: _flag("SYQENZA_LAN", False))
    host: str = field(default_factory=_host_from_env)
    port: int = field(default_factory=lambda: _int("APP_PORT", 8080))
    # Opened only while a link to a flow is out (services/share_links.py)
    share_port: int = field(default_factory=lambda: _int("SYQENZA_SHARE_PORT", 8081))
    # --- paths -------------------------------------------------------------
    data_dir: Path = field(default_factory=lambda: Path(
        os.environ.get("DATA_DIR", str(BASE_DIR / "data"))).resolve())
    # Folder of the agents' separate copies. Empty = see `worktrees_dir`.
    worktrees_root: str = field(default_factory=lambda: os.environ.get(
        "SYQENZA_WORKTREES_DIR", "").strip())
    # Where copies were made before the folder was changed in Settings; still ours.
    old_worktrees: tuple[str, ...] = ()
    # Default working directory for everything Global (no project): chat turns
    # of global agents and project-less flow runs fall back to it instead of
    # failing ("no working directory and no project") or using a per-run
    # scratch dir. Empty = unset (previous behaviour).
    global_workdir: str = field(default_factory=lambda: os.environ.get(
        "SYQENZA_GLOBAL_WORKDIR", "").strip())
    # --- security ----------------------------------------------------------
    auth_token: str = field(default_factory=lambda: os.environ.get("APP_TOKEN", "").strip())
    # Key used to encrypt secrets at rest. Empty = use the key from DATA_DIR/secret.key
    secret_key: str = field(default_factory=lambda: os.environ.get("SYQENZA_SECRET_KEY", "").strip())
    allow_yolo: bool = field(default_factory=lambda: _flag("ALLOW_YOLO", False))
    # Local engine install runs vendor installer scripts on this host with the
    # backend's privileges — off by default, restart to change.
    allow_local_install: bool = field(default_factory=lambda: _flag("ALLOW_LOCAL_INSTALL", False))
    # --- execution ---------------------------------------------------------
    max_concurrent_turns: int = field(default_factory=lambda: _int("MAX_CONCURRENT_TURNS", 3))
    default_turn_timeout_s: float = field(default_factory=lambda: _float("TURN_TIMEOUT_S", 1800))
    max_turns_default: int = field(default_factory=lambda: _int("MAX_TURNS_DEFAULT", 40))
    # --- behavior ----------------------------------------------------------
    expose_demo_engine: bool = field(default_factory=lambda: _flag("DEMO_ENGINE", True))
    # Address at which workers and the MCP bridge reach this server (when it is not localhost)
    public_url: str = field(default_factory=lambda: os.environ.get("SYQENZA_PUBLIC_URL", "").strip())
    # How long to wait for a human decision before the MCP bridge denies (seconds)
    approval_timeout_s: float = field(default_factory=lambda: _float("APPROVAL_TIMEOUT_S", 600))
    # Outbound webhook for notifications (approval waiting, flow/plan finished).
    # Empty = notifications off.
    notify_webhook_url: str = field(default_factory=lambda: os.environ.get(
        "NOTIFY_WEBHOOK_URL", "").strip())
    # Retention of turn events (days); 0 = no cleanup
    event_retention_days: int = field(default_factory=lambda: _int("EVENT_RETENTION_DAYS", 30))
    event_flush_ms: int = field(default_factory=lambda: _int("EVENT_FLUSH_MS", 120))

    @property
    def base_url(self) -> str:
        """Address as seen by external processes (worker, MCP bridge).

        SYQENZA_PUBLIC_URL wins whenever it is set. In LAN mode an unset
        public URL no longer silently falls back to 127.0.0.1 — that address
        reaches nobody else on the network — so the bind host is used as
        configured and a warning is logged instead.
        """
        if self.public_url:
            return self.public_url.rstrip("/")
        if self.lan:
            _warn_lan_missing_public_url()
            return f"http://{self.host or '0.0.0.0'}:{self.port}"
        host = "127.0.0.1" if self.host in ("0.0.0.0", "", "::") else self.host
        return f"http://{host}:{self.port}"

    @property
    def share_base_url(self) -> str:
        """URL safe to hand to another machine on the LAN (phones, workers).

        In LAN mode this is SYQENZA_PUBLIC_URL — or "" when it is unset,
        because a loopback or 0.0.0.0 address reaches no other machine.
        Outside LAN mode it is simply base_url.
        """
        if self.lan:
            return self.public_url.rstrip("/")
        return self.base_url

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def worktrees_dir(self) -> Path:
        """Where the separate copies for agents are made.

        Never inside a git repository: with a copy at `<repo>/backend/data/worktrees/x`
        an agent that shortens the path lands in the main checkout — the same files are
        there, so nothing tells it — and its work is missing in the next step.
        """
        if self.worktrees_root:
            return Path(self.worktrees_root).expanduser().resolve()
        if not inside_repository(self.data_dir):
            return self.data_dir / "worktrees"
        # one folder per installation: several checkouts may share one home
        tag = hashlib.sha256(str(self.data_dir).encode()).hexdigest()[:8]
        return Path.home() / ".syqenza" / "worktrees" / tag

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def uploads_dir(self) -> Path:
        """Attachments awaiting delivery into a workspace (sessions/{id}/…)."""
        return self.data_dir / "uploads"

    @property
    def agent_files_dir(self) -> Path:
        """Files attached to agents and flow steps (att-<id>/…)."""
        return self.data_dir / "agent-files"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.logs_dir, self.worktrees_dir,
                  self.artifacts_dir, self.uploads_dir, self.agent_files_dir):
            d.mkdir(parents=True, exist_ok=True)


settings = Settings()
settings.ensure_dirs()
