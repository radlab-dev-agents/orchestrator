"""Make whatever an engine prints storable in the database.

A CLI writes anything to its stdout: bytes decoded with ``errors="replace"``, raw
`/proc` dumps, NUL bytes from binary files, ANSI escape garbage, half UTF-8
sequences. PostgreSQL **cannot** store ``U+0000`` — neither in ``jsonb`` nor in
``text`` — and a lone surrogate cannot be encoded to UTF-8 at all. One such byte
in one tool result is enough:

    DataError: (asyncpg) unsupported Unicode escape sequence
    [SQL: INSERT INTO run_events (... payload ...) VALUES (...)]
    [parameters: (..., '{"text": "[\\'claude\\', \\'codex\\']\\nINFO: Application
                   shutdown complete.\\n\\u0000..."}')]

That INSERT used to travel up the turn and kill it — while the CLI process kept
working, because nobody stopped it. Every string that goes to the database (event
payloads, result text, stderr tails, error messages) goes through ``clean()``.

Two rules, both lossless enough for a transcript:

* ``U+0000`` is dropped (it carries no information in a log line),
* a lone surrogate becomes ``U+FFFD`` (the replacement character).
"""
from __future__ import annotations

import re

__all__ = ["clean", "clean_text"]

# Surrogates are invalid in UTF-8 — Python keeps them in a str only by accident
# (e.g. ``b"\xed\xa0\x80".decode("utf-8", "surrogateescape")``).
_SURROGATES = re.compile(r"[\ud800-\udfff]")
_NUL = "\x00"
_REPLACEMENT = "\ufffd"


def clean_text(value: str, limit: int | None = None) -> str:
    """A string PostgreSQL accepts: no NUL, no lone surrogates, optionally truncated."""
    if not isinstance(value, str) or not value:
        return value
    if _NUL in value:
        value = value.replace(_NUL, "")
    value = _SURROGATES.sub(_REPLACEMENT, value)
    if limit is not None and len(value) > limit:
        value = value[:limit]
    return value


def clean(value, limit: int | None = None, depth: int = 0):
    """``clean_text`` applied recursively to a JSON-ish structure.

    Returns a *new* object (the caller keeps ownership of its payloads); tuples
    become lists, since that is what a JSON column round-trips to anyway.
    """
    if isinstance(value, str):
        return clean_text(value, limit)
    if isinstance(value, dict):
        if depth > 12:                      # pathological nesting: keep it, but stop
            return value
        return {clean_text(k, limit) if isinstance(k, str) else k:
                clean(v, limit, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        if depth > 12:
            return value
        return [clean(v, limit, depth + 1) for v in value]
    return value
