# Local engine install — frozen API contract

Status: **frozen**. This document is the single source of truth for installing
engine CLIs on the machine that runs the backend itself ("local install"), as
opposed to the existing remote flow that dispatches installs to a worker
(`POST /api/runners/{runner_id}/engines/install`, `backend/app/api/routes/runners.py`).
Both implementation branches — backend and UI — implement against this document
alone. Do not change shapes here without changing both branches in the same
release; do not invent fields locally.

Nothing in this contract introduces a new schema, a new job store, or a new
recipe format. Local install reuses, unchanged:

- `EngineInstallIn` (`backend/app/api/routes/schemas.py`) — request body;
- `INSTALL_RECIPES` / `resolve_install_spec()` / `install_methods()` /
  `check_version()` (`backend/app/engines/registry.py`) — what may be
  installed, how a version is pinned, and which command runs;
- the shared in-memory `install_jobs` store (`backend/app/runners/installs.py`)
  — job lifecycle, progress, ring history.

---

## 1. Gate: `ALLOW_LOCAL_INSTALL`

Local install runs vendor installer scripts on the backend host with the
backend's privileges. It is therefore **off by default**.

- Env var: `ALLOW_LOCAL_INSTALL`
- Default: **off** (`False`) when unset.
- Accepted truthy values (same parsing as `ALLOW_YOLO`, see `config._flag`):
  `1`, `true`, `yes`, `on` (case-insensitive, surrounding whitespace ignored).
  Anything else, including `0`, `false`, and empty, means off.
- The flag is read at process start (like `settings.allow_yolo`) and holds until
  another value is saved in **Settings → Risky options**
  (`services/this_computer.py`), which applies at once. Changing `.env` itself
  takes a restart: the backend must not re-read `os.environ` per request.
- When off:
  - `POST /api/system/engines/install` → **403** with a message naming both
    ways to allow it (Settings, or `ALLOW_LOCAL_INSTALL=1` and a restart).
  - `GET /api/system/engines` still works and reports
    `"allow_local_install": false`.
- When on: the POST behaves as specified in §2.

`ALLOW_LOCAL_INSTALL` is independent of every other gate. In particular it is
not implied by `ALLOW_YOLO`, and it is unrelated to a worker's
`--allow-install` (`allow_install` capability) — local install never talks to
a worker.

---

## 2. `POST /api/system/engines/install` — start a local install

Status code on success: **202 Accepted**.

### Request

Body: exactly `EngineInstallIn` (no new fields, no changes to the schema):

| Field | Type | Rules |
|---|---|---|
| `engines` | `list[str]`, 1–8 items | Names from `installable_names()` (`INSTALL_RECIPES` keys: `claude`, `codex`, `copilot`, `qwen`, `opencode`, `gemini`). `demo` and `custom` are never installable. Duplicates are rejected. |
| `version` | `str \| null`, optional | Empty or null = latest. Otherwise a pinned release — see §5. |
| `timeout_s` | `float \| null`, optional | Default `900`. Valid range `[60, 3600]`; outside it, or non-numeric, is a **422** from pydantic (unchanged from the remote flow). |

### Validation and error codes (in this order)

| Condition | Status | Body |
|---|---|---|
| Gate off (§1) | 403 | `{"detail": "...ALLOW_LOCAL_INSTALL..."}` |
| Unknown engine name(s) | 400 | `{"detail": "unknown engine(s): … (installable: …)"}` |
| Duplicate engine name(s) | 400 | `{"detail": "duplicate engine(s): …"}` |
| `version` fails `check_version()` | 400 | `{"detail": "version must be a bare release token …"}` |
| A local install job is already running | 409 | `{"detail": "an install job is already running on this machine"}` |

The single-concurrency rule applies to the whole local target: at most one
unfinished job with `runner_id == "local"` at a time, enforced via
`install_jobs.progress_for("local")` (see §4). There is no offline / worker
version check — those are remote-flow concerns and do not apply locally.

### Response (202)

The same shape as the remote POST, with `runner_id` fixed to the sentinel:

```json
{
  "job_id": "<uuid hex>",
  "runner_id": "local",
  "status": "dispatched",
  "engines": ["claude", "codex"],
  "version": "",
  "timeout_s": 900.0,
  "specs": [
    {
      "name": "claude",
      "method": "script",
      "command": "curl -fsSL https://claude.ai/install.sh | bash",
      "env": {},
      "verify": ["claude", "--version"],
      "dirs": ["$HOME/.local/bin"],
      "source": "https://code.claude.com/docs/en/setup",
      "version": "",
      "note": ""
    }
  ]
}
```

`specs` is one `resolve_install_spec(name, version)` result per requested
engine, in request order. `version` is the validated token (`""` = latest).
The job is recorded in `install_jobs` *before* execution starts, so the
polling endpoint and the `install_in_progress` extension (§3) see it
immediately. Execution runs in a background task on the backend's event loop,
exactly as `_run_install_job` does for remote jobs.

---

## 3. `GET /api/system/engines` — extensions

The existing response keeps its `"engines"` list (one `EngineStatus` per
engine, unchanged). Four top-level fields are added:

```json
{
  "engines": [ /* EngineStatus dicts, unchanged */ ],
  "install_methods": {
    "claude": {
      "method": "script",
      "command": "curl -fsSL https://claude.ai/install.sh | bash",
      "source": "https://code.claude.com/docs/en/setup",
      "note": "",
      "command_version": "curl -fsSL https://claude.ai/install.sh | bash -s -- {version}",
      "pinnable": true
    }
  },
  "install_in_progress": null,
  "install_last": null,
  "allow_local_install": false
}
```

- `install_methods`: the return value of `install_methods()` — per installable
  engine, the exact latest-release command, its `source` URL, a `note` (e.g.
  Gemini's npm-only note), and `pinnable` (whether the recipe has a
  `command_version` template). The UI shows these before installing; it must
  not hard-code installer URLs.
- `install_in_progress`: `null`, or the compact snapshot of the running local
  job — `{"job_id", "engines", "started_at"}` (the same `_progress_out` shape
  used on machine details), from `install_jobs.progress_for("local")`.
- `install_last`: `null`, or the newest *finished* local job in full
  (`InstallJob.last_out()`: `job_id`, `runner_id` = `"local"`, `engines`,
  `version`, `status`, `error`, trimmed `progress` tail, trimmed `result`,
  `started_at`, `finished_at`), from `install_jobs.last_for("local")`. This
  keeps a failure visible after the panel that started it closed.
- `allow_local_install`: the §1 gate as a boolean. The UI hides/disables
  local install controls when this is `false`.

These fields are always present (never omitted), so the UI can rely on their
existence and only branch on `null` / `false`.

---

## 4. `GET /api/system/engines/install/{job_id}` — poll a local job

Response: `InstallJob.out()` — the same shape the remote poll endpoint
returns, with `runner_id` fixed to `"local"`:

```json
{
  "job_id": "<uuid hex>",
  "runner_id": "local",
  "engines": ["claude"],
  "version": "",
  "status": "running",
  "progress": [
    {"engine": "claude", "phase": "installing", "message": "…", "at": "…"}
  ],
  "result": null,
  "started_at": "…",
  "finished_at": null
}
```

- Unknown `job_id`, a job belonging to a different `runner_id`, or a job
  pushed out of the ring (or lost to a backend restart) → **404**
  `{"detail": "unknown install job"}`. Lookup goes through
  `install_jobs.get("local", job_id)` — the store itself enforces the
  `runner_id` match.
- `status` lifecycle: `dispatched` → `running` (first progress event) →
  one of `succeeded` | `partial` | `failed` | `timeout`. `cancelled`,
  `refused`, and `unknown_job` are remote-only and are never produced by a
  local job (there is no worker to refuse, and no transport to drop).
