# Phase 0 verification matrix (working appendix)

> This note records what was checked before any recipe was written, and where.
> Sources: vendor official docs first, the installed CLI's `--help` second.
> A recipe may only name a config file, env var, or switch that appears here.
> Re-verify whenever an engine's launch flags change in `backend/app/engines/`.

Verified on **2026-12-25** on the maintainer's machine. CLIs installed at
verification time: `claude` 2.1.353, `codex` 0.178.0, `copilot` 1.0.129,
`ollama` 0.33.3, `llm-router` 1.1.12. Not installed: `qwen`, `opencode`,
`gemini` — those three are docs-only verification; their manifest entries
carry `verified_cli_version: null`.

## Verdicts

| Engine | Verdict | Why |
|---|---|---|
| Claude Code | **Local via gateway** | Speaks the Anthropic Messages API only; no local-model mode. `ANTHROPIC_BASE_URL` + a gateway credential replaces the claude.ai login, but the gateway must translate to a local model. |
| Codex | **Local** | `config.toml` `[model_providers.*]` with `base_url` + `wire_api = "responses"`; `requires_openai_auth` defaults to `false`, so no login is needed for a custom provider. |
| Copilot CLI | **Local** | BYOK via `COPILOT_PROVIDER_*`; GitHub auth not required, and `COPILOT_OFFLINE=true` disables auth, telemetry, web tools, GitHub MCP, and auto-update. |
| Qwen Code | **Local** | `modelProviders` in `~/.qwen/settings.json` (or env-only `OPENAI_*`); custom endpoints need no Qwen account login. |
| OpenCode | **Local** | `providers` in `~/.config/opencode/opencode.json(c)`; Ollama/LM Studio/vLLM need no account. |
| Gemini CLI | **Hybrid only / not local** | Auth is Google OAuth, `GEMINI_API_KEY`, or Vertex AI. No custom base URL or local-model support in the official docs. |

## Matrix

### Claude Code — 2.1.353 (installed)

Sources: <https://code.claude.com/docs/en/env-vars>, <https://code.claude.com/docs/en/llm-gateway-connect>, installed `claude --help`.

| Check | Finding |
|---|---|
| Config file | `~/.claude/settings.json` (user), `.claude/settings.json` / `.claude/settings.local.json` (project). `CLAUDE_CONFIG_DIR` relocates the home. |
| Local-model config | None — no local-model mode. Gateway only. |
| Base-URL / provider vars | `ANTHROPIC_BASE_URL` (gateway), credential in `ANTHROPIC_AUTH_TOKEN` (Bearer) or `ANTHROPIC_API_KEY` (`x-api-key`); `ANTHROPIC_MODEL`. |
| Gateway protocol | Anthropic Messages API (`POST /v1/messages`). |
| Telemetry kill switch | `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` (presence-only; also kills auto-updates, error reporting, feature-flag fetching). Finer: `DISABLE_TELEMETRY`, `DISABLE_ERROR_REPORTING`. |
| Login requirement | None with a gateway credential — `ANTHROPIC_AUTH_TOKEN` replaces the claude.ai login immediately. |
| Version tested | `claude --version` → `2.1.353`. |

### Codex — 0.178.0 (installed)

Sources: <https://learn.chatgpt.com/docs/config-file/config-reference>, installed `codex --help`, the machine's own `~/.codex/ollama-launch.config.toml` (a working Ollama provider).

| Check | Finding |
|---|---|
| Config file | `~/.codex/config.toml`; `CODEX_HOME` relocates it. Auth state in `~/.codex/auth.json`. |
| Local-model config | `[model_providers.<id>]` with `base_url`, `wire_api = "responses"` (only supported value), `env_key`; select with `model_provider`. Built-in ids `openai`, `ollama`, `lmstudio` are reserved. |
| Base-URL / provider vars | None global — providers are config-file entries; `env_key` names the variable holding the provider key. |
| Gateway protocol | OpenAI Responses API (`wire_api = "responses"`). |
| Telemetry kill switch | `analytics.enabled = false` (Statsig metrics), `otel.metrics_exporter = none`, `otel.exporter` / `otel.trace_exporter = none`. |
| Login requirement | None for custom providers (`requires_openai_auth` defaults to `false`). |
| Version tested | `codex --version` → `codex-cli 0.178.0`. |

### Copilot CLI — 1.0.129 (installed)

Sources: installed `copilot help environment` (the authoritative env-var list), `copilot --help`.

