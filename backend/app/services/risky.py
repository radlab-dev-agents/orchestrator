"""Settings → Risky options: what lets agents (or the app) do more on this computer.

Turning one on takes a one-time code that the server writes in the terminal it runs in.
A question in the browser would not be enough: on this computer the API needs no token, so an
agent could send the same request as the browser does. Turning one off takes nothing.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

import sqlalchemy as sa

from ..config import settings
from ..engines.base import TurnRequest
from ..engines.registry import get_engine
from ..models import Agent
from . import this_computer

CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # none that look alike
CODE_LENGTH = 8
CODE_FOR_S = 5 * 60
TRIES = 5
UNLOCKED_FOR_S = 10 * 60


class Locked(Exception):
    """The options are locked, or the code was wrong; the message says which."""


_code: dict = {}              # {"code", "until", "tries"} — the last one written out
_key: dict = {}               # {"hash", "until"} — of the browser that gave the code


def _write(text: str) -> None:
    """To the terminal itself when there is one: a log file is a file an agent can read."""
    try:
        with open("/dev/tty", "w", encoding="utf-8") as terminal:
            terminal.write(text)
    except OSError:
        print(text, flush=True)


def send_code() -> int:
    """Write a new code out; the one before it stops working. Returns how long it holds."""
    code = "".join(secrets.choice(CODE_LETTERS) for _ in range(CODE_LENGTH))
    _code.clear()
    _code.update(code=code, until=time.monotonic() + CODE_FOR_S, tries=TRIES)
    _write(f"\n  Syqenza: code to unlock the risky options: {code[:4]}-{code[4:]}\n"
           "  Somebody asked for it in Settings. If it was not you, do not pass it on.\n\n")
    return CODE_FOR_S


def unlock(typed: str) -> tuple[str, int]:
    """The code for a key that unlocks the options for a while."""
    if not _code or time.monotonic() > _code["until"]:
        _code.clear()
        raise Locked("this code is out of date, ask for a new one")
    _code["tries"] -= 1
    plain = "".join(c for c in typed.upper() if c.isalnum())
    if not hmac.compare_digest(plain.encode(), _code["code"].encode()):
        if _code["tries"] <= 0:
            _code.clear()
            raise Locked("wrong code, and that was the last try: ask for a new one")
        raise Locked("wrong code")
    _code.clear()
    key = secrets.token_urlsafe(32)
    _key.clear()
    _key.update(hash=hashlib.sha256(key.encode()).digest(), until=time.monotonic() + UNLOCKED_FOR_S)
    return key, UNLOCKED_FOR_S


def lock() -> None:
    _key.clear()


def _fits(key: str) -> bool:
    return bool(_key) and time.monotonic() <= _key["until"] \
        and hmac.compare_digest(hashlib.sha256((key or "").encode()).digest(), _key["hash"])


def check(changes: dict, key: str) -> None:
    """Refuse a change that would turn something on while the options are locked."""
    for name, value in changes.items():
        wanted = this_computer.from_env(name) if value is None else value
        if wanted and not getattr(settings, name) and not _fits(key):
            raise Locked("the risky options are locked, unlock them first")


def _command(agent: Agent, allow: bool) -> list[str]:
    return get_engine(agent.engine).build_command(TurnRequest(
        turn_id="", prompt="", user_prompt="", cwd="/", allow_dangerous=allow,
        permission_preset=agent.permission_preset, engine_opts=dict(agent.engine_opts or {})))


def _gains(agent: Agent) -> bool:
    """Would the program of this agent be started with more permissions?"""
    try:
        return _command(agent, True) != _command(agent, False)
    except Exception:  # noqa: BLE001 — an agent that cannot start gains nothing
        return False


async def agents_let_loose(db) -> list[dict]:
    """The agents that ALLOW_YOLO frees: not only those set to "No limits" — with some
    programs it lifts the limits of every agent."""
    agents = (await db.execute(sa.select(Agent).where(Agent.is_archived.is_(False))
                               .order_by(Agent.name))).scalars().all()
    return [{"id": a.id, "name": a.name, "emoji": a.emoji, "preset": a.permission_preset}
            for a in agents if _gains(a)]


def on_the_network() -> bool:
    host = (settings.host or "").strip()
    return settings.lan or not (host in ("localhost", "::1") or host.startswith("127."))


def state() -> dict:
    return {name: {"on": bool(getattr(settings, name)), "source": this_computer.source(name),
                   "env": bool(this_computer.from_env(name))}
            for name in this_computer.SWITCHES} | {"on_the_network": on_the_network()}
