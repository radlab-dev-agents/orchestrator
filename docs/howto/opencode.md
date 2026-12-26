# OpenCode — local setup

**Verdict: Local.** OpenCode discovers local servers (Ollama, LM Studio,
vLLM) without an account and configures custom providers in
`opencode.json(c)`. No login is needed for local providers.

Verified against the official OpenCode docs on 2026-12-25. The CLI was
**not installed** on the verification machine, so this recipe is
docs-only: `verified_cli_version` is empty in the manifest. Cross-check
`opencode --help` on your install before relying on a step.

## Install

Install script (macOS, Linux):

```bash
curl -fsSL https://opencode.ai/v2/install | bash
```

Alternatives: npm `npm install -g @opencode/cli`, Homebrew
`brew install anomalyco/tap/opencode-v2`. Verify with
`opencode --version`. Docs: <https://opencode.ai/docs/>.

## Prerequisites

- A local server with a model pulled: Ollama (default
  `http://127.0.0.1:11434`), LM Studio (`http://127.0.0.1:1234/v1`), or
  vLLM (`http://127.0.0.1:8000/v1`).
- No account needed for local providers.

## Config files

- `~/.config/opencode/opencode.json(c)` — user-level config, shared by
  all projects. This is where the local setup lives.
- `opencode.json(c)` or `.opencode/opencode.json(c)` in a project —
  project-level overrides; discovery walks upward from the working
  directory.

Ollama is discovered automatically at its default address — completion
models become selectable without any config. To pin a provider and a
default model explicitly:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "model": "ollama-local/local-model",
  "providers": {
    "ollama-local": {
      "name": "Ollama (local)",
      "settings": { "baseURL": "http://127.0.0.1:11434/v1" },
      "env": ["OLLAMA_API_KEY"],
      "models": {
        "local-model": { "modelID": "local-model" }
      }
    }
  },
  "update": "disable"
}
```

The `providers` key is the id used before the slash in `provider/model`
references. Omitting `package` and `canonical` falls back to the
OpenAI-compatible runtime. `modelID` is the upstream id sent to the
provider. Credentials are referenced with `{env:VAR}` interpolation —
never written into the file.

## Environment variables

| Variable | Where | Required? | Secret? | Effect |
|---|---|---|---|---|
| `OLLAMA_API_KEY` (or any name) | EnvSet | if the provider lists it in `env` | yes | Provider key; placeholder (`local`) for a no-auth server. |
| `OPENCODE_MODEL` | EnvSet | no | no | Default model via `"model": "{env:OPENCODE_MODEL}"`. |

There is no global `OPENAI_BASE_URL`-style override: the endpoint goes
in the provider's `settings.baseURL`. Remote servers are configured the
same way with a LAN `baseURL` ending in `/v1`.

## Gateway variant

Add a provider entry pointing at the [LLM Router gateway](gateway.md)
with `settings.baseURL` set to the gateway's `/v1` root and
`env: ["LLM_ROUTER_KEY"]` for the gateway key. Use the gateway when the
local server does not speak the OpenAI-compatible protocol, or when
several engines should share one backend set. The default model then
becomes `llm-router/local-model`.

## Disable cloud extras

- `"update": "disable"` in the **global** config skips update checks
  (default is `"notify"`). Project-level values are ignored — set it in
  `~/.config/opencode/opencode.json(c)`.
- **Telemetry: no switch verified.** The config and providers docs
  document no telemetry or analytics toggle as of 2026-12-25. This
  recipe does not claim telemetry is off; if a switch appears in the
  docs, re-verify before adding it here.

## Verify

1. `opencode --version`.
2. One smoke turn, non-interactive:

   ```bash
   opencode run "Say hi in one word."
   ```

   Expect a one-word answer with no account prompt.
3. **Prove it:** `~/.config/opencode/opencode.json(c)` selects a local
   provider (`baseURL` on localhost/LAN) and `"update": "disable"`. The
   local server's log shows the request. No `/connect` account flow
   was needed.

## Troubleshooting

- **OpenCode wants `/connect`.** That is for catalog providers. Local
  providers (Ollama, LM Studio, vLLM) and custom `providers` entries
  need no account — check that the provider id in the config matches
  the `provider/model` reference.
- **Remote server not discovered.** Discovery covers the default
  addresses; for a remote server set `settings.baseURL` explicitly,
  ending in `/v1`.
- **Model not found.** The `modelID` must match the server's model id
  exactly; pull the model first.
- **Docs-only caveat.** This page was verified from the official docs,
  not from an installed CLI. If `opencode --help` or the config docs on
  your version disagree, trust the installed version and treat this
  page as stale.