| Check | Finding |
|---|---|
| Config file | `~/.copilot` (`COPILOT_HOME`); user settings in `~/.copilot/settings.json`; provider catalog in `~/.copilot/providers.json` (`COPILOT_PROVIDERS_CONFIG`). |
| Local-model config | BYOK via `COPILOT_PROVIDER_*` env vars or the providers file. |
| Base-URL / provider vars | `COPILOT_PROVIDER_BASE_URL`, `COPILOT_PROVIDER_TYPE` (`openai` default — Ollama, vLLM, Foundry Local; also `azure`, `anthropic`, `google`), `COPILOT_PROVIDER_API_KEY` (optional for local providers), `COPILOT_MODEL`, `COPILOT_PROVIDER_WIRE_API` (`completions` default / `responses`), `COPILOT_PROVIDER_WIRE_MODEL`. |
| Gateway protocol | OpenAI-compatible (`completions` or `responses`); `anthropic` type for Anthropic-format gateways. |
| Telemetry kill switch | `COPILOT_TELEMETRY_DISABLED=true` (or `--disable-client-telemetry`); `COPILOT_OFFLINE=true` disables auth, telemetry, web tools, GitHub MCP, and auto-update. Updates: `COPILOT_AUTO_UPDATE=false`. |
| Login requirement | None with `COPILOT_PROVIDER_BASE_URL` set ("GitHub authentication is not required"). |
| Version tested | `copilot --version` → `GitHub Copilot CLI 1.0.129`. |

### Qwen Code — docs only

Sources: <https://github.com/QwenLM/qwen-code> (`docs/users/configuration/model-providers.md`, `auth.md`, `settings.md`).

| Check | Finding |
|---|---|
| Config file | `~/.qwen/settings.json` (user), `.qwen/settings.json` (project), `/etc/qwen-code/settings.json` (system). Keys in `~/.qwen/.env` or the process environment. |
| Local-model config | `modelProviders` entries: `id`, `type: "openai"`, `baseUrl` (the `/v1` root), `envKey` (variable name, not the key). Ollama `http://localhost:11434/v1`, vLLM `http://localhost:8000/v1`. |
| Base-URL / provider vars | Env-only OpenAI-compatible: `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL`. Also `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` for those protocols. No `QWEN_API_KEY`. |
| Gateway protocol | OpenAI-compatible, Anthropic, or Gemini — via `modelProviders` or env. |
| Telemetry kill switch | **None verified.** `general.enableAutoUpdate` (default `true`) disables update checks. Telemetry is stated as unverified in the recipe. |
| Login requirement | None for API-key / custom-endpoint setups; Qwen Account sign-in is one alternative, not a prerequisite. |
| Version tested | Docs only — CLI not installed on the verification machine. |

### OpenCode — docs only

Sources: <https://opencode.ai/docs/providers/>, <https://opencode.ai/docs/config/>.

| Check | Finding |
|---|---|
| Config file | `~/.config/opencode/opencode.json(c)` (user), `opencode.json(c)` / `.opencode/opencode.json(c)` (project). |
| Local-model config | Top-level `providers` map (key = id before the slash in `provider/model`); `settings.baseURL`, `models`. Ollama default `http://127.0.0.1:11434`, LM Studio `http://127.0.0.1:1234/v1`, vLLM `http://127.0.0.1:8000/v1`. Credentials by `{env:VAR}` interpolation. |
| Base-URL / provider vars | No global `OPENAI_BASE_URL`-style override; endpoint goes in `settings.baseURL`. `"model": "{env:OPENCODE_MODEL}"` for the default model. |
| Gateway protocol | OpenAI-compatible runtime by default; `canonical` inherits a built-in provider's defaults. |
| Telemetry kill switch | **None verified.** `"update": "disable"` (global config only) skips update checks. |
| Login requirement | None for local providers ("without an account connection" for Ollama). |
| Version tested | Docs only — CLI not installed on the verification machine. |

### Gemini CLI — docs only

Sources: <https://github.com/google-gemini/gemini-cli> (`README.md`, `docs/cli/telemetry.md`, `docs/cli/settings.md`, `docs/cli/cli-reference.md`).

| Check | Finding |
|---|---|
| Config file | `~/.gemini/settings.json` (personal), `.gemini/settings.json` (project). |
| Local-model config | **None.** No custom base URL or local-model support in the official docs. |
| Base-URL / provider vars | None. Auth: `GEMINI_API_KEY`, or Vertex AI via `GOOGLE_API_KEY` + `GOOGLE_GENAI_USE_VERTEXAI=true`, or Google OAuth (`GOOGLE_CLOUD_PROJECT` for org-paid Code Assist). |
| Gateway protocol | None verified. |
| Telemetry kill switch | `GEMINI_TELEMETRY_ENABLED=false` — and that is the default. `general.enableAutoUpdate` (default `true`) disables update checks. |
| Login requirement | Yes — a Google account, an API key, or Vertex AI credentials. All cloud. |
| Version tested | Docs only — CLI not installed on the verification machine. |

