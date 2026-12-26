# Codex — local setup

**Verdict: Local.** Codex reads custom model providers from
`~/.codex/config.toml` and needs no OpenAI login when a custom provider
is selected. A local Ollama, vLLM, or llama.cpp server works directly;
the gateway is an optional variant.

Verified with Codex CLI **0.178.0** on 2026-12-25 (installed `codex
--help`, the official config reference, and a working Ollama provider
config on the verification machine).

## Install

Standalone installer (macOS, Linux):

```bash
curl -fsSL https://chatgpt.com/codex/install.sh | sh
```

Alternatives: npm `npm install -g @openai/codex`, Homebrew
`brew install --cask codex`, or the Windows PowerShell installer
(`irm https://chatgpt.com/codex/install.ps1 | iex`). Verify with
`codex --version`. Full docs: <https://learn.chatgpt.com/docs/codex/cli>.

## Prerequisites

- A local OpenAI-compatible server speaking the **Responses API** — the
  only `wire_api` Codex supports. Ollama serves it at
  `http://127.0.0.1:11434/v1/`; vLLM and llama.cpp serve it at their
  `/v1` root. A server that only speaks `/v1/chat/completions` will not
  work.
- A model pulled on that server (e.g. `ollama pull local-model`).

## Config files

`~/.codex/config.toml` — the provider lives here. `CODEX_HOME` relocates
the whole Codex home (config, `auth.json`, logs). Project-local
`.codex/config.toml` entries for provider selection are ignored, so keep
provider selection at user level.

```toml
model = "local-model"
model_provider = "ollama-local"

[model_providers.ollama-local]
name = "Ollama"
base_url = "http://127.0.0.1:11434/v1/"
wire_api = "responses"
env_key = "OLLAMA_API_KEY"
```

The three built-in provider ids — `openai`, `ollama`, `lmstudio` — are
reserved; use your own id (e.g. `ollama-local`). `env_key` names the
environment variable holding the provider key; for a local server
without auth, point it at a placeholder value in an EnvSet
(`OLLAMA_API_KEY=local`).

## Environment variables

| Variable | Where | Required? | Secret? | Effect |
|---|---|---|---|---|
| `OLLAMA_API_KEY` (or any name) | EnvSet | if `env_key` is set | yes | Provider key read via `env_key`. Placeholder (`local`) when the server has no auth. |
| `CODEX_HOME` | EnvSet | no | no | Relocates the Codex home directory. |

No global base-URL variable exists: providers are config-file entries.
Login is not required for a custom provider (`requires_openai_auth`
defaults to `false`), so do not run `codex login` for this setup.

## Gateway variant

Point the same `[model_providers.*]` entry at the
[LLM Router gateway](gateway.md) instead of the local server:

```toml
[model_providers.llm-router]
name = "LLM Router"
base_url = "http://127.0.0.1:5555/v1"
wire_api = "responses"
env_key = "LLM_ROUTER_KEY"
```

Use the gateway when several engines share one backend set, or when the
local server does not speak the Responses API but the gateway does.
`LLM_ROUTER_KEY` is a key issued by `llm-router auth key generate` — put
it in an EnvSet, marked secret.

## Disable cloud extras

In `~/.codex/config.toml`:

```toml
[analytics]
enabled = false

[otel]
metrics_exporter = "none"
exporter = "none"
trace_exporter = "none"
```

`analytics.enabled = false` disables the built-in Statsig metrics
exporter; the `otel.* = "none"` values disable OpenTelemetry export.
Explicit OTLP exporters you configure yourself remain active — remove
them if you want a fully silent Codex.

## Verify

1. `codex --version` and `codex doctor` — the doctor reports config,
   auth, and runtime health locally.
2. One smoke turn:

   ```bash
   codex exec "Say hi in one word."
   ```

   Expect a one-word answer, with no login prompt.
3. **Prove it:** `~/.codex/config.toml` selects `model_provider` to your
   local entry and `codex login status` shows no OpenAI login (or, if
   you have one, that it is not the active provider). The local server's
   log shows the request. With the analytics/OTel switches above, no
   telemetry exporter is configured.

## Troubleshooting

- **Codex still asks to log in.** `model_provider` is not set, or the
  project-local `.codex/config.toml` shadowed it (project-local provider
  entries are ignored). Set the provider in `~/.codex/config.toml`.
- **Connection error to a server that answers in a browser.** The
  trailing slash and the `/v1` root matter: use the server's `/v1` root
  (`http://127.0.0.1:11434/v1/`), not the full `/v1/responses` path.
- **Model not found.** The name must match the server's model list
  exactly (e.g. `ollama list`). Pull the model first.
- **`wire_api` errors.** Only `"responses"` is supported; there is no
  `chat` value. If your server only speaks chat completions, use the
  gateway variant.
