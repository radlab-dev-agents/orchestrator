"""Conversation branches of a chat session: paths, forks and context text.

A session's turns form a tree by parent links: every turn points at the
previous turn on its path (`parent_id`), falling back to the previous turn
in the same branch by `seq` when no parent is recorded (the shape every
turn had before branches existed). A forked branch diverges at one turn:
its first turn either re-runs that turn's prompt (`fork_of_id` set, parent
skipping the turn — regenerate) or follows it (`forked_from_turn_id` on the
branch row — "branch from here", the branch starts empty).

The branch path is what the transcript shows and, for engines that cannot
fork a CLI session, what a fresh engine session is seeded with
(`context_text`): a checkpoint turn (a pinned summarize-me turn) replaces
everything before it, so continuations stay bounded however long the
conversation grows. Engines advertising `caps["fork"]` take the other road:
the branch carries the CLI session to copy (`fork_from_engine_session_id`)
and its first turn forks it, no text seed needed.
"""
from __future__ import annotations

import re

import sqlalchemy as sa

from ..engines.registry import get_engine
from ..models import ChatBranch, ChatSession, Turn

MAIN = "main"
_PROMPT_CAP = 2000
_RESULT_CAP = 6000
_TOTAL_CAP = 80_000


async def ensure_main_branch(db, session: ChatSession) -> ChatBranch:
    """The main branch row of a session, created on first use (sessions made
    before branches existed get theirs from the startup backfill; this is
    the lazy twin for any session created without one)."""
    row = await db.get(ChatBranch, (session.id, MAIN))
    if row is None:
        row = ChatBranch(session_id=session.id, branch_id=MAIN, name="main",
                         engine_session_id=session.engine_session_id)
        db.add(row)
        await db.flush()
    return row


def engine_can_fork(engine_name: str | None) -> bool:
    """Whether that adapter can copy a CLI session (`caps["fork"]`)."""
    if not engine_name:
        return False
    try:
        return bool(get_engine(engine_name).caps.get("fork"))
    except ValueError:               # an agent pointing at a removed engine
        return False


def fork_ref_of(branch: ChatBranch | None) -> str | None:
    """The CLI session a branch's first turn should fork from, when armed."""
    if branch is None or branch.engine_session_id:
        return None                 # already has its own session → plain resume
    return branch.fork_from_engine_session_id or None


async def forkable_session(db, session: ChatSession, agent, turn: Turn) -> str | None:
    """The CLI session id a fork at `turn` should copy, or None for the text seed.

    A CLI fork copies the WHOLE CLI conversation, so it is only honest when
    `turn` is the leaf of its branch — otherwise history after the fork point
    would silently ride along. Without a forkable id (or on an engine without
    `caps["fork"]`) the caller falls back to `with_context_prefix`, which every
    engine understands.
    """
    if agent is None or not engine_can_fork(agent.engine):
        return None
    branch_id = turn.branch_id or MAIN
    leaf = await leaf_turn(db, session.id, branch_id)
    if leaf is not None and leaf.id != turn.id:
        return None
    ref = turn.engine_session_id or ""
    if not ref:
        row = await get_branch(db, session.id, branch_id)
        ref = (row.engine_session_id if row else "") or ""
    if not ref and branch_id == MAIN:
        ref = session.engine_session_id or ""
    return ref or None


async def unique_branch_name(db, session_id: str, desired: str) -> str:
    """A branch name unused within the session: regenerating the same turn
    twice used to mint two identical 'from #2' branches."""
    names = set((await db.execute(
        sa.select(ChatBranch.name)
        .where(ChatBranch.session_id == session_id))).scalars().all())
    base = desired or "branch"
    if base not in names:
        return base
    n = 2
    while f"{base} ({n})" in names:
        n += 1
    return f"{base} ({n})"


async def get_branch(db, session_id: str, branch_id: str) -> ChatBranch | None:
    if branch_id == MAIN:
        session = await db.get(ChatSession, session_id)
        if session is not None:
            return await ensure_main_branch(db, session)
    return await db.get(ChatBranch, (session_id, branch_id))


