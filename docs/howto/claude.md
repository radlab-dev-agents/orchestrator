# Claude Code — local setup

**Verdict: Local via gateway.** Claude Code has no local-model mode: it
speaks only the Anthropic Messages API. Pointed at a local gateway that
translates to a local model, it needs no claude.ai login and no Anthropic
account. The verdict holds only while the gateway's backends are local.

Verified with Claude Code **2.1.353** on 2026-12-25 (installed CLI
`--help` and the official docs).

## Install

Native installer (macOS, Linux, WSL):

```bash
curl -fsSL https://claude.ai/install.sh | bash
```

Alternatives: Homebrew `brew install --cask claude-code`, WinGet
`winget install Anthropic.ClaudeCode`, or npm
`npm install -g @anthropic-ai/claude-code@latest` (Node 18+). Verify
with `claude --version`. Full setup docs:
<https://code.claude.com/docs/en/setup>.

## Prerequisites

- A gateway that serves the Anthropic Messages API (`POST /v1/messages`).
  The [LLM Router gateway](gateway.md) does; a direct Ollama/vLLM server
  does not, so there is no direct local-server variant for this engine.
- A gateway credential (key or bearer token) from the gateway operator.

## Config files

- `~/.claude/settings.json` — user settings for every project. The `env`
  block is where gateway variables can live persistently.
- `.claude/settings.json` / `.claude/settings.local.json` — project
  settings. Never put a credential in the shared `.claude/settings.json`:
  it is committed.
- `CLAUDE_CONFIG_DIR` relocates the whole `~/.claude` home if you want a
  separate local-only profile.

There is no local-model config file: the gateway is the config.

## Environment variables

Set these in an EnvSet attached to the agent (not in your shell profile —
see [Principles](principles.md)). The `env` block of
`~/.claude/settings.json` is an alternative that applies to every Claude
Code session on the machine.

| Variable | Where | Required? | Secret? | Effect |
|---|---|---|---|---|
| `ANTHROPIC_BASE_URL` | EnvSet or settings `env` | yes | no | Gateway base URL, e.g. `http://127.0.0.1:5555`. |
| `ANTHROPIC_AUTH_TOKEN` | EnvSet or settings `env` | one of the two credential vars | yes | Bearer token; sent as `Authorization: Bearer`. Replaces the claude.ai login immediately. |
| `ANTHROPIC_API_KEY` | EnvSet or settings `env` | one of the two credential vars | yes | API key; sent as `x-api-key`. In interactive mode it needs a one-time approval before it overrides a subscription. |
| `ANTHROPIC_MODEL` | EnvSet | no | no | Model name the gateway serves, e.g. `local-model`. |
| `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` | EnvSet | recommended | no | Presence-only: any non-empty value disables auto-updates, telemetry, error reporting, and feature-flag fetching. |

Use `ANTHROPIC_AUTH_TOKEN` when the gateway expects a bearer token and
`ANTHROPIC_API_KEY` when it expects `x-api-key`. Setting both, or keeping
a claude.ai login, produces an auth-conflict warning — pick one
credential source.

## Gateway variant

This engine is gateway-only; the section above *is* the gateway setup.
With the [LLM Router gateway](gateway.md), set:

- `ANTHROPIC_BASE_URL` = the gateway URL (e.g. `http://127.0.0.1:5555`)
- `ANTHROPIC_AUTH_TOKEN` = a key issued by `llm-router auth key generate`
- `ANTHROPIC_MODEL` = the exact model id from the gateway's
  `models-config.json`

No local-server variant exists: Ollama and vLLM do not serve
`/v1/messages`, so `ANTHROPIC_BASE_URL` pointing at them fails.

## Disable cloud extras

- `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` — the one switch that
  covers auto-updates, telemetry, error reporting, release notes, and
  feature-flag fetching. Presence-only: even `0` disables; unset it to
  allow the traffic again.
- Finer control, if you need it: `DISABLE_TELEMETRY` and
  `DISABLE_ERROR_REPORTING` (both presence-only).
- Cloud-only features (Remote Control, voice dictation, `/feedback`
  upload) need a claude.ai identity and are unavailable with a gateway
  credential — that is expected, not a misconfiguration.
- With the traffic switch on, plan a manual update path (package
  manager), since auto-updates are off.

## Verify

1. `claude --version` — matches the verified version (or newer; re-check
   `claude --help` if a recipe step does not apply).
2. Direct check against the gateway (one token):

   ```bash
   curl -sS -X POST "$ANTHROPIC_BASE_URL/v1/messages" \
     -H "Authorization: Bearer $ANTHROPIC_AUTH_TOKEN" \
     -H "anthropic-version: 2023-06-01" \
     -H "content-type: application/json" \
     -d '{"model": "local-model", "max_tokens": 1, "messages": [{"role": "user", "content": "."}]}'
   ```

   A JSON response starting with `{"id":"msg_` proves the URL and
   credential. An unknown-model error still proves both — the gateway
   authenticated the request before rejecting the model.
3. One smoke turn: `claude -p "Say hi in one word."` from a shell with
   the EnvSet's variables exported. Expect a one-word answer.
4. **Prove it:** run `/status` inside Claude Code — the `Anthropic base
   URL` line shows the gateway address and the `Auth token` line names
   `ANTHROPIC_AUTH_TOKEN` (not a claude.ai login). The gateway log shows
   the request hitting a local backend. No `api.anthropic.com` calls with
   `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` set.

## Troubleshooting

- **Claude Code asks to log in despite the curl check passing.** The
  credential did not reach the session — project `env` blocks apply only
  after the first-run trust prompt. Set `ANTHROPIC_AUTH_TOKEN` in the
  EnvSet (or `~/.claude/settings.json`), not only in a project file.
- **`401` on every request.** The credential is in the wrong variable:
  switch between `ANTHROPIC_AUTH_TOKEN` and `ANTHROPIC_API_KEY`, or
  regenerate the key at the gateway.
- **`400` naming `context_management`, `thinking`, or unrecognized
  fields.** The gateway's upstream rejects fields Claude Code sends.
  `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1` suppresses most pre-release
  fields; a smaller gateway context needs
  `CLAUDE_CODE_AUTO_COMPACT_WINDOW` set to the gateway's limit.
- **`ANTHROPIC_API_KEY` set but ignored, no prompt.** A previously
  declined key is ignored silently — re-approve it under `/config`
  ("Use custom API key").
