# API spec — worker info + remote engine installation (API_SPEC)

Scope: new endpoints on the runners router (`backend/app/api/routes/runners.py`).
Companion docs: `docs/worker-engines-worker.md` (worker side), `docs/worker-engines-ui.md` (UI side).
Hard rule: engines are installed with **`nash`** — **never npm** — and only from the
server-side allowlist (install recipes) in `backend/app/engines/registry.py`.

---

## 0. Install recipes (new data in `registry.py`)

```python
# engine name -> nash install recipe. The ONLY place that knows HOW to install a CLI.
INSTALL_RECIPES: dict[str, dict] = {
    "claude":   {"manager": "nash", "package": "claude-code",   "verify": ["claude", "--version"]},
    "codex":    {"manager": "nash", "package": "codex-cli",     "verify": ["codex", "--version"]},
    "copilot":  {"manager": "nash", "package": "copilot-cli",   "verify": ["copilot", "--version"]},
    "qwen":     {"manager": "nash", "package": "qwen-code",     "verify": ["qwen", "--version"]},
    "opencode": {"manager": "nash", "package": "opencode-ai",   "verify": ["opencode", "--version"]},
    "gemini":   {"manager": "nash", "package": "gemini-cli",    "verify": ["gemini", "--version"]},
}

INSTALL_TIMEOUT_DEFAULT = 900.0     # POST /engines/install default `timeout_s`
INSTALL_TIMEOUT_MIN = 60.0
INSTALL_TIMEOUT_MAX = 3600.0

def install_recipe(name: str) -> dict | None: ...     # None -> not installable (demo, custom)
def installable_names() -> list[str]: ...             # the 6 keys above, in order
```

`demo` and `custom` are **never** installable. The worker builds the command as
`nash install <package>` (plus `@<version>` when `version` is given) — it receives the
*package name*, the *manager* ("nash") and the *verify* argv, so the server stays the single
source of truth for install syntax.

---

## 1. `GET /api/runners/{runner_id}` — machine details

New endpoint (none exists today). 404 `{"detail": "machine does not exist"}` when unknown.

Response = `_runner_out()` output **plus** live-merge and per-machine extras:

| field | type | source |
|---|---|---|
| `id, name, host, status, online, busy, max_concurrency, platform, version, scope, last_seen, created_at, secret_hint` | — | `_runner_out(row, hub.snapshot())` (runners.py:23) — capabilities win over the DB row |
| `engines` | `list[EngineInfo]` | live capabilities when the worker is online (`hub.snapshot()[id]["capabilities"]["engines"]`), otherwise the last stored `row.capabilities["engines"]` |
| `engines_live` | `bool` | `true` only when the `engines` list came from the live hub snapshot (stale-cache marker for the UI) |
| `agents` | `int` | count of `Agent.runner_id == id` (same query as the list endpoint) |
| `commands` | `int` | count of `CommandDef.runner_id == id` |
| `tags` | `list[Tag]` | `embed_tags(db, out, "machine", id)` |
| `worker` | `object` | live connection info: `{"connected_at": iso|null, "allow_install": bool}` — `allow_install` comes from the connect capabilities (new worker flag, see WORKER_SPEC); **missing key ⇒ `false`** (old workers) |
| `install_in_progress` | `object|null` | `{"job_id", "engines": [...names], "started_at"}` when an install job is currently dispatched to this machine, else `null` (from the in-memory install store, §3) |

`EngineInfo` (as reported by the worker today, worker.py:107-110):
`{"name": str, "label": str, "installed": bool, "version": str}`.

## 2. `POST /api/runners/{runner_id}/engines/install` — dispatch an install job

Request body:

| field | type | rules |
|---|---|---|
| `engines` | `list[str]` (1..8) | required; every name **must** be in `installable_names()`; duplicates rejected |
| `version` | `str` \| null | optional, empty/`null` = latest; applied to every engine in the request |
| `timeout_s` | `float` \| null | optional, default 900; outside [60, 3600] → 422 (pydantic) |

Behaviour (order matters):

1. 404 when the machine does not exist.
2. 400 `unknown engine(s): …` when any name is not in the recipe allowlist (`demo`, `custom` included).
3. 409 `{"detail": "machine is offline — start run-worker.sh on it"}` when `hub.get(id)` is `None`.
4. 409 `{"detail": "an install job is already running on this machine"}` when `install_in_progress` is set.
5. Otherwise: generate `job_id` (= `uuid4`), store an `InstallJob` record (status `dispatched`,
   `started_at`), and dispatch via `hub.dispatch(id, payload, on_event, timeout)` as a
   background task. The job payload follows WORKER_SPEC §1.

Response `202`:

```json
{"job_id": "…", "runner_id": "…", "status": "dispatched",
 "engines": ["claude", "codex"], "version": null, "timeout_s": 900}
```

Server-side `on_event` handler: forward worker progress events (`engine_install_progress`)
into the install record **and** broadcast `{"kind": "runner.engine_install", "job_id", "runner_id", …}`
on the global WS (`/ws/global`) so open Machines views update live.

## 3. `GET /api/runners/{runner_id}/engines/install/{job_id}` — poll progress/result

In-memory store: `dict[job_id] -> InstallJob` (capped ring, newest 50, per runner).
Not persisted — a backend restart drops the history (404 afterwards).

Response:

| field | type |
|---|---|
| `job_id`, `runner_id`, `engines` (list of names), `version` | echo of the request |
| `status` | `dispatched` \| `running` \| `succeeded` \| `partial` \| `failed` \| `refused` \| `cancelled` \| `timeout` \| `unknown_job` (the job never ran or its connection was lost, e.g. dispatch error, worker disconnect; polling a job the store no longer knows — restart or ring eviction — is a 404) |
| `progress` | `list[{engine, phase, message, at}]` — `phase` ∈ `checking` \| `installing` \| `verifying` \| `done` \| `error`; appended from worker events |
| `result` | `object|null` — the worker's final `result` payload (WORKER_SPEC §2) once the job finished |
| `started_at`, `finished_at` | ISO timestamps (`finished_at` null while running) |

## 4. Capability change (connect frame, worker → server)

The worker adds one key to its connect capabilities: `allow_install: bool` (see WORKER_SPEC §3).
The hub/server must **tolerate its absence** (old worker ⇒ `false`); when `false`, the install
endpoint still dispatches (the worker is the enforcement point and answers `refused`), the UI
just disables the buttons. No new server-side flag is stored.