# Planning — the roadmap

The README's [Known gaps](README.md#known-gaps-next-steps) is the short version; this is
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

## 3. Approval rules in the UI

"Remember for this session" writes an `approval_rules` row, but there is nowhere to see
or edit what is already remembered — a rule disappears only together with its session or
agent.

- list the rules (agent, session, matched call, age),
- delete or narrow one without touching the session,
- show on the agent card how many rules it carries.

## 4. The approval bridge for Codex

The bridge (`--permission-prompt-tool`, `tools/mcp_approval.py`, the card in the chat)
covers Claude Code. `codex exec` has no counterpart, so on Codex the permission preset and
the sandbox remain the answer. When the CLI grows an equivalent, the bridge should be
engine-agnostic enough to switch on with one adapter change — until then this stays open.

## 5. Loops in flows

A flow is a DAG: a cycle is refused where it is drawn and the engine never revisits a
node. The missing piece is the *controlled* loop:

- a bounded repeat / foreach node (one iteration per list item — per file, per ticket),
- iteration state in the database like every other node (a restart resumes mid-loop),
- a hard cap on iterations, so a loop can never outlive its run.

The graph stays acyclic — the loop is a node, not a back edge.

## 6. Full-text search in transcripts

Nothing searches chats, turns or run events today.

- SQLite: FTS5 fed from the event flush; PostgreSQL: `tsvector` + GIN,
- a search box in Sessions (and in a run's timeline) linking straight to the turn,
- maintenance inside the existing retention loop — no second process.

## 7. Trigger follow-ups

Triggers fire; what surrounds the firing is thin:

- **firing history** — only `last_fired_at` survives: record what fired, when, with which
  inputs and which run it started (Planned shows the *next* cron firing, not the past),
- **timezone policy** — cron is evaluated in the server's local time; make that explicit
  per trigger instead of implicit,
- **missed windows** — a firing whose window passed while the app was down is silently
  skipped; decide and show whether that stays the answer.
