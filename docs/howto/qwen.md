# Qwen Code — local setup

**Verdict: Local.** Qwen Code supports custom endpoints (OpenAI-,
Anthropic-, and Gemini-compatible) with no Qwen account login. A local
Ollama or vLLM server works directly; the gateway is an optional
variant.

Verified against the official Qwen Code docs on 2026-12-25. The CLI was
**not installed** on the verification machine, so this recipe is
docs-only: `verified_cli_version` is empty in the manifest. Cross-check
`qwen --help` on your install before relying on a step.

## Install

Install script (Linux, macOS):

```bash
curl -fsSL https://qwen-code-assets.oss-cn-hangzhou.aliyuncs.com/installation/install-qwen-standalone.sh | bash
```

Alternatives: npm `npm install -g @qwen-code/qwen-code@latest`
(Node 22+), Homebrew `brew install qwen-code`, or the Windows
PowerShell installer (`irm …/install-qwen-standalone.ps1 | iex`).
Verify with `qwen --version`. Project home:
<https://github.com/QwenLM/qwen-code>.

## Prerequisites

- A local OpenAI-compatible server with a model pulled: Ollama at
  `http://localhost:11434/v1` or vLLM at `http://localhost:8000/v1`.
- No Qwen account needed.

## Config files

- `~/.qwen/settings.json` — user settings, including the `modelProviders`
  catalog. Project override: `.qwen/settings.json`; system-wide:
  `/etc/qwen-code/settings.json`.
- `~/.qwen/.env` — real API keys. Keep keys here or in an EnvSet, never
  in `settings.json` itself: a provider entry names the variable with
  `envKey`, it does not hold the key.

```json
{
  "modelProviders": [
    {
      "id": "ollama-local",
      "type": "openai",
      "baseUrl": "http://localhost:11434/v1",
      "envKey": "OLLAMA_API_KEY"
    }
  ]
}
```

`baseUrl` is the server's `/v1` root — not the full
`/v1/chat/completions` path. Copy the served model id verbatim from the
server's model list; for a server without auth, use a placeholder key
value such as `ollama`. Select the provider with `/model` in a session.

## Environment variables

The env-only path needs no `settings.json`: export the OpenAI-compatible
variables and Qwen Code selects the OpenAI provider from the
environment.

| Variable | Where | Required? | Secret? | Effect |
|---|---|---|---|---|
| `OPENAI_API_KEY` | EnvSet | yes (env-only path) | yes | Provider key; placeholder (`ollama`) for a no-auth local server. |
| `OPENAI_BASE_URL` | EnvSet | yes (env-only path) | no | Server `/v1` root, e.g. `http://localhost:11434/v1`. |
| `OPENAI_MODEL` | EnvSet | recommended | no | Model id from the server's list. |
| `OLLAMA_API_KEY` | EnvSet | if `envKey` names it | yes | Key for the `modelProviders` entry. |
| `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` | EnvSet | for those protocols | yes | Used only when that protocol is selected. |

There is no `QWEN_API_KEY`: account-based sign-in is a separate path
and not needed here.

## Gateway variant

Point `baseUrl` (or `OPENAI_BASE_URL`) at the
[LLM Router gateway](gateway.md) and set the key variable to a gateway
key (`llm-router auth key generate`). The gateway's OpenAI-compatible
route serves the same `/v1` root shape. Use the gateway when the local
server does not speak the OpenAI protocol, or when several engines
should share one backend set.

## Disable cloud extras

- `general.enableAutoUpdate` in `~/.qwen/settings.json` (default
  `true`) — set it to `false` to stop update checks and installations
  on startup.
- **Telemetry: no switch verified.** The settings reference documents
  no telemetry or data-collection opt-out as of 2026-12-25. This recipe
  does not claim telemetry is off; if a switch appears in the docs,
  re-verify before adding it here.
- `general.chatRecording` (default `true`) controls saving chat history
  to disk — local data, not telemetry. Disabling it also blocks resume.

## Verify

1. `qwen --version`.
2. One smoke turn (headless):

   ```bash
   qwen -p "Say hi in one word."
   ```

   Expect a one-word answer with no sign-in prompt.
3. **Prove it:** `~/.qwen/settings.json` (or the EnvSet) points
   `baseUrl` / `OPENAI_BASE_URL` at a localhost/LAN address, and
   `general.enableAutoUpdate` is `false`. The local server's log shows
   the request. No Qwen account login was performed.

## Troubleshooting

- **Qwen Code offers account sign-in instead of using the provider.**
  The provider was not selected — use `/model` to pick the
  `modelProviders` entry, or use the env-only path.
- **`baseUrl` 404s.** The URL must be the `/v1` root, not
  `/v1/chat/completions`.
- **Model not found.** The id must match the server's list exactly
  (e.g. `ollama list`); pull the model first.
- **Docs-only caveat.** This page was verified from the official docs,
  not from an installed CLI. If `qwen --help` or the settings reference
  on your version disagrees, trust the installed version and treat
  this page as stale.
