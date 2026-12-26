# Copilot CLI — local setup

**Verdict: Local.** The Copilot CLI supports bring-your-own-key (BYOK)
providers, including local ones, without GitHub authentication. With a
local provider and offline mode on, the CLI skips GitHub auth, telemetry,
web tools, the GitHub MCP server, and auto-update entirely.

Verified with Copilot CLI **1.0.129** on 2026-12-25 (the installed
CLI's `help environment`, the authoritative env-var list).

## Install

Install script (macOS, Linux):

```bash
curl -fsSL https://gh.io/copilot-install | bash
```

Alternatives: npm `npm install -g @github/copilot` (Node 22+),
Homebrew `brew install --cask copilot-cli`, WinGet
`winget install GitHub.Copilot`. Verify with `copilot --version`.
Full docs: <https://docs.github.com/en/copilot/how-tos/copilot-cli/install-copilot-cli>.

## Prerequisites

- A local OpenAI-compatible server (Ollama, vLLM, Foundry Local) with a
  model pulled, or the [LLM Router gateway](gateway.md).
- No GitHub account or subscription needed for this setup.

## Config files

- `~/.copilot` — home for settings and state (`COPILOT_HOME` relocates
  it). User settings live in `~/.copilot/settings.json`.
- `~/.copilot/providers.json` — the provider catalog
  (`COPILOT_PROVIDERS_CONFIG` points elsewhere). The env-var setup below
  ignores a saved `providers.json` unless `COPILOT_PROVIDERS_CONFIG`
  names a file, which then wins.

The env-var setup below needs no config file at all — prefer it, since
it keeps everything in one EnvSet.

## Environment variables

Set these in an EnvSet attached to the agent. `COPILOT_PROVIDER_*`
switches the CLI to your provider instead of GitHub Copilot's model
routing; GitHub authentication is not required.

| Variable | Where | Required? | Secret? | Effect |
|---|---|---|---|---|
| `COPILOT_PROVIDER_BASE_URL` | EnvSet | yes | no | Custom provider endpoint, e.g. `http://127.0.0.1:11434/v1`. |
| `COPILOT_PROVIDER_TYPE` | EnvSet | no | no | `openai` (default) for OpenAI-compatible endpoints including Ollama and vLLM; also `azure`, `anthropic`, `google`. |
| `COPILOT_PROVIDER_API_KEY` | EnvSet | no | yes | Provider key. Optional for local providers like Ollama. |
| `COPILOT_MODEL` | EnvSet | yes | no | Model to use, e.g. `local-model`. Overridden by `--model`. |
| `COPILOT_PROVIDER_WIRE_API` | EnvSet | no | no | `completions` (default) or `responses` for GPT-5-style models. |
| `COPILOT_OFFLINE` | EnvSet | recommended | no | `true`: skip all network access — GitHub auth, telemetry, web tools, GitHub MCP, auto-update. Requires a local provider. |
| `COPILOT_TELEMETRY_DISABLED` | EnvSet | recommended | no | `true`: disable Copilot-owned GitHub/Entra auth telemetry. |
| `COPILOT_AUTO_UPDATE` | EnvSet | recommended | no | `false`: disable CLI and plugin auto-updates. |

Do **not** set `COPILOT_GITHUB_TOKEN` (or `GH_TOKEN` / `GITHUB_TOKEN`)
for this setup — a token takes precedence over stored credentials and
pulls GitHub auth back in.

## Gateway variant

Point `COPILOT_PROVIDER_BASE_URL` at the [LLM Router gateway](gateway.md)
and set `COPILOT_PROVIDER_API_KEY` to a gateway key
(`llm-router auth key generate`). Type `openai` with wire API
`completions` or `responses` as the gateway serves it; type `anthropic`
for the gateway's `/v1/messages` route. Keep `COPILOT_OFFLINE=true`:
with a local gateway, offline mode still applies — it only blocks
GitHub-side traffic, and the BYOK provider is exempt.

## Disable cloud extras

- `COPILOT_OFFLINE=true` — the broadest switch: no GitHub auth,
  telemetry, web tools, GitHub MCP, or auto-update.
- `COPILOT_TELEMETRY_DISABLED=true` — telemetry only, if you want the
  web tools back.
- `COPILOT_AUTO_UPDATE=false` — updates only; plan a manual update path.
- BYOK models are text-only unless `COPILOT_PROVIDER_VISION=true` is
  set, so screenshots and viewed images are not sent to the model by
  default — that is a privacy feature here, not a bug.

## Verify

1. `copilot --version`.
2. One smoke turn, non-interactive:

   ```bash
   copilot -p "Say hi in one word."
   ```

   Expect a one-word answer with no sign-in prompt.
3. **Prove it:** the EnvSet carries `COPILOT_PROVIDER_BASE_URL` (a
   localhost/LAN URL) and `COPILOT_OFFLINE=true`, and no
   `COPILOT_GITHUB_TOKEN` is set anywhere. The local server's log shows
   the request; the CLI makes no GitHub calls in offline mode.

## Troubleshooting

- **Copilot asks to sign in.** `COPILOT_PROVIDER_BASE_URL` did not
  reach the process, or a GitHub token variable is set. Check the
  EnvSet attachment order and unset the token variables.
- **"requires a local model provider" with `COPILOT_OFFLINE=true`.**
  Offline mode needs `COPILOT_PROVIDER_BASE_URL` (or a provider added
  in `/model`) — set the base URL first.
- **Model errors from a server that works in curl.** The model name in
  `COPILOT_MODEL` must match the server's list exactly; for a gateway,
  use the id from `models-config.json`.
- **Tools silently denied in `-p` mode.** Headless Copilot denies tool
  calls without allow flags — use the permission preset (the
  orchestrator bakes `--allow-all-tools` into its launches); offline
  mode does not change that.
