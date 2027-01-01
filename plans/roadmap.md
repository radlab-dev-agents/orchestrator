# Planning — the roadmap

The README's [Known gaps](../README.md#known-gaps-next-steps) is the short version; this is
the full one, in the order the work should happen. Nothing here is scheduled — it is the
honest list of what the app does not do yet. Items closed since the last rewrite are listed
at the bottom so nobody re-plans them.

## 1. Migrations: types and drops

`./migrate.sh` adds tables and columns and never changes types or drops columns; those
changes are done by hand after a review. That holds while the schema only grows — the day
a column must change, one of:

- write the one-off `ALTER` by hand and let the migration log record it, or
- evaluate Alembic for the destructive cases only.

Non-destructive by default stays the rule either way: the startup auto-migration and
`./migrate.sh` must keep working on a database that already holds data. Adding
`triggers.timezone` (VARCHAR(64), default `''`) is exactly this kind of change.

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

## 5. Loops in flows — fan-out done, a plain repeat still open

A flow is a DAG: a cycle is refused where it is drawn except for conditional loops, which
must carry `max_iterations` (and the engine has a run-wide execution cap). The **fan-out
node** is in: one child run per item of a list, iteration state in the database like every
other node, a restart resumes mid-loop, nesting capped at three levels, and the item count
bounded by `max_items` (default 100, at most 1000). A step can also repeat until its check
passes (`until` / `until_tries`).

What is still missing:

- a **repeat** node — the same body N times without inventing a list (a `times` variant of
  the foreach node, with the same mirrors in the canvas, draft validation and tests).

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

Firing history and per-trigger zones are in: `TriggerFiring` records started/refused/missed
firings (`GET /api/triggers/{id}/firings`, `missed` in Planned), and a cron trigger carries
an IANA `timezone` evaluated with `ZoneInfo` — blank keeps the computer's own clock, so old
triggers behave as before. The same zone drives the next firing times, the missed windows
and the Planned canvas.

Still open:

- **missed windows** — a firing whose window passed while the app was down is written
  down and shown, never made up for (a run hours late may do harm). Decide whether an
  explicit "catch up" action should exist, or keep the current answer,
- narrow a rule-like policy for what a trigger may start when it wakes up after a long
  outage (today only `held_triggers` and `enabled` gate it).

## 8. In-place edits of a finished turn

A queued turn's prompt can be edited (`PATCH /api/turns/{id}`); a finished one cannot be
*changed in place*, and the reason is structural: the engine-side transcript (`--resume` /
`resume`) was built around the original input, so a changed prompt would make the CLI's
memory and the database disagree. The working answer is already there:
`POST /api/turns/{id}/regenerate` accepts an edited `prompt` and starts a **new chat
branch**, keeping the old answer on its branch. On an engine with `caps["fork"]` that
branch copies the parent's CLI session (`fork_from_engine_session_id` on `ChatBranch`,
turned into `--fork-session` / `codex exec fork` / `opencode --fork` by the runner), so no
text seed is needed; every other engine uses `with_context_prefix`. A fork is armed only
at the leaf of a branch — a CLI copy cannot truncate history — and the branch's own
`engine_session_id` takes over after its first turn.

Still open: editing a finished turn *without* creating a branch (a structural limit of
`--resume` / `resume` based transcripts, not a missing endpoint).

## Closed since the last rewrite

- **CI is live.** `.github/workflows/ci.yml` runs ruff, pytest, `e2e_smoke.py` and
  `drag_smoke.py` on pushes to `main` and pull requests; `ruff check .` is clean.
- **Agent commits read like normal commits** (project/git identity resolution, `Files:`
  and `Syqenza-*` trailers, `Co-authored-by`, merge messages, opt-in helper subjects and a
  per-project commit template).
- **Provider API keys are encrypted at rest** (Fernet in `services/secretbox.py`, with
  `SYQENZA_SECRET_KEY` or `DATA_DIR/secret.key`, plaintext fallback for old rows); the API
  returns only a masked preview, and backups carry the key only with secret values on.
- **Cron triggers carry their own timezone** (see 7).
- **Engine-session forking on branches** (`caps["fork"]` wired through regenerate,
  "branch from here", the local/remote runner and the three adapters, with the
  `with_context_prefix` fallback).
- **The fan-out item cap and conditional-loop `max_iterations`** (see 5).