async def _prev_in_branch(db, turn: Turn) -> Turn | None:
    return (await db.execute(
        sa.select(Turn)
        .where(Turn.session_id == turn.session_id,
               Turn.branch_id == turn.branch_id,
               Turn.seq < turn.seq)
        .order_by(Turn.seq.desc()).limit(1))).scalar_one_or_none()


async def parent_of(db, turn: Turn) -> Turn | None:
    """The previous turn on this turn's path (see module docstring)."""
    if turn.parent_id:
        parent = await db.get(Turn, turn.parent_id)
        if parent is not None and parent.session_id == turn.session_id:
            return parent
    if turn.fork_of_id:
        fork = await db.get(Turn, turn.fork_of_id)
        if fork is not None and fork.session_id == turn.session_id:
            return await parent_of(db, fork)
    return await _prev_in_branch(db, turn)


async def turn_path(db, turn: Turn) -> list[Turn]:
    """Root-to-turn chain, following `parent_of` (cycle-guarded)."""
    chain: list[Turn] = []
    seen: set[str] = set()
    current: Turn | None = turn
    while current is not None and current.id not in seen:
        seen.add(current.id)
        chain.append(current)
        current = await parent_of(db, current)
    chain.reverse()
    return chain


async def leaf_turn(db, session_id: str, branch_id: str) -> Turn | None:
    """The latest turn recorded on a branch (by seq), or None if it is empty."""
    return (await db.execute(
        sa.select(Turn)
        .where(Turn.session_id == session_id, Turn.branch_id == branch_id)
        .order_by(Turn.seq.desc()).limit(1))).scalar_one_or_none()


async def branch_path_turns(db, session_id: str, branch: ChatBranch) -> list[Turn]:
    """What the transcript shows for a branch: the path to its latest turn —
    or, for an empty fork, the path up to (and including) the fork turn."""
    leaf = await leaf_turn(db, session_id, branch.branch_id)
    if leaf is not None:
        return await turn_path(db, leaf)
    if branch.forked_from_turn_id:
        fork = await db.get(Turn, branch.forked_from_turn_id)
        if fork is not None and fork.session_id == session_id:
            return await turn_path(db, fork)
    return []


async def next_parent(db, session_id: str, branch: ChatBranch) -> Turn | None:
    """Where the next turn on this branch attaches: its leaf, or the fork
    turn for a branch that has no turns yet."""
    leaf = await leaf_turn(db, session_id, branch.branch_id)
    if leaf is not None:
        return leaf
    if branch.forked_from_turn_id:
        fork = await db.get(Turn, branch.forked_from_turn_id)
        if fork is not None and fork.session_id == session_id:
            return fork
    return None


async def branch_summaries(db, session: ChatSession) -> list[dict]:
    """Every branch of a session for the switcher (main first, then forks
    in creation order), with turn counts along each branch's own turns."""
    rows = (await db.execute(
        sa.select(ChatBranch)
        .where(ChatBranch.session_id == session.id)
        .order_by(sa.desc(ChatBranch.branch_id == MAIN),
                  ChatBranch.created_at))).scalars().all()
    if not rows:
        await ensure_main_branch(db, session)
        rows = [(await db.get(ChatBranch, (session.id, MAIN)))]
    counts = dict((await db.execute(
        sa.select(Turn.branch_id, sa.func.count())
        .where(Turn.session_id == session.id)
        .group_by(Turn.branch_id))).all())
    # What each branch's FIRST turn was regenerated from (None for main and
    # for "branch from here" forks) — the chat's variant pager reads it.
    first_fork: dict[str, str | None] = {}
    first_turn: dict[str, str] = {}
    for bid, tid, fid in (await db.execute(
            sa.select(Turn.branch_id, Turn.id, Turn.fork_of_id)
            .where(Turn.session_id == session.id)
            .order_by(Turn.seq))).all():
        if bid not in first_fork:
            first_fork[bid] = fid
            first_turn[bid] = tid
    active = session.active_branch_id or MAIN
    forks = {r.branch_id: r.forked_from_turn_id for r in rows}
    fork_seqs: dict[str, int | None] = {}
    fork_branch: dict[str, str] = {}
    wanted = [t for t in forks.values() if t]
    if wanted:
        got = (await db.execute(
            sa.select(Turn.id, Turn.seq, Turn.branch_id)
            .where(Turn.id.in_(wanted)))).all()
        fork_seqs = {tid: seq for tid, seq, _b in got}
        fork_branch = {tid: b for tid, _s, b in got}
    out = []
    for row in rows:
        out.append({
            "id": row.branch_id,
            "name": row.name or row.branch_id,
            "forked_from_turn_id": row.forked_from_turn_id,
            "forked_from_seq": fork_seqs.get(row.forked_from_turn_id or ""),
            "first_fork_of_id": first_fork.get(row.branch_id),
            "first_turn_id": first_turn.get(row.branch_id),
            "forked_from_branch_id": fork_branch.get(row.forked_from_turn_id or ""),
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "is_active": row.branch_id == active,
            "pending_cli_fork": bool(fork_ref_of(row)),
            "turns": counts.get(row.branch_id, 0),
        })
    return out


_BRANCH_CTX_RE = re.compile(
    r"<branch-context>(?:(?!<branch-context>).)*?</branch-context>\s*", re.S)


def strip_branch_context(text: str) -> str:
    """Remove every `<branch-context>…</branch-context>` seed block, nested
    ones included (a forked turn's own seed must not ride into the next
    seed — that duplicated ancestors and showed machinery as conversation)."""
    text = text or ""
    previous = None
    while previous != text:            # each pass peels the innermost layer
        previous = text
        text = _BRANCH_CTX_RE.sub("", text)
    return text


def clean_prompt(text: str) -> str:
    """The user's own words of a stored prompt: no branch seed, no Draft-flow
    catalog section (queue-time baggage that belongs neither in a context
    seed nor in an export)."""
    text = strip_branch_context(text)
    cut = text.find("\n\n<flow-draft")
    if cut >= 0:
        text = text[:cut]
    return text.strip()


def _excerpt(text: str, cap: int) -> str:
    text = text or ""
    if len(text) <= cap:
        return text
    return text[:cap] + "… [truncated]"


def context_text(path: list[Turn]) -> str:
    """The transcript text a fresh engine session is seeded with: prompts and
    answers along the path — from the latest checkpoint onwards when the
    path has one (its summary stands in for everything before it)."""
    start = 0
    for i, turn in enumerate(path):
        if turn.checkpoint and turn.status == "succeeded" and (turn.result_text or "").strip():
            start = i
    blocks: list[str] = []
    for turn in path[start:]:
        head = f"--- turn #{turn.seq} ---"
        if turn.checkpoint:
            head += " (checkpoint summary)"
        user = _excerpt(clean_prompt(turn.prompt or ''), _PROMPT_CAP).strip()
        answer = _excerpt(turn.result_text or '', _RESULT_CAP).strip()
        if not user and not answer:
            continue                    # a turn that was only scaffolding
        block = f"{head}\nuser: {user}"
        if answer:
            block += f"\nagent: {answer}"
        blocks.append(block)
    # Bound the whole seed: drop the oldest blocks (never the checkpoint head).
    total = sum(len(b) for b in blocks)
    while total > _TOTAL_CAP and len(blocks) > 1:
        total -= len(blocks.pop(1 if start and blocks and path[start].checkpoint else 0))
    return "\n".join(blocks)


def with_context_prefix(prompt: str, path: list[Turn]) -> str:
    """`prompt` preceded by the branch-ancestors context, when there is any."""
    if not path:
        return prompt
    ctx = context_text(path)
    if not ctx.strip():
        return prompt
    return f"<branch-context>\n{ctx}\n</branch-context>\n\n{prompt}"
