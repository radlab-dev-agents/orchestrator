# Worker spec — `engine_install` job + `--allow-install` gate (WORKER_SPEC)

Scope: `worker/worker.py` (and the new CLI flag in `main()`).
Companion docs: `docs/worker-engines-api.md`, `docs/worker-engines-ui.md`.
Hard rule: the worker installs CLIs with **`nash`** only. There is no npm/pip/brew path
anywhere in the worker; if `nash` is missing on the machine the job fails with a clear message.

---

## 1. Job payload (server → worker, `{"type": "job", "payload": …}`)

Dispatched through the existing job frame — `run_job()` (worker.py:313) gains a third branch:
`kind == "script"` → `run_script_job` (unchanged), `kind == "engine_install"` → **new
`run_install_job()`**, everything else stays an engine turn. The WS loop itself needs no new
frame types; `cancel` already works because the install subprocess is registered in `self._procs`.

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"engine_install"` | yes | discriminator |
| `turn_id` | `str` (uuid) | yes | job identity; reused by `cancel` / result routing exactly like script jobs |
| `engines` | `list[object]` | yes | one entry per engine to install, already resolved server-side from the recipe allowlist: `{"name": "claude", "package": "claude-code", "manager": "nash", "verify": ["claude", "--version"], "version": "" }`. The worker **executes what it is given** and never invents package names; unknown `manager` (anything ≠ `"nash"`) ⇒ per-engine error `"unsupported install manager"`. |
| `timeout_s` | `float` | no | total budget for the whole job (default 900), enforced like in `run_script_job` (kill process group on timeout) |
| `cwd` / `project_root` | `str` | no | accepted and ignored (install is machine-wide); path-map not applied |

## 2. `run_install_job()` — behaviour (pattern: `run_script_job`, worker.py:250)

1. Build the `result` skeleton, `kind: "engine_install"`, `status: "failed"`, plus
   `engines_out: []` and `error: ""` (same shape discipline as script jobs: one `result`,
   sent in `finally`).
2. **Gate:** if `not self.args.allow_install` → `status: "refused"`,
   `error: "install is disabled on this worker — restart it with --allow-install"`, send
   result, stop. The refusal must be visible to the server, not a silent no-op.
3. Per engine, sequentially (never parallel — two installs may fight over the package store):
   - `phase=checking`: `shutil.which(name)` — if already installed, record
     `skipped: "already installed"` with the current version and continue.
   - `phase=installing`: emit a progress event (below), then run
     `create_subprocess_shell("nash install <package>" + (f"@{version}" if version else ""))`
     with `start_new_session=True`; register the process under `turn_id` in `self._procs`
     (swap-in as each engine's process starts so `cancel` kills the current one), enforce the
     remaining timeout budget; on timeout kill the group like `run_script_job` does.
   - `phase=verifying`: re-probe with the `verify` argv (subprocess, 20 s timeout, same as
     `registry._probe`); record the resulting `version`. Note: the worker process PATH is
     frozen at start — a freshly installed binary outside that PATH reports `version: ""` and
     `verified: false`, which is not a failure by itself (exit code 0 decides success).
   - `phase=done|error`: record `exit_code`, tail of output (last 20 000 chars, same cap).
4. `cancel` support: `turn_id in self.cancelled` before the first engine ⇒
   `status: "cancelled"`; a cancel mid-job kills the current process group ⇒ that engine gets
   `error: "cancelled by the user"`, overall status `cancelled`.
5. Final status: `succeeded` (all installed/skipped ok) · `partial` (some failed, some ok) ·
   `failed` (first/all failed) · `refused` · `cancelled` · `timeout`.

### Progress events (worker → server, via the existing outbox)

```json
{"type": "event", "payload": {"turn_id": "…", "events": [
  {"kind": "engine_install_progress", "engine": "claude",
   "phase": "installing", "message": "nash install claude-code", "at": "iso8601"}]}}
```

`phase` ∈ `checking|installing|verifying|done|error`. Emitted through `self.send("event", …)`
so the flusher handles it; the server's `on_event` handler (API_SPEC §2) forwards it.

### Final `result` payload (worker → server)

Same envelope as `run_script_job` (`turn_id`, `kind`, `runner_name`, `status`, `exit_code`,
`error`, `text`, `duration_s`) plus:

| field | type | meaning |
|---|---|---|
| `kind` | `"engine_install"` | |
| `engines_out` | `list` | one entry per requested engine: `{"name", "package", "version_requested", "version_installed", "exit_code", "skipped", "output_tail", "error"}` |
| `exit_code` | `int|null` | 0 when `succeeded`, non-zero when any engine failed |
| `text` | `str` | concatenated per-engine output (capped at 20 000 chars total) |

## 3. CLI gate `--allow-install` (new flag in `main()`, worker.py:602)

| flag | default | effect |
|---|---|---|
| `--allow-install` | **off** (`store_true`) | without it every `engine_install` job is answered with `status: "refused"` (§2.2) |

The connect frame capabilities (worker.py:540) gain one key:
`"allow_install": bool(args.allow_install)`. The server uses it only for UI hinting; the
worker remains the enforcement point. Old workers that don't send it are treated as `false`.

`engine_capabilities()` (worker.py:107) is unchanged — it still only reports
name/label/installed/version; install state is refreshed naturally because the server re-reads
capabilities on the next connect (or the UI can re-request `GET /api/runners/{id}`; a full
re-`discover()` per detail request is out of scope).