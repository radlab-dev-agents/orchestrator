# API spec — worker info + remote engine installation (API_SPEC)

Scope: new endpoints on the runners router (`backend/app/api/routes/runners.py`).
Companion docs: `docs/worker-engines-worker.md` (worker side), `docs/worker-engines-ui.md` (UI side).

**Hard rule: engines are installed with the vendor's own installer script**
(`curl -fsSL https://chatgpt.com/codex/install.sh | sh`), never with a package
manager by default. A package manager is used only where the vendor publishes no
script at all — today that is Gemini CLI, which Google ships as an npm package
(or a brew formula) only. Every command comes from the server-side allowlist
(install recipes) in `backend/app/engines/registry.py`; the worker executes what
it is given and never builds a command itself.

---

## 0. Install recipes (data in `registry.py`)

```python
# engine name -> how to install that CLI. The ONLY place that knows the installer
# URL, how to pin a version and how to verify the install.
INSTALL_RECIPES = {
    "claude":   {"method": "script", "command": "curl -fsSL https://claude.ai/install.sh | bash",
                 "command_version": "… | bash -s -- {version}", "env": {},
                 "verify": ["claude", "--version"], "dirs": ["$HOME/.local/bin"], "source": "…"},
    "codex":    {"method": "script", "command": "curl -fsSL https://chatgpt.com/codex/install.sh | sh",
                 "command_version": "… | sh -s -- --release {version}",
                 "env": {"CODEX_NON_INTERACTIVE": "1"}, …},
    "copilot":  {"method": "script", "command": "curl -fsSL https://gh.io/copilot-install | bash", …},
    "qwen":     {"method": "script", "command": "curl -fsSL https://qwen-code-assets.oss-cn-hangzhou.aliyuncs.com/"
                 "installation/install-qwen-standalone.sh | bash", …},
    "opencode": {"method": "script", "command": "curl -fsSL https://opencode.ai/v2/install | bash", …},
    "gemini":   {"method": "package", "manager": "npm", "package": "@google/gemini-cli",
                 "command": "npm install -g @google/gemini-cli", "note": "…", …},
}

INSTALL_TIMEOUT_DEFAULT = 900.0     # POST /engines/install default `timeout_s`
INSTALL_TIMEOUT_MIN = 60.0
INSTALL_TIMEOUT_MAX = 3600.0
INSTALL_VERSION_RE = r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,48}$"   # a pinned release, nothing else
INSTALL_MIN_WORKER_VERSION = "1.8"  # older workers only know `nash install <package>`

install_recipe(name) -> dict | None       # None -> not installable (demo, custom)
installable_names() -> list[str]          # the 6 keys above, in order
check_version(version) -> str             # "" = latest; ValueError on anything unsafe
resolve_install_spec(name, version) -> dict   # the `engines[]` entry, command finished
install_methods() -> dict[str, dict]      # UI-facing: method, command, source, note, pinnable
worker_supports_install(version) -> bool  # the connected worker understands `command`
```

`demo` and `custom` are **never** installable. The worker receives the *finished*
shell line (`command`), the installer's `env`, the `verify` argv and the `dirs`
the installer is known to put the binary into — so the server stays the single
source of truth for install syntax, and a version token is validated before it
can reach a shell line.

---

## 1. `GET /api/runners/{runner_id}` — machine details

404 `{"detail": "machine does not exist"}` when unknown.

Response = `_runner_out()` output **plus** live-merge and per-machine extras:

| field | type | source |
|---|---|---|
| `id, name, host, status, online, busy, max_concurrency, platform, version, scope, last_seen, created_at, secret_hint` | — | `_runner_out(row, hub.snapshot())` — capabilities win over the DB row |
| `engines` | `list[EngineInfo]` | live capabilities when the worker is online, otherwise the last stored `row.capabilities["engines"]` |
| `engines_live` | `bool` | `true` only when the `engines` list came from the live hub snapshot |
| `agents` / `commands` | `int` | counts of linked agents / commands |
| `tags` | `list[Tag]` | `embed_tags(db, out, "machine", id)` |
| `worker` | `object` | `{"connected_at": iso\|null, "allow_install": bool, "install_supported": bool}` — the connect capabilities; **missing keys ⇒ false** (old workers) |
| `install_in_progress` | `object\|null` | `{"job_id", "engines": [...names], "started_at"}` while a job is dispatched to this machine, else `null` |
| `install_last` | `object\|null` | the newest **finished** job (`job_id`, `engines`, `version`, `status`, `error`, `progress` (last 150), trimmed `result`, `started_at`, `finished_at`) — so a failure stays readable after the panel that watched it was closed |
| `install_methods` | `object` | `{engine: {"method", "command", "source", "note", "pinnable"}}` — what each Install button would run, shown before the click |

`EngineInfo` (as reported by the worker): `{"name": str, "label": str, "installed": bool, "version": str}`.

`GET /runners` (the list) adds `install_last_status` per machine — the status of
the newest finished job, so the list can flag a failure with one chip.

## 2. `POST /api/runners/{runner_id}/engines/install` — dispatch an install job

Request body:

| field | type | rules |
|---|---|---|
| `engines` | `list[str]` (1..8) | required; every name **must** be in `installable_names()`; duplicates rejected |
| `version` | `str` \| null | optional, empty/`null` = latest; applied to every engine in the request; must match `INSTALL_VERSION_RE` |
| `timeout_s` | `float` \| null | optional, default 900; outside [60, 3600] → 422 (pydantic) |

Behaviour (order matters):

1. 404 when the machine does not exist.
2. 400 `unknown engine(s): …` when any name is not in the recipe allowlist.
3. 400 `duplicate engine(s): …`.
4. 400 `version must be a bare release token …` — the token goes into a shell line.
5. 409 `machine is offline — start run-worker.sh on it` when `hub.get(id)` is `None`.
6. 409 `this machine runs worker 1.7 — update it on that machine …` when the
   connected worker is older than `INSTALL_MIN_WORKER_VERSION` (it would answer
   `unsupported install method` — better to refuse before dispatching).
7. 409 `an install job is already running on this machine`.
8. Otherwise: resolve the specs, store an `InstallJob` record (status
   `dispatched`, `started_at`, `specs`), and dispatch via `hub.dispatch(...)` as a
   background task. The payload follows WORKER_SPEC §1.

Response `202`:

```json
{"job_id": "…", "runner_id": "…", "status": "dispatched",
 "engines": ["claude", "codex"], "version": "1.2.3", "timeout_s": 900,
 "specs": [{"name": "claude", "method": "script",
            "command": "curl -fsSL https://claude.ai/install.sh | bash -s -- 1.2.3",
            "env": {}, "verify": ["claude", "--version"], "dirs": ["$HOME/.local/bin"],
            "source": "…", "version": "1.2.3", "note": ""}]}
```

Server-side `on_event` handler: forward worker progress events
(`engine_install_progress`) into the install record **and** broadcast
`{"kind": "runner.engine_install", "job_id", "runner_id", "engine", "phase",
"message", "at", "status"}` on the global WS (`/ws/global`).

The finish broadcast additionally carries `"finished": true`, `"finished_at"`,
`"error"` (the worker's reason) and a trimmed `"result"` — the panel must be able
to say *why* without a second request.

## 3. `GET /api/runners/{runner_id}/engines/install/{job_id}` — poll progress/result

In-memory store: `dict[job_id] -> InstallJob` (capped ring, newest 50, per runner).
Not persisted — a backend restart drops the history (404 afterwards).

Response:

| field | type |
|---|---|
| `job_id`, `runner_id`, `engines` (list of names), `version` | echo of the request |
| `status` | `dispatched` \| `running` \| `succeeded` \| `partial` \| `failed` \| `refused` \| `cancelled` \| `timeout` \| `unknown_job` (the job never ran or its connection was lost — e.g. dispatch error, worker disconnect; polling a job the store no longer knows is a 404) |
| `progress` | `list[{engine, phase, message, at}]` — `phase` ∈ `checking` \| `installing` \| `verifying` \| `output` \| `done` \| `error`; `output` is one line of the installer's own output, streamed while it runs. Capped at `PROGRESS_CAP` (600): the oldest `output` lines go first, the milestones never |
| `result` | `object\|null` — the worker's final `result` payload (WORKER_SPEC §2) once the job finished |
| `started_at`, `finished_at` | ISO timestamps (`finished_at` null while running) |

`install_last` (§1) is the same record, trimmed: the last 150 progress entries and
a `result` whose `text`/per-engine `output_tail` are cut to 4 000/2 000 chars.

## 4. Capability change (connect frame, worker → server)

The worker sends `allow_install: bool` and `version: str`. The server tolerates
their absence (old worker ⇒ `false` / unsupported); when `allow_install` is false
the endpoint still dispatches (the worker is the enforcement point and answers
`refused`), the UI just disables the buttons. When the version is below
`INSTALL_MIN_WORKER_VERSION` the endpoint refuses with a 409 instead.
