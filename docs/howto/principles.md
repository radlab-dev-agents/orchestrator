# Principles: EnvSets, scrubbing, secrets, telemetry

Read this once before any engine recipe. The recipes assume these rules.

## Engine variables go in EnvSets, not the shell

Each agent resolves its environment as: process base env (scrubbed) →
attached EnvSets (in attachment order) → per-turn overrides. The resolution
order and the scrubbing are in `backend/app/services/envs.py`.

- **Attached EnvSets** are per-agent, encrypted at rest, and shown in the UI
  only as previews. This is the right home for engine variables such as
  `ANTHROPIC_BASE_URL`, `COPILOT_PROVIDER_BASE_URL`, or a gateway key.
- The process **base env is scrubbed** of the orchestrator's own secrets
  (`SYQENZA_*`, `APP_TOKEN`, `DATABASE_URL`, `UVICORN_*`, `PLAYWRIGHT_*`,
  `DATA_DIR`, `APP_HOST`, `APP_PORT`, `ALLOW_YOLO`, `DEMO_ENGINE`) — but
  everything else in the shell passes through to **every** agent. An
  `export ANTHROPIC_API_KEY=...` in your profile therefore reaches all
  agents, including ones that should be local-only.
- Prefer one EnvSet per engine, named after the setup: "Local — Claude",
  "Local — Codex", "Local gateway". Attach it only to agents that use that
  engine and that setup. Never put a cloud key and a local base URL in the
  same set — the CLI picks one, and it is not always the one you expect.

## Providers are not for engine CLIs

**Settings → Providers** (`model_providers`) serves Helper/provider chats
only — direct model calls from the chat UI. Engine CLIs never read it. A
recipe that told you to configure a model there would be wrong: engine
variables and config files are the only levers the CLIs see.

Engine detection in the UI (`/api/system/engines`) only proves the CLI is
installed and, via the auth hints, roughly logged in. It says nothing about
locality: a logged-in CLI can still be talking to the cloud.

## What to disable, and how honestly

Three kinds of traffic leave the machine even when the model is local:

- **Telemetry / crash reporting** — disabled per engine where a verified
  switch exists (Claude Code, Codex, Copilot, Gemini). Qwen Code and
  OpenCode have no verified telemetry switch — their recipes say so
  instead of inventing one.
- **Update checks** — the CLI may phone home for a newer version. Disable
  with the engine's switch (`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`,
  `COPILOT_AUTO_UPDATE=false`, `general.enableAutoUpdate`, `"update":
  "disable"`), and plan a manual update path.
- **Login / account prompts** — some CLIs still want an OAuth login even
  with a local model. The recipes state whether a login is required for
  the local setup or not.

## Backing up engine config

Engine config files are plain text in your home directory — back them up
with the rest of your dotfiles, but never commit real keys:

- `~/.claude/settings.json` — the `env` block may hold a gateway key.
- `~/.codex/config.toml` — provider entries; keys live in env vars, not
  the file, when you use `env_key`.
- `~/.copilot/settings.json`, `~/.copilot/providers.json` — the providers
  file may hold keys.
- `~/.qwen/settings.json`, `~/.qwen/.env` — `.env` holds real keys.
- `~/.config/opencode/opencode.json(c)` — credentials by `{env:VAR}`
  reference, so the file itself is safe to share.
- `~/.gemini/settings.json` — rarely holds secrets, but check before
  sharing.

The orchestrator's own **Backup** page exports EnvSets (with secret values
only when you tick the box) — that backup is the right place to keep the
EnvSets themselves. Engine config files are not part of it.

## A note on placeholders

Every recipe uses placeholder values such as `http://127.0.0.1:11434/v1`,
`sk-llmr-live-REPLACE-ME`, and `local-model`. Replace them with your own
values; never paste a real key into a recipe or into a shared config file.
