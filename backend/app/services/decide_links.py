"""Links that open one decision — and nothing else — without the app token.

A notification on a phone has to lead somewhere useful, and a phone has no APP_TOKEN.
So the link itself is the permission: `/a/<kind>.<id>.<signature>`. The signature is an
HMAC with a key derived from the one that guards the secrets, so it cannot be guessed or
turned into a link to another decision, and it stops mattering once the decision is made.
"""
from __future__ import annotations

import base64
import hashlib
import hmac

from ..config import settings
from .secretbox import signing_key

KINDS = {"g": "gate", "t": "tool", "b": "budget", "m": "merge_run", "p": "merge_plan"}
_SHORT = {name: short for short, name in KINDS.items()}


def _signature(short: str, ident: str) -> str:
    digest = hmac.new(signing_key("decide-link"), f"{short}.{ident}".encode(),
                      hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:18]).decode("ascii")


def link_for(kind: str, ident: str) -> str:
    short = _SHORT[kind]
    return f"{settings.base_url}/a/{short}.{ident}.{_signature(short, ident)}"


def open_link(token: str) -> tuple[str, str] | None:
    """(kind, id) of a genuine link, None for anything else."""
    parts = token.split(".")
    if len(parts) != 3 or parts[0] not in KINDS or not token.isascii():
        return None
    short, ident, signature = parts
    if not hmac.compare_digest(signature, _signature(short, ident)):
        return None
    return KINDS[short], ident