### LLM Router (gateway) — 1.1.12 (installed)

Sources: <https://llm-router.cloud/>, installed `llm-router --help` / `server start --help` / `config discover --help` / `auth key --help`.

| Check | Finding |
|---|---|
| Install | `pip install "radlab-llm-router[api]"`, Docker image `quay.io/radlab/llm-router`, Helm chart `helm_charts/llm-router`. |
| Run | `llm-router server start --host … --port … --auth 1 --models-config …`; state under `~/.llm-router/`. |
| Config | `llm-router config discover localhost` scans local servers and writes `models-config.json`. |
| Endpoints | `/v1/chat/completions`, `/v1/responses`, `/v1/embeddings`, `/v1/messages` (Anthropic-style). |
| Auth | Bearer keys `sk-llmr-live-…` via `llm-router auth key generate`. Auth is off by default (`LLM_ROUTER_AUTH_ENABLED`). |
| Local backends | Ollama, vLLM, llama.cpp, LM Studio (discovery also covers KoboldCpp, TabbyAPI). Cloud providers are supported too — the recipe restricts backends to local ones. |

## Install commands (verified 2026-12-25)

Each recipe's **Install** section names one primary method plus
alternatives, all quoted from the vendor's own install docs:

| Engine | Primary | Alternatives | Source |
|---|---|---|---|
| Claude Code | `curl -fsSL https://claude.ai/install.sh \| bash` | Homebrew cask, WinGet, npm `@anthropic-ai/claude-code@latest` (Node 18+) | <https://code.claude.com/docs/en/setup> |
| Codex | `curl -fsSL https://chatgpt.com/codex/install.sh \| sh` | npm `@openai/codex`, Homebrew cask, Windows PowerShell installer | <https://learn.chatgpt.com/docs/codex/cli> |
| Copilot CLI | `curl -fsSL https://gh.io/copilot-install \| bash` | npm `@github/copilot` (Node 22+), Homebrew cask, WinGet | <https://docs.github.com/en/copilot/how-tos/copilot-cli/install-copilot-cli> |
| Qwen Code | standalone install script (Aliyun OSS) | npm `@qwen-code/qwen-code@latest` (Node 22+), Homebrew | <https://github.com/QwenLM/qwen-code> |
| OpenCode | `curl -fsSL https://opencode.ai/v2/install \| bash` | npm `@opencode/cli`, Homebrew `anomalyco/tap/opencode-v2` | <https://opencode.ai/docs/> |
| Gemini CLI | npm `@google/gemini-cli` | Homebrew, `npx` one-off | <https://geminicli.com/docs/> |

## Machine setup guides (2026-12-28)

The OS guides (`install-ubuntu.md`, `install-windows.md`,
`install-macos.md`) reuse the verified CLI install commands above plus
standard OS package managers for the worker prerequisites
(`worker/requirements.txt`, Python 3.11+, Git, Node.js 22+ LTS):

| OS | Packages / tools | Notes |
|---|---|---|
| Ubuntu | `apt-get` (`python3`, `python3-venv`, `python3-pip`, `git`, `curl`, `ca-certificates`, `jq`), `nvm` (Node 22) | `build-essential libffi-dev libssl-dev python3-dev` only if `cryptography` fails to build from wheel. |
| Windows | WSL2 (`wsl --install -d Ubuntu`) or WinGet (`Python.Python.3.12`, `Git.Git`, `OpenJS.NodeJS.LTS`) | `run-worker.sh` is Bash; native PowerShell invokes `.worker-venv\Scripts\python.exe worker\worker.py`. |
| macOS | Xcode Command Line Tools, Homebrew (`python@3.12`, `git`, `jq`, `node@22`) | Apple Silicon prefix is `/opt/homebrew`; set `PATH` explicitly in `launchd` plists. |

## Not verified (deliberately not claimed in the recipes)

- Live runs of the Windows and macOS setup commands (written from
  official package IDs and the existing `run-worker.sh` /
  `worker/requirements.txt` requirements).

- Live smoke turns against a local model: `ollama list` was empty on the
  verification machine, so no model was pulled and no turn was run. Recipes
  give the exact smoke commands and expected output instead.
- Qwen Code / OpenCode / Gemini CLI `--help` output (CLIs not installed).
- Qwen Code and OpenCode telemetry switches (no verified switch found).
- `DISABLE_AUTOUPDATER` for Claude Code (not present in the current
  env-vars reference; `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` covers it).
