# Worker info + remote engine installation — final report (flow fae00902)

> **Partly superseded.** This report describes the delivery as it was at the
> time: `nash` as the only install manager. The install mechanism was replaced
> afterwards — engines now install with the vendor's own installer script
> (`curl -fsSL https://chatgpt.com/codex/install.sh | sh`), the installer's
> output is streamed live, and failures keep their reason. See the three
> contract documents (updated) and the `Unreleased` section of `CHANGELOG.md`;
> `WORKER_VERSION` is 1.8.

Built only from previous phases' artifacts: the three contract documents
(`docs/worker-engines-api.md` = API_SPEC, `docs/worker-engines-worker.md` =
WORKER_SPEC, `docs/worker-engines-ui.md` = UI_SPEC, added in commits
`54222e7` / `759f5c9`), the flow's commits, and the test inputs. The only
code run while writing this report was the test suites listed below. No
application code was changed.

## 1. Summary

The orchestrator can now show detailed information about a worker machine and
remotely install AI CLI engines on it, with `nash` as the only install manager
(never npm) and only for engines on a server-side allowlist.

- **Server**: `GET /api/runners/{runner_id}` returns machine details — live
  (or cached, with an `engines_live` marker) engine capabilities, agent and
  command counts, tags, `worker.allow_install`, and `install_in_progress`.
  `POST …/engines/install` validates the request (404 → 400 unknown → 409
  offline → 409 already running), dispatches an `engine_install` job to the
  online worker, and returns `202 {job_id, …}`. `GET …/engines/install/{job_id}`
  polls the in-memory job (ring of 50, not persisted; 404 once forgotten).
  Progress events from the worker are forwarded to the job record and
  broadcast on `/ws/global` as `runner.engine_install`.
- **Worker** (version bumped to 1.7): `run_job()` gained an `engine_install`
  branch (`run_install_job`). Engines are installed sequentially with
  `nash install <package>[@<version>]`, with phases checking → installing →
  verifying → done/error, progress events, a final `result` with
  `engines_out`, and `cancelled`/`timeout`/`refused` handling. Everything is
  gated by a new `--allow-install` CLI flag that is **off by default**;
  without it a job is answered with `status: "refused"` and a clear error.
  Old workers that don't send `allow_install` are treated as `false`.
- **UI** (`machines.js`): an `Info` button on cards and list rows opens a new
  read-oriented `openMachineInfo` modal (identity, tags, scope, install
  capability badge, engines table). Per-engine Install buttons (disabled
  unless online, allowed, not installed, and installable) run the install via
  a confirm dialog, poll every 2 s with a live progress log, listen for
  `runner.engine_install` on the global WS, and refresh the detail and list
  when the job finishes. The existing Edit/New machine modals are untouched.

## 2. Changes (commits → files)

Flow commits, oldest first:

| commit | phase |
|---|---|
| `54222e7`, `759f5c9` | define_contract — the three spec docs |
| `63129b5`, `a6c5f4c` | implement_worker |
| `00b3727`, `292dfe9` | implement_frontend |
| `646b5f9`, `82a95e8` | implement_backend |
| `791b9e6`, `bc37193`, `e9f0ad4` | run_tests |
| `173ee4e` | fix_verify_issues |
| `579fb62`, `170aa06` | fix_failures |

Cumulative diff `54222e7^..HEAD`: **13 files, +1537 / −9**.

| file | ± | role |
|---|---|---|
| `docs/worker-engines-api.md` | +109 | API_SPEC |
| `docs/worker-engines-ui.md` | +78 | UI_SPEC |
| `docs/worker-engines-worker.md` | +88 | WORKER_SPEC |
| `backend/app/engines/registry.py` | +37 | `INSTALL_RECIPES` allowlist (claude, codex, copilot, qwen, opencode, gemini; nash manager), timeout bounds, `install_recipe()`, `installable_names()` |
| `backend/app/runners/installs.py` | +102 (new) | in-memory `InstallJob` / `InstallJobs` store (ring 50) |
| `backend/app/api/routes/runners.py` | +148 | `GET /runners/{id}`, `POST …/engines/install`, `GET …/engines/install/{job_id}`, WS broadcast |
| `backend/app/api/routes/schemas.py` | +14 | `EngineInstallIn` request model |
| `backend/app/runner.py` | +11/−? | runner-side plumbing for install dispatch |
| `backend/app/static/js/views/machines.js` | +242 | `Info` buttons, `openMachineInfo` modal, engines table, install flow, WS updates |
| `worker/worker.py` | +219 | `run_install_job`, `--allow-install` flag, `allow_install` capability, version 1.7 |
| `backend/tests/test_runner_engines.py` | +334 (new) | 8 server-side tests |
| `backend/tests/test_worker_engine_install.py` | +158 (new) | 8 worker-side tests |
| `backend/tests/test_bulk_and_misc.py` | 6 ± | existing tests adjusted |

Deviations from spec worth noting (found during implementation/fix phases):
the spec lists `unknown_job` as a status but the store never returns it — a
forgotten job is a `404` instead (documented in `installs.py`). The detail
endpoint also accepts a missing `allow_install` from old workers as `false`.

## 3. Test results

- Input from the `run_tests` phase: **passed = true**, **failures = []**,
  tests added including
  `backend/tests/test_worker_engine_install.py::test_cli_exposes_allow_install_off_by_default`.
- Re-run while preparing this report
  (`backend/tests/test_worker_engine_install.py` + `backend/tests/test_runner_engines.py`):
  **16 passed in 3.88 s** (8 worker-side + 8 server-side).

Worker-side coverage: refusal without the flag; old `args` without the key
default to off; already-installed engines skipped without calling `nash`;
non-`nash` manager → per-engine error; `nash install <pkg>[@version]` run per
engine; cancel before start → `cancelled`; `run_job` dispatches the kind;
`cwd` accepted and ignored; CLI exposes `--allow-install` off by default.

Server-side coverage: recipe allowlist is exactly the six engines; machine
details live vs cached (`engines_live`, `worker.allow_install`,
`install_in_progress`); dispatch + poll lifecycle; install-job store rules;
validation and conflicts (404/400/409); routes registered; details report a
running install and the allowlist.

## 4. Evidence index

| evidence | location |
|---|---|
| API_SPEC | `docs/worker-engines-api.md` |
| WORKER_SPEC | `docs/worker-engines-worker.md` |
| UI_SPEC | `docs/worker-engines-ui.md` |
| Install allowlist | `backend/app/engines/registry.py` (`INSTALL_RECIPES`) |
| Install job store | `backend/app/runners/installs.py` |
| Server endpoints | `backend/app/api/routes/runners.py` (lines 111, 232, 265) |
| Request schema | `backend/app/api/routes/schemas.py` (`EngineInstallIn`, line 208) |
| Worker install job / gate | `worker/worker.py` (`run_install_job` ~line 453, flag line 830, capability line 751) |
| UI info modal | `backend/app/static/js/views/machines.js` (`openMachineInfo`, line 244) |
| Worker tests | `backend/tests/test_worker_engine_install.py` |
| Server tests | `backend/tests/test_runner_engines.py` |
| Commits | `54222e7` … `e9f0ad4` on `flow/fae00902-62e0-4518-ab85-4683f45026e6` |

## 5. Manifest notes

- This is a Markdown report only. **No DOCX conversion was performed** — the
  phase provided no DOCX source or converter, so none is claimed or produced.
- No pentest artefact directories (`00-plan` … `09-lessons-learned`) or shared
  maps were attached to this task (the stored map files are gone), so the
  report was written next to the feature's other docs in `docs/` instead of a
  `raporty_dir` path.