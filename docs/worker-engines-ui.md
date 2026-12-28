# UI spec — machine info panel + engine install (UI_SPEC)

Scope: `backend/app/static/js/views/machines.js` (currently: list/card views with an
"Edit machine" modal that has only Name + Tags — machines.js:139-168).
Companion docs: `docs/worker-engines-api.md`, `docs/worker-engines-worker.md`.

## 1. Entry points

- **Card view**: new `Info` button in `.card-foot` (next to `Edit`, machines.js:44-49) →
  `openMachineInfo(ctx, runnerId)`.
- **List view**: same `Info` button in the row actions cell (machines.js:82-87).
- `Edit` / `New machine` modals stay as they are — info + install live in a **separate,
  read-oriented modal** so the rename flow is untouched.

## 2. Machine info modal (`openMachineInfo`)

On open: `GET /api/runners/{id}` (API_SPEC §1). Wide modal, sections top to bottom:

### 2.1 Header / identity

| UI element | field |
|---|---|
| title `Machine — {name}` | `name` |
| status pill (reuse `statusPill`) | `status` / `online` |
| host · platform | `host`, `platform` |
| worker version · last seen | `version`, `last_seen` (`fmtTime`, "never connected yet" fallback) |
| agents / commands counts | `agents`, `commands` |
| load | `busy`/`max_concurrency` (only when online) |
| tags | `tags` (read-only `renderTags`) |
| scope (mono list, collapsible) | `scope` |
| install capability badge | `worker.allow_install` — green chip `installs via nash: allowed` / dim chip `installs disabled (--allow-install)`; tooltip when `engines_live === false`: "engine data from last connection — machine is offline" |

### 2.2 Engines table (live engines)

One row per entry of `engines` (API_SPEC §1, `EngineInfo`):

| column | content |
|---|---|
| Engine | `name` + `label` |
| Installed | ✓ / ✗ icon from `installed` |
| Version | `version` (empty ⇒ "—") |
| Auth hint | `auth_hint` when non-empty (small warn text) |
| Action | **Install** button |

Install button rules (all must hold, else the button is disabled with an explanatory `title`):
`online === true` · `worker.allow_install === true` · `installed === false` ·
engine name is in the installable set (the list endpoint/detail response only offers engines
the server recognizes; `demo`/`custom` render with no button).

### 2.3 Install flow

1. Click **Install** → `confirmAction` ("Install `<name>` on this machine via `nash`?") →
   `POST /api/runners/{id}/engines/install` body `{"engines": ["<name>"]}`.
   - `409` → toast the server's `detail` (offline / already running).
   - `202` → row switches to a spinner + phase text; poll
     `GET /api/runners/{id}/engines/install/{job_id}` every 2 s (and stop on `finished_at`).
2. Progress rendering: append `progress[]` entries (`engine`, `phase`, `message`) to a small
   `<pre class="mono tiny">` log inside the modal; `phase` labels: checking / installing /
   verifying / done / error.
3. On terminal `status`: toast (`succeeded` ok, `partial`/`failed`/`timeout` err,
   `refused` err with the worker's message), refresh the detail (`GET /api/runners/{id}`)
   so the engines table shows the new `installed`/`version`, and re-render the underlying
   list via `machinesView([], ctx)`.
4. Optional live updates: subscribe to `/ws/global` for
   `kind === "runner.engine_install"` matching this `job_id`/`runner_id` to refresh progress
   without polling (polling stays as the fallback).
5. While `install_in_progress` is non-null (from §2 detail), the modal opens with the job
   already attached (spinner + log) and all Install buttons disabled.

## 3. Fields the UI reads/writes (contract summary)

- Reads: everything in API_SPEC §1 response + §3 (`status`, `progress`, `result`).
- Writes: `POST …/engines/install` with `{engines: string[], version?: string|null}`.
  `version` is not exposed in the modal in v1 (empty/latest only) — the field exists in the
  API for a later "pin version" control.
- No new chips on the cards/list rows in v1 beyond the existing engine chips (they already
  show installed/✗); the ✗ chip on an online machine with `allow_install` gets the same
  Install affordance only inside the info modal.