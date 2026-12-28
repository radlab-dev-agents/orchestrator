# How to run agent engines locally

Recipes for making each engine CLI stop calling the cloud and use models on
this machine or on the LAN instead. Every recipe is a checklist: prerequisites,
config files, environment variables, a gateway variant, a smoke test, and a
"prove it" inspection list. Nothing here is a promise — each page carries a
verdict, and the verdict says exactly what still leaves the machine.

## What "local" means here

Three verdicts, shown on every recipe:

- **Local** — model, auth, and config stay on this machine or the LAN. A
  normal turn needs no cloud call. Telemetry and update checks are disabled
  or explicitly stated.
- **Local via gateway** — the CLI talks only to a local gateway (for example
  LLM Router). The verdict holds only while every backend behind the gateway
  is local too.
- **Hybrid only / not local** — the CLI still needs a cloud account, cloud
  auth, or a cloud-only feature. The recipe says which part cannot be
  localized instead of pretending otherwise.

"Local" does **not** cover: model downloads (the first pull of a model is a
cloud fetch), update checks, crash/telemetry reporting, or OAuth logins.
Recipes disable those where a verified switch exists and say so where it
does not.

## How to use the recipes

0. Prepare the host that will run the worker and agent CLIs using the
   setup guide for your OS: [Ubuntu](install-ubuntu.md),
   [Windows](install-windows.md), or [macOS](install-macos.md).
1. Read [Principles](principles.md) once: where engine variables belong
   (EnvSets, not the shell), what the orchestrator scrubs, and why the
   **Providers** page is not where engine CLIs are configured.
2. If you want one entry point for several engines, set up the
   [LLM Router gateway](gateway.md) first.
3. Open your engine's recipe and follow it top to bottom. The sections are
   in the same order everywhere: verdict, prerequisites, config files,
   environment variables, gateway variant, disabling cloud extras, verify,
   troubleshooting.
4. Finish with the recipe's **Prove it** checklist. A recipe is done when
   you can show, from config files and logs, that the turn stayed local.

## Machine setup

| OS | Guide |
|---|---|
| Linux (Ubuntu / Debian) | [Machine setup — Linux (Ubuntu)](install-ubuntu.md) |
| Windows (WSL2 / PowerShell) | [Machine setup — Windows](install-windows.md) |
| macOS (Apple Silicon / Intel) | [Machine setup — macOS](install-macos.md) |

## Recipes

| Recipe | Verdict |
|---|---|
| [Principles](principles.md) | — |
| [LLM Router gateway](gateway.md) | Local via gateway |
| [Claude Code](claude.md) | Local via gateway |
| [Codex](codex.md) | Local |
| [Copilot CLI](copilot.md) | Local |
| [Qwen Code](qwen.md) | Local |
| [OpenCode](opencode.md) | Local |
| [Gemini CLI](gemini.md) | Hybrid only / not local |

## Verification

Every variable and config file in these recipes was checked against the
vendor's official docs (and, where the CLI was installed, its `--help`)
before the recipe was written. The checked facts, sources, and dates are in
[VERIFICATION.md](VERIFICATION.md). Engine CLIs change fast: if a recipe
does not match your CLI's `--help`, trust `--help` and treat the recipe as
stale. The manifest records the CLI version and date each recipe was
verified against.
