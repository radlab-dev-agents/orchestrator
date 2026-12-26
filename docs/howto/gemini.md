# Gemini CLI — local setup

**Verdict: Hybrid only / not local.** The Gemini CLI has no local-model
mode: authentication is a Google account (OAuth), a `GEMINI_API_KEY`,
or Vertex AI, and the official docs document no custom base URL or
local-model support. Every turn goes to Google. This page is the honest
version of the recipe: what is local (config, history, telemetry off by
default) and what is not.

Verified against the official Gemini CLI docs on 2026-12-25. The CLI
was **not installed** on the verification machine, so this recipe is
docs-only: `verified_cli_version` is empty in the manifest. If a future
release adds a custom-endpoint option, re-verify before changing this
verdict.

## Install

npm (all platforms):

```bash
npm install -g @google/gemini-cli
```

Alternatives: Homebrew `brew install gemini-cli`, or a one-off run
without installing: `npx @google/gemini-cli`. Verify with
`gemini --version`. Docs: <https://geminicli.com/docs/>.

## Prerequisites

- One of: a Google account, a `GEMINI_API_KEY`, or Vertex AI
  credentials. All three are cloud.

## Config files

- `~/.gemini/settings.json` — personal settings.
- `.gemini/settings.json` in a project — project settings.

There is no local-model config file and no gateway variant: the CLI
does not read a custom endpoint.

## Environment variables

| Variable | Where | Required? | Secret? | Effect |
|---|---|---|---|---|
| `GEMINI_API_KEY` | EnvSet | one auth method | yes | Gemini API key auth. |
| `GOOGLE_API_KEY` | EnvSet | Vertex AI | yes | API key for Vertex AI. |
| `GOOGLE_GENAI_USE_VERTEXAI` | EnvSet | Vertex AI | no | Set to `true` to use Vertex AI. |
| `GOOGLE_CLOUD_PROJECT` | EnvSet | org-paid Code Assist | no | Project id for organisation-paid Code Assist login. |
| `GEMINI_TELEMETRY_ENABLED` | EnvSet | no | no | `false` (the default) — telemetry stays off. |

No base-URL variable exists. Setting `OPENAI_BASE_URL` or similar has no
effect on this CLI.

## Gateway variant

**Not supported.** No custom endpoint or gateway protocol is documented
for the Gemini CLI. Do not point it at LLM Router or any local server:
it will not use it. The only way to keep Gemini CLI traffic off Google
is not to use the CLI for local work — use one of the other engines in
this section instead.

## Disable cloud extras

- Telemetry is **off by default** (`GEMINI_TELEMETRY_ENABLED=false`).
  Leave it unset or set it explicitly to `false`; do not enable it for
  a local setup.
- `general.enableAutoUpdate` in `~/.gemini/settings.json` (default
  `true`) — set it to `false` to stop update checks.

That is all that can be disabled. Model inference itself is cloud-only,
so the "local" verdict cannot hold.

## Verify

1. `gemini --version`.
2. Confirm the auth method in the EnvSet (`GEMINI_API_KEY`, or the
   Vertex AI pair) and that `GEMINI_TELEMETRY_ENABLED` is not `true`.
3. **Prove it (the negative version):** there is no local configuration
   to inspect — the honest check is that the recipe says so. If you
   need a fully local engine, pick Codex, Copilot CLI, Qwen Code, or
   OpenCode from this section.

## Troubleshooting

- **"No local mode" feels like a bug.** It is not: as of 2026-12-25 the
  official docs list only Google OAuth, API key, and Vertex AI. If a
  custom-endpoint option appears in a newer release, re-verify this
  page against the docs and the installed CLI.
- **Telemetry unexpectedly on.** `GEMINI_TELEMETRY_ENABLED` was set to
  `true` somewhere (shell or settings). Unset it — the default is off.
