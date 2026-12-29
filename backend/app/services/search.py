"""Full-text search over transcripts.

`search_docs` holds one plain-text row per turn (prompt + answer); on SQLite a
companion FTS5 virtual table (`search_fts`) makes the query instant, on
PostgreSQL the same query falls back to `ILIKE` (fine at local-app scale, and
no dialect-specific SQL leaks into the ORM layer beyond this one branch).

The index is written inside the same transaction that finalizes the turn
(`runner._finalize`), so a finished turn is searchable the moment its status
lands, and a retry re-indexes automatically.
"""
from __future__ import annotations

import logging

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import ChatSession, SearchDoc, Turn

log = logging.getLogger("syqenza.search")

MAX_TEXT = 200_000        # a transcript is searchable, not archive-grade
SNIPPET_BEFORE = 80
SNIPPET_AFTER = 160


async def index_turn(db: AsyncSession, turn: Turn) -> None:
    """Upserts the search row for one turn. Safe to call repeatedly."""
    text = "\n".join(part for part in (
        (turn.prompt or "").strip(),
        (turn.result_text or "").strip(),
        (turn.error or "").strip(),
    ) if part)[:MAX_TEXT]
    try:
        # Look the doc up by turn_id — the primary key is the integer rowid
        # the FTS companion table needs, not the turn's UUID.
        doc = (await db.execute(sa.select(SearchDoc).where(
            SearchDoc.turn_id == turn.id))).scalars().first()
        if doc is None:
            doc = SearchDoc(turn_id=turn.id, session_id=turn.session_id,
                            text=text)
            db.add(doc)
        else:
            doc.text = text
            doc.session_id = turn.session_id
        await db.flush()
        if settings.is_sqlite:
            # Standalone FTS table: keep it in step by delete + insert.
            # `rowid` too: SQLite reuses ids of deleted rows, and a stale entry
            # under ours would make the insert fail and the turn unsearchable.
            await db.execute(sa.text(
                "DELETE FROM search_fts WHERE turn_id = :tid OR rowid = :rid"),
                {"tid": turn.id, "rid": doc.id})
            if text:
                await db.execute(sa.text(
                    "INSERT INTO search_fts (rowid, text, turn_id) "
                    "VALUES (:rid, :text, :tid)"),
                    {"rid": doc.id, "text": text, "tid": turn.id})
    except Exception:
        log.exception("could not index turn %s", turn.id)


async def forget_turns(db: AsyncSession, turn_ids: list[str]) -> None:
    """Drops the index entries of turns that are about to be deleted.

    `search_docs` follows its turn by foreign key; the FTS table knows nothing of
    that and has to be cleared by hand.
    """
    if not settings.is_sqlite:
        return
    for start in range(0, len(turn_ids), 500):
        chunk = turn_ids[start:start + 500]
        try:
            await db.execute(
                sa.text("DELETE FROM search_fts WHERE turn_id IN :ids")
                .bindparams(sa.bindparam("ids", expanding=True)), {"ids": chunk})
        except Exception:
            log.warning("could not clear the search index", exc_info=True)


def _match_expr(query: str) -> str:
    """FTS5 MATCH expression: every word quoted (AND), never raw user syntax."""
    terms = [f'"{w}"' for w in query.split() if w.strip('"')]
    return " ".join(terms[:8])


def _snippet(text: str, query: str) -> str:
    lowered = text.lower()
    pos = min((lowered.find(w.lower()) for w in query.split()
               if lowered.find(w.lower()) >= 0), default=0)
    start = max(0, pos - SNIPPET_BEFORE)
    end = min(len(text), pos + SNIPPET_AFTER)
    return ("…" if start else "") + text[start:end].replace("\n", " ") + \
        ("…" if end < len(text) else "")


async def search_turns(db: AsyncSession, query: str, limit: int = 30,
                       project_id: str | None = None) -> list[dict]:
    """Best matches newest-first: snippet + where to click."""
    query = (query or "").strip()
    if not query:
        return []
    turn_ids: list[str] | None = None
    if settings.is_sqlite and _match_expr(query):
        try:
            rows = (await db.execute(sa.text(
                "SELECT turn_id FROM search_fts WHERE search_fts MATCH :q "
                "LIMIT :lim"), {"q": _match_expr(query), "lim": limit * 3})
            ).scalars().all()
            turn_ids = list(rows)
        except Exception:
            log.warning("fts query failed, falling back to LIKE", exc_info=True)
            turn_ids = None

    stmt = sa.select(SearchDoc, Turn, ChatSession).join(
        Turn, Turn.id == SearchDoc.turn_id).join(
        ChatSession, ChatSession.id == Turn.session_id)
    if turn_ids is not None:
        if not turn_ids:
            return []
        stmt = stmt.where(SearchDoc.turn_id.in_(turn_ids))
    else:
        stmt = stmt.where(SearchDoc.text.ilike(f"%{query}%"))
    if project_id:
        # The chat knows its project; the index row never had it filled in.
        stmt = stmt.where(ChatSession.project_id == project_id)
    stmt = stmt.order_by(SearchDoc.updated_at.desc()).limit(limit)

    out: list[dict] = []
    for doc, turn, session in (await db.execute(stmt)).all():
        if not doc.text:
            continue
        out.append({
            "turn_id": turn.id,
            "session_id": turn.session_id,
            "session_title": session.title if session else "",
            "status": turn.status,
            "seq": turn.seq,
            "snippet": _snippet(doc.text, query),
            "finished_at": turn.finished_at.isoformat() if turn.finished_at else None,
        })
    return out
