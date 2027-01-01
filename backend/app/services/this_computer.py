"""Settings of this one computer that the Settings page may change.

Each has a value in `.env` (or the environment) that holds until another one is saved in
the app; taking the saved one back returns to `.env`. The value in force is put into
`config.settings`, so whoever reads it there needs to know nothing about this.

They describe this computer, so a backup neither carries them nor brings them in
(`services/transfer.py`): a folder of another machine is not here.
"""
from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from ..config import inside_repository, settings
from ..models import AppSetting

log = logging.getLogger("syqenza.this_computer")

KEY = "this_computer"
FIELDS = {"global_workdir": "SYQENZA_GLOBAL_WORKDIR", "worktrees_root": "SYQENZA_WORKTREES_DIR",
          "allow_yolo": "ALLOW_YOLO", "allow_local_install": "ALLOW_LOCAL_INSTALL"}
SWITCHES = ("allow_yolo", "allow_local_install")       # behind a lock, see services/risky.py
OLD_WORKTREES = "old_worktrees"          # where copies were made before, newest last

_env = {name: getattr(settings, name) for name in FIELDS}     # what the environment says
_saved: dict = {}


class BadFolder(ValueError):
    """This folder cannot be used; the message says why."""


def apply(stored: dict) -> None:
    """Make the saved values (or, without one, those of the environment) the ones in force."""
    _saved.clear()
    _saved.update(stored)
    for name, from_env in _env.items():
        object.__setattr__(settings, name, stored.get(name, from_env))     # settings is frozen
    object.__setattr__(settings, OLD_WORKTREES, tuple(stored.get(OLD_WORKTREES) or ()))


async def load(db) -> None:
    """Read the saved values (once, at startup)."""
    row = await db.get(AppSetting, KEY)
    apply(dict(row.value or {}) if row else {})
    if problem := worktrees_problem():
        log.warning("%s", problem)


async def store(db, changes: dict) -> dict:
    """Save `changes` (None = back to the environment). Returns what is stored now, to be
    given to `apply` once the transaction is through."""
    row = await db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY, value={})
        db.add(row)
    merged = {**(row.value or {}), **changes}
    row.value = {name: value for name, value in merged.items() if value is not None}
    await db.flush()
    return dict(row.value)


def from_env(name: str):
    return _env[name]


def source(name: str) -> str:
    """Where the value in force comes from: app, env or default."""
    if name in _saved:
        return "app"
    return "env" if os.environ.get(FIELDS[name], "").strip() else "default"


def worktrees_problem() -> str:
    """A folder set in .env is taken as it is; one inside a repository deserves a word."""
    if settings.worktrees_root and inside_repository(settings.worktrees_dir):
        return (f"the folder of the agents' copies ({settings.worktrees_dir}) lies inside a git "
                "repository: an agent can end up in the main checkout by mistake. Choose another one")
    return ""


def folders() -> dict:
    return {
        "global_workdir": {"value": settings.global_workdir, "source": source("global_workdir"),
                           "env": _env["global_workdir"]},
        "worktrees_dir": {"value": str(settings.worktrees_dir), "source": source("worktrees_root"),
                          "env": _env["worktrees_root"], "problem": worktrees_problem()},
    }


def _absolute(raw: str) -> Path:
    try:
        path = Path(raw.strip()).expanduser()
    except RuntimeError as exc:                          # ~somebody who is not here
        raise BadFolder(str(exc)) from exc
    if not path.is_absolute():
        raise BadFolder("give the whole path, from / (or ~) on")
    return path.resolve()


def check_workdir(raw: str) -> str:
    """The folder global work happens in. It must be there: a typo would make an empty one."""
    path = _absolute(raw)
    if not path.is_dir():
        raise BadFolder(f"there is no such folder: {path}")
    _try_writing(path)
    return str(path)


def check_worktrees(raw: str) -> str:
    """The folder of the agents' copies; made when it is not there yet."""
    path = _absolute(raw)
    if inside_repository(path):
        raise BadFolder(f"{path} lies inside a git repository. An agent there can end up in the main "
                        "checkout by mistake, so choose a folder outside of any repository")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BadFolder(f"could not make {path}: {exc.strerror or exc}") from exc
    _try_writing(path)
    return str(path)


def _try_writing(path: Path) -> None:
    try:
        with tempfile.TemporaryFile(dir=path):
            pass
    except OSError as exc:
        raise BadFolder(f"cannot write in {path}: {exc.strerror or exc}") from exc


def earlier_worktrees(new_root: str | None) -> list[str]:
    """The folders copies were made in until now: runs and chats still use them, and the
    app has to know them as its own."""
    before = str(settings.worktrees_dir)
    old = [*(path for path in settings.old_worktrees if path != before), before]
    return [path for path in old if path != new_root][-20:]
