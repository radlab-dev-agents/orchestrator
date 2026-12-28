# UI spec — machine info panel + engine install (UI_SPEC)

Scope: `backend/app/static/js/views/machines.js`.
Companion docs: `docs/worker-engines-api.md`, `docs/worker-engines-worker.md`.

Two things the panel has to guarantee: **you see the install while it runs**
(the installer's own output, streamed), and **you see why it failed** — in the
panel, in the toast, and still after the panel was closed and reopened.

---

## 1. Entry points

- **Card view** / **List view**: the `Info` button → `openMachineInfo(ctx, runnerId)`.
- `Edit` / `New machine` modals stay as they are — info + install live in a
  separate, read-oriented modal so the rename flow is untouched.
- Both layouts show `installStatusChip(runner)` when
  `install_last_status` is set: `✓ install succeeded` / `✗ install failed` — the
  only hint the list gives that the panel has something to explain.

## 2. Machine info modal (`openMachineInfo`)

On open: `GET /api/runners/{id}`. Wide modal, sections top to bottom:

### 2.1 Header / identity

status pill · host · platform · `worker {version}` · last seen · agents/commands ·
load · tags · scope (collapsible) · install capability chip:

| state | chip |
|---|---|
| `worker.allow_install === false` | dim `installs disabled (--allow-install)` |
| `worker.install_supported === false` | warn `worker too old to install` (tooltip: update it on that machine) |
| otherwise | ok `installs: allowed (vendor installer)` |

### 2.2 Engines table (live engines)

One row per `engines` entry: Engine (name + label) · Installed ✓/✗ · Version ·
Auth hint · **Install** button.

Install button rules (all must hold, else disabled with an explanatory `title`):
`online === true` · `worker.install_supported !== false` ·
`worker.allow_install === true` · `installed === false` · no job in progress ·
the engine is installable (`demo`/`custom` render with no button at all).

Under the table, `installerCommandsHtml(runner)` renders a collapsible
"how installs run" list: per engine the method chip, the **exact command** that
will run and (for Gemini CLI) the note explaining why that one uses npm.

### 2.3 Install flow

1. Click **Install** → `confirmInstall(name)`: a modal that shows the machine, the
   command that will run there (mono block), the vendor's `source` link and any
   note. Cancel/Install.
2. `POST /api/runners/{id}/engines/install` with `{"engines": ["<name>"]}`; a
   failure toasts the server's `detail` (400 unknown engine / bad version, 409
   offline / worker too old / job already running).
3. The panel re-opens. The job is already `install_in_progress` on the server, so
   it opens attached: spinner, status, engines — and a `<pre>` log that fills
   **while the installer works** (`phase=output` lines are shown as they are;
   milestones are labelled `[engine] phase — message`).
4. Live updates: `/ws/global` `kind === "runner.engine_install"` for this
   `runner_id`/`job_id`; polling every 2 s stays as the fallback. A panel that
   opened with no job **adopts** one that appears (another tab started it).
5. `mergeInstallProgress(current, incoming)` is the merge rule: the poll's list is
   authoritative, but lines that only the WS has delivered are kept, and the
   finish frame (which carries no `progress`) leaves the log untouched. This is
   the regression the panel used to have — the log went blank exactly when the
   error appeared.
6. On a terminal status: `installOutcomeHtml(job)` renders a status pill, a
   `Reason:` notice with the worker's own message (`error`), and one line per
   engine (skipped / version / path / `<dir> added to the worker's PATH` / ✗
   error). The toast carries the same reason. Then the detail is re-fetched (the
   engines table shows the new state — the worker re-announces its capabilities
   after a successful install) and the list behind is re-rendered.
7. `install_last` (API_SPEC §1) renders the same outcome for a finished job when
   no job is running: "Last install — <time>", the reason, and a collapsible log.
   This is what makes a failure visible after the panel was closed, or after the
   job finished before the panel re-opened.

## 3. Fields the UI reads/writes (contract summary)

- Reads: the API_SPEC §1 response + §3 (`status`, `progress`, `result`, `error`).
- Writes: `POST …/engines/install` with `{engines: string[], version?: string|null}`.
  `version` is not exposed in the panel in v1 (latest only) — the field exists in
  the API for a later "pin version" control.
