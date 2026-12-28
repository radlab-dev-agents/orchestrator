# Worker spec — `engine_install` job + `--allow-install` gate (WORKER_SPEC)

Scope: `worker/worker.py` (and the CLI flag in `main()`).
Companion docs: `docs/worker-engines-api.md`, `docs/worker-engines-ui.md`.

**Hard rule: the worker installs CLIs with the vendor's own installer script**
(`curl -fsSL https://chatgpt.com/codex/install.sh | sh`). There is no npm/pip/brew
path unless the recipe says so (Gemini CLI today). The command is *finished* by
the server — this side executes what it is given and never builds one, so it can
never invent a package name or a URL.

---

## 1. Job payload (server → worker, `{"type": "job", "payload": …}`)

Dispatched through the existing job frame — `run_job()` branches on `kind`:
`"script"` → `run_script_job`, `"engine_install"` → `run_install_job()`, anything
else stays an engine turn. No new WS frame types; `cancel` already works because
the installer process is registered in `self._procs`.

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"engine_install"` | yes | discriminator |
| `turn_id` | `str` (uuid) | yes | job identity; reused by `cancel` / result routing |
| `engines` | `list[object]` | yes | one entry per engine, already resolved server-side: `{"name", "method" ("script"\|"package"), "command" (the finished shell line), "env", "verify": [argv], "dirs": [paths], "source", "version", "note"}`. An entry whose `method` is anything else (or with an empty `command`) ⇒ per-engine error `"unsupported install method"` |
| `timeout_s` | `float` | no | total budget for the whole job (default 900), enforced like in `run_script_job` (kill the process group on timeout) |
| `cwd` / `project_root` | `str` | no | accepted and ignored (install is machine-wide); path-map not applied |

## 2. `run_install_job()` — behaviour (pattern: `run_script_job`)

1. Build the `result` skeleton, `kind: "engine_install"`, `status: "failed"`, plus
   `engines_out: []` and `error: ""` (one `result`, sent in `finally`).
2. **Gate:** `not self.args.allow_install` → `status: "refused"`,
   `error: "install is disabled on this worker — restart it with --allow-install"`.
   The refusal is visible to the server, not a silent no-op.
3. Per engine, sequentially (never parallel — two installers may fight):
   - `phase=checking`: `shutil.which(name)` — already installed ⇒ record
     `skipped: "already installed"` with the current version and continue.
   - `phase=installing`: emit the command itself as the progress message, then run
     `create_subprocess_shell(command, stdout=PIPE, stderr=STDOUT,
     start_new_session=True, env={**os.environ, **env})`; register the process
     under `turn_id` in `self._procs` so `cancel` kills the current one.
   - `phase=output`: **streamed**, one event per line of the installer's own
     output (`iter_lines`, so no line-length limit), ANSI colour codes stripped.
     Up to `INSTALL_OUTPUT_EVENT_CAP` (300) lines per engine go live; the last
     `INSTALL_OUTPUT_TAIL_LINES` (400) are kept in `output_tail` regardless.
   - timeout: `wait_for` around the stream *and* around `proc.wait()`; on expiry
     kill the group and raise `TimeoutError` (the job becomes `timeout`).
   - failure: `error` is `"exit code N: <last output line>"` — the reason, not
     just the code — and `phase=error` carries the same text.
   - `phase=verifying`: re-probe with the `verify` argv (20 s timeout). A binary
     outside this worker's frozen PATH is then looked for in the recipe's `dirs`
     (`$HOME/.local/bin`, `$HOME/.opencode/bin`, …); when found there, that
     directory is put in front of `os.environ["PATH"]` (so every process this
     worker starts from now on can run the CLI) and reported as `path_added`.
   - `phase=done`: `name installed (version)` plus, when relevant,
     `— <dir> added to this worker's PATH` or `— the binary is not on this
     worker's PATH; add its directory and restart the worker`.
4. `cancel` support: `turn_id in self.cancelled` before the first engine ⇒
   `status: "cancelled"`; a cancel mid-job kills the current process group ⇒ that
   engine gets `error: "cancelled by the user"`, overall status `cancelled`.
5. Final status: `succeeded` · `partial` · `failed` · `refused` · `cancelled` ·
   `timeout`.
6. **After a `succeeded`/`partial` job the worker sends the connect frame again**
   (`{"type": "hello", …}`): the panel's engines table is built from the
   capabilities announced at connect time, so without this a successful install
   would still read "✗ not installed".

### Progress events (worker → server, via the existing outbox)

```json
{"type": "event", "payload": {"turn_id": "…", "events": [
  {"kind": "engine_install_progress", "engine": "claude",
   "phase": "output", "message": "downloading claude 2.1.0",
   "at": "iso8601"}]}}
```

`phase` ∈ `checking|installing|output|verifying|done|error`. Emitted through
`self.send("event", …)` so the flusher batches them; the server's `on_event`
handler (API_SPEC §2) forwards them.

### Final `result` payload (worker → server)

Same envelope as `run_script_job` (`turn_id`, `kind`, `runner_name`, `status`,
`exit_code`, `error`, `text`, `duration_s`) plus:

| field | type | meaning |
|---|---|---|
| `kind` | `"engine_install"` | |
| `engines_out` | `list` | one entry per requested engine: `{"name", "method", "command", "source", "version_requested", "version_installed", "path", "path_added", "exit_code", "skipped", "output_tail", "error"}` |
| `exit_code` | `int\|null` | 0 when `succeeded`, non-zero when any engine failed |
| `text` | `str` | concatenated per-engine output (capped at 20 000 chars total) |

## 3. CLI gate `--allow-install`

| flag | default | effect |
|---|---|---|
| `--allow-install` | **off** (`store_true`) | without it every `engine_install` job is answered with `status: "refused"` (§2.2) |

The connect frame capabilities carry `"allow_install": bool(args.allow_install)`
and `"version": WORKER_VERSION`. The server uses them for UI hinting and for the
"worker too old to install" refusal; the worker remains the enforcement point.
`hello_payload()` builds that frame and is reused for the post-install refresh
(§2.6). `engine_capabilities()` still only reports name/label/installed/version.
