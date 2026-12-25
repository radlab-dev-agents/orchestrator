# Planning — the roadmap

The README's [Known gaps](../README.md#known-gaps-next-steps) is the short version; this is
the full one, in the order the work should happen. Nothing here is scheduled — it is the
honest list of what the app does not do yet.

## 1. Migrations: types and drops

`./migrate.sh` adds tables and columns and never changes types or drops columns; those
changes are done by hand after a review. That holds while the schema only grows — the day
a column must change, one of:

- write the one-off `ALTER` by hand and let the migration log record it, or
- evaluate Alembic for the destructive cases only.

Non-destructive by default stays the rule either way: the startup auto-migration and
`./migrate.sh` must keep working on a database that already holds data.

## 2. Remote machines: file transfer, merge, tunneling

- **File transfer** — only the diff travels (`status` + patch). Untracked artifacts and
  anything a patch cannot carry stay on the machine; the worker needs a bounded file sync
  before a remote run can be reviewed like a local one.
- **Server-side merge** — today you merge where the repository lives. The server could
  fetch the worker's branch instead, but only when the remote repository is reachable
  from it.
- **Tunneling** — deliberate non-goal: the worker connects *out* over `ws://`/`wss://`, so
  NAT is already handled. On a public network put HTTPS in front of the app (reverse
  proxy); no built-in tunnel.

## 3. Approval rules in the UI — done, one piece left

The chat header's **rules** button lists the session's rules (`GET /api/approval-rules`)
and forgets them one by one (`DELETE`), so a rule no longer dies only with its session.

Still open:

- show on the agent card how many rules it carries (the agent is the other half of the
  pair the rule matches on),
- narrow a rule (tool pattern, expiry) instead of only allow/deny + forget.

## 4. The approval bridge for Codex

The bridge (`--permission-prompt-tool`, `tools/mcp_approval.py`, the card in the chat)
covers Claude Code. `codex exec` has no counterpart, so on Codex the permission preset and
the sandbox remain the answer. When the CLI grows an equivalent, the bridge should be
engine-agnostic enough to switch on with one adapter change — until then this stays open.

## 5. Loops in flows — fan-out done, repeat still open

A flow is a DAG: a cycle is refused where it is drawn and the engine never revisits a
node. The **fan-out node** is in (one child run per item of a list, iteration state in
the database like every other node, a restart resumes mid-loop, nesting capped at three
levels). What is still missing:

- a **repeat** node — the same body N times (fan-out needs a list; a plain "run it five
  times" should not require inventing one),
- a hard cap on the *item count* of a fan-out (today the list's own length is the only
  bound — a runaway expression could spawn thousands of child runs).

The graph stays acyclic — the loop is a node, not a back edge.

## 6. Full-text search in transcripts — done, PostgreSQL path is a fallback

The search box in Sessions finds turns by full text (`GET /api/search`): every finished
turn is indexed in the transaction that finalizes it — FTS5 on SQLite, an `ILIKE` scan on
PostgreSQL — with a snippet that jumps to the conversation.

Still open:

- PostgreSQL: `tsvector` + GIN instead of the `ILIKE` fallback (fine at local-app scale,
  not at tens of thousands of turns),
- the same box over a run's timeline (run events, not only chat turns),
- folding the index into the retention loop (a turn deleted by `EVENT_RETENTION_DAYS`
  leaves its `search_docs` row until the cascade of a session delete — cheap, but untidy).

## 7. Trigger follow-ups

Triggers fire; what surrounds the firing is thin:

- **firing history** — only `last_fired_at` survives: record what fired, when, with which
  inputs and which run it started (Planned shows the *next* cron firing, not the past),
- **timezone policy** — cron is evaluated in the server's local time; make that explicit
  per trigger instead of implicit,
- **missed windows** — a firing whose window passed while the app was down is silently
  skipped; decide and show whether that stays the answer.

## 8. Editing a completed turn

A queued turn's prompt can be edited (`PATCH /api/turns/{id}`); a finished one cannot,
and the reason is structural: the engine-side transcript (`--resume` / `resume`) was
built around the original input, so a changed prompt would make the CLI's memory and the
database disagree. Doing it properly means forking the engine session at edit time —
start a new engine session whose first turn is the edited prompt (keeping the old one for
the record), which every engine adapter must support explicitly. Until then the honest
answer for "I mistyped the last message" is **run again** with the correction.
