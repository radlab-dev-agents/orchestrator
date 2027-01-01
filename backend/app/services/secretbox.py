"""Encryption of secrets at rest (the env library).

The key comes from `SYQENZA_SECRET_KEY` (any string — we derive 32 bytes from it with
scrypt); when it is missing, from the `DATA_DIR/secret.key` file created automatically
with 0600 permissions. That way values in the database are **never** stored in plain
text, and the user does not have to configure anything for it to work.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import logging
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from ..config import settings

log = logging.getLogger("syqenza.secrets")

_PREFIX = "enc:v1:"
_SALT = b"agent-orchestrator:env-vault:v1"


def _derive(user_key: str) -> bytes:
    raw = hashlib.scrypt(user_key.encode("utf-8"), salt=_SALT, n=2 ** 14, r=8, p=1, dklen=32)
    return base64.urlsafe_b64encode(raw)


def _load_key() -> bytes:
    if settings.secret_key:
        return _derive(settings.secret_key)
    key_file = Path(settings.data_dir) / "secret.key"
    if key_file.exists():
        return key_file.read_bytes().strip()
    key = Fernet.generate_key()
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_bytes(key)
    os.chmod(key_file, 0o600)
    log.warning("created %s — keep this file together with the database (without it "
                "the secrets are unreadable)", key_file)
    return key


def _file_key() -> bytes | None:
    """The generated key: values saved before SYQENZA_SECRET_KEY was set were written with it."""
    key_file = Path(settings.data_dir) / "secret.key"
    return key_file.read_bytes().strip() if key_file.exists() else None


_fernet: Fernet | None = None
_signing: dict[str, bytes] = {}


def fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_load_key())
    return _fernet


def signing_key(purpose: str) -> bytes:
    """A key for signatures, derived from the same secret but useless for decryption."""
    if purpose not in _signing:
        _signing[purpose] = hashlib.sha256(
            b"syqenza:sign:" + purpose.encode("utf-8") + b":" + _load_key()).digest()
    return _signing[purpose]


def encrypt(value: str) -> str:
    return _PREFIX + fernet().encrypt(value.encode("utf-8")).decode("ascii")


def is_sealed(value: str) -> bool:
    """Whether `value` is one of our Fernet tokens (as opposed to legacy plaintext)."""
    return value.startswith(_PREFIX)


def seal(value: str) -> str:
    """Encrypt a secret before it goes into the database.

    Idempotent: a token that is already sealed (an older export that carried one)
    passes through untouched.
    """
    if not value or is_sealed(value):
        return value
    return encrypt(value)


def decrypt(stored: str) -> str:
    if not stored:
        return ""
    if not stored.startswith(_PREFIX):
        return stored           # value written before encryption was enabled
    token = stored[len(_PREFIX):].encode("ascii")
    try:
        return fernet().decrypt(token).decode("utf-8")
    except InvalidToken:
        pass
    if key := _file_key():
        with contextlib.suppress(InvalidToken, ValueError):     # another key, or a damaged file
            return Fernet(key).decrypt(token).decode("utf-8")
    log.error("cannot decrypt the secret — the key changed (SYQENZA_SECRET_KEY/"
              "secret.key)?")
    raise ValueError("cannot decrypt the secret (encryption key changed)")


def preview(value: str) -> str:
    """Safe hint for the UI — never reveals the whole value."""
    if not value:
        return "(empty)"
    if len(value) <= 4:
        return "•" * len(value)
    return f"••••{value[-3:]}"