- `progress` entries use the existing phase vocabulary
  (`checking`, `installing`, `verifying`, `output`, `done`, `error`):
  one entry per milestone, plus one `output` entry per streamed installer
  line. Progress is fed through `install_jobs.on_progress()`, so the
  600-entry cap (oldest `output` lines dropped first, milestones kept) is
  identical to the remote flow.
- On completion the job is closed via `install_jobs.finish(job, result, status)`.
  `result` follows the remote result shape: `{"status": …, "error": …,
  "engines_out": [...]}` where each `engines_out` entry carries at least
  `name`, `status` (`succeeded` | `failed`), and `output_tail`; a successful
  entry may also carry `version_installed` (first line of the `verify` argv
  output). Job status is `succeeded` iff every requested engine installed
  and verified; `partial` if at least one did; `failed` if none did;
  `timeout` if the §2 `timeout_s` budget was exceeded (the running installer
  process is killed, not left orphaned).

### Execution semantics (backend only — the UI never sees a command run)

The backend executes the *resolved* spec itself, locally:

1. For each engine in request order: emit `checking`, run the spec's
   `command` through a shell with the spec's `env` merged into the process
   environment, streaming stdout/stderr lines as `output` progress entries.
2. Emit `installing` while the command runs; on exit code 0, emit
   `verifying` and run the spec's `verify` argv (no shell) to prove the CLI
   is present. A non-zero exit or a failed verify marks that engine failed
   and the job moves on to the next engine (it does not abort the batch).
3. The installer's `dirs` are used only to report where the binary landed
   when it is outside `PATH`; they never change which command runs.
4. The whole batch is bounded by `timeout_s` (plus the same 30 s dispatch
   slack the remote flow uses for its final frame — locally, slack covers
   only the verify step).

The backend never builds a command from a client-supplied string: the only
shell lines executed are `resolve_install_spec()` outputs for allowlisted
engine names, with the version substituted only through the recipe's own
`command_version` template.

---

## 5. Version pinning

Identical rules to the remote flow:

- `version` empty or null → latest; the spec uses the recipe's `command`.
- A non-empty `version` must pass `check_version()` — a bare release token
  matching `^[0-9A-Za-z][0-9A-Za-z.+-]{0,48}$` (e.g. `1.2.3`, `0.178.0`).
  Anything else (spaces, quotes, shell metacharacters) → **400**. This
  check always runs, before any job is created.
- When the recipe defines `command_version`, the token is substituted into
  that template. When it does not (a recipe without `command_version`),
  the pin is ignored and the latest-release `command` runs — the same
  fallback `resolve_install_spec()` already applies remotely. The UI must
  not offer a version input for engines where `install_methods[name].pinnable`
  is `false`; if it sends one anyway, the backend still validates the token
  and installs latest.

---

## 6. WebSocket event: `local.engine_install`

Published on the **global** bus channel (`bus.publish("global", …)`), in
parallel with the remote `runner.engine_install` events. Two kinds of
message, both with `kind: "local.engine_install"` and `runner_id: "local"`:

Progress (one per progress event, as it streams):

```json
{
  "kind": "local.engine_install",
  "job_id": "<uuid hex>",
  "runner_id": "local",
  "engine": "claude",
  "phase": "installing",
  "message": "…",
  "at": "…",
  "status": "running"
}
```

Terminal (once, when the job finishes):

```json
{
  "kind": "local.engine_install",
  "job_id": "<uuid hex>",
  "runner_id": "local",
  "status": "succeeded",
  "finished": true,
  "finished_at": "…",
  "error": "",
  "result": { /* trim_result(result) — same trimming as the remote flow */ }
}
```

`status` on a progress message is the job's current status
(`dispatched`/`running`); on the terminal message it is the final status
from §4. `error` is `""` on success and the failure reason otherwise — the
terminal message always carries the reason, so a panel that closed mid-run
can still explain the outcome. A dead global socket is never an error: the
publish is best-effort, as in the remote flow.

The UI listens for `local.engine_install` and must ignore
`runner.engine_install` events for local installs (and vice versa); the two
kinds never share a `job_id` namespace in practice, but the `kind` field is
the discriminator, not `job_id`.

---

## 7. The `local` sentinel and the shared store

- `runner_id` for every local job is the literal string **`"local"`**. It is
  a sentinel, not a row in the runners table: no `Runner` record exists for
  it, and local endpoints never look one up.
- Local jobs live in the same `install_jobs` singleton as remote jobs, keyed
  by `job_id` and namespaced by `runner_id`. Consequently:
  - a local job never blocks a remote job on a real machine and vice versa
    (the one-at-a-time rule is per `runner_id`);
  - `last_status()` may report a `"local"` key — consumers must tolerate it;
  - the 50-job ring is shared: a burst of remote jobs can push an old local
    job out, after which polling it answers 404 (§4). This is accepted,
    matching the remote flow's documented behaviour.
- `InstallJobs` itself needs no change: `new()`, `get()`, `progress_for()`,
  `last_for()`, `on_progress()`, and `finish()` already take a plain
  `runner_id` string.

---

## 8. File ownership — no shared files

The two branches touch **disjoint** file sets. Neither branch edits a file
owned by the other, and shared modules are consumed read-only.

### Backend branch owns

| File | Change |
|---|---|
| `backend/app/engines/local_install.py` | **New.** Local execution: runs resolved specs with `asyncio` subprocesses, streams progress, verifies, enforces `timeout_s`. |
| `backend/app/api/routes/system.py` | Add `POST /system/engines/install` and `GET /system/engines/install/{job_id}`; extend `GET /system/engines` per §3. |
| `backend/app/config.py` | Add the `ALLOW_LOCAL_INSTALL` flag (`_flag(..., False)`, exposed as `settings.allow_local_install`). |
| `.env.example` | Document `ALLOW_LOCAL_INSTALL=0`. |
| `backend/tests/test_local_install.py` | **New.** Gate, validation, pinning, store/sentinel behaviour, endpoint shapes. |

### UI branch owns

| File | Change |
|---|---|
| `backend/app/static/js/views/settings.js` | Render local install controls from `GET /api/system/engines` (§3), start installs via the §2 POST, poll §4, and subscribe to `local.engine_install` (§6). |

### Read-only for both branches (do not edit)

- `backend/app/api/routes/schemas.py` — `EngineInstallIn` is reused as-is.
- `backend/app/engines/registry.py` — recipes, `resolve_install_spec()`,
  `install_methods()`, `check_version()` are reused as-is.
- `backend/app/runners/installs.py` — the shared `install_jobs` store.
- `backend/app/api/routes/runners.py` — the remote flow is untouched.

If either branch finds it needs a change in a read-only file, stop and amend
this contract first — that is a third, coordinated change, not a local fix.

---

## 9. Acceptance checklist

Backend branch:

- [ ] `ALLOW_LOCAL_INSTALL` unset → POST is 403, `GET /system/engines`
      reports `"allow_local_install": false`.
- [ ] `ALLOW_LOCAL_INSTALL=1` → POST returns 202 with `runner_id: "local"`
      and resolved `specs`; a second concurrent POST is 409.
- [ ] Unknown / duplicate engines → 400; bad `version` token → 400;
      `timeout_s` out of `[60, 3600]` → 422.
- [ ] Pinned version uses `command_version` when present, latest otherwise.
- [ ] Polling returns `InstallJob.out()`; unknown `job_id` → 404; a finished
      job reports a final status from §4 and `finished_at`.
- [ ] `GET /system/engines` includes `install_methods`, `install_in_progress`,
      `install_last`, `allow_local_install` — always present.
- [ ] Global WS emits `local.engine_install` progress + terminal messages.

UI branch:

- [ ] Install controls render only when `allow_local_install` is true;
      per-engine commands come from `install_methods`, never hard-coded.
- [ ] Version input appears only for `pinnable` engines.
- [ ] Start → poll (and/or WS) → show progress, final status, and `error`
      reason; a reopened Settings view shows `install_last`.
- [ ] No `runner.engine_install` handling changes; no backend files edited.
