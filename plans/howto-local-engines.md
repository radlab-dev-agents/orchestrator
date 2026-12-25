# Plan: "How to" — running agent engines locally (docs + front-end)

> **Status:** plan — **not implemented.** No docs, routes, or views exist yet.
> **Date:** 2026-12-25.
> **Language decision:** all How to content (docs and UI strings) in **English only**.
> **Scope decision:** all engines at once, not a pilot subset.

---

## 1. Background and opinion

The app already probes six CLIs (`claude`, `codex`, `copilot`, `qwen`, `opencode`,
`gemini` — `backend/app/engines/registry.py:55-56`), resolves per-agent environment
variables through attached EnvSets (`backend/app/services/envs.py:1-9`), and renders
Markdown in the front-end with a dependency-free renderer
(`backend/app/static/js/md.js`). What is missing is the *operator knowledge* that
connects those pieces: which files and variables make a given CLI stop calling the
cloud, and how to prove it.

Opinion: **yes, build it — as recipes, not as a second README.** A How to page is
worth doing only if each entry is a verifiable checklist (prerequisites → files →
variables → gateway variant → smoke test → "how to prove it is local"), and only if
there is a single source of truth. Hence the architecture below: Markdown in
`docs/howto/`, the front-end fetches and renders the same files. Duplicating the
text in JS views would guarantee drift.

Two honesty rules shape the whole thing:

1. **"100% local" must be defined, not promised.** A gateway in front of cloud
   backends is not local; a CLI with telemetry or update checks is not fully local
   even when the model is. Every recipe gets a verdict (see §3) instead of a
   blanket claim.
2. **No unverified variable names.** Engine CLIs change fast. Phase 0 (§6) verifies
   every config file, env var, and telemetry switch against the vendor's official
   docs (and, where possible, the installed CLI) before a recipe is written.
   Anything unverified is marked TBD in the draft and never published as fact.

## 2. Decisions (locked)

| Decision | Choice | Why |
|---|---|---|
| Source of truth | `docs/howto/*.md` + one `manifest.json` | Docs readable on GitHub, front renders the same bytes; no second copy. |
| Front-end loading | New `/api/howto` endpoints returning manifest + raw Markdown; rendered with existing `md.js` | Reuses `token_guard` (only `/api` is guarded — `backend/app/main.py:211-221`), `api.js`, and the safe renderer. No new static mount. |
| Metadata | Separate `manifest.json`, **not** YAML frontmatter | `md.js` has no frontmatter support; frontmatter would render as visible text. |
| Engines | All six probed engines, plus the gateway and general principles | A partial set would invite "why not mine?" follow-ups; the uniform template (§5) makes six cheap after the first. |
| Language | English only | Locked by the user; matches the rest of the UI. |
| Where engine variables go | Attached **EnvSets**, not the orchestrator's `.env` | EnvSets are per-agent and encrypted; `scrub_base_env` (`envs.py:25-33`) strips the orchestrator's own secrets (`ORCH_*`, `APP_TOKEN`, `DATABASE_URL`, …) from the base env, but anything exported in the shell still reaches *every* agent. |
| `Providers` | Documented as **not** used by engine CLIs | `model_providers` serves Helper/provider chats only; an engine recipe must never tell the user to configure a model there. |
| Gateway | LLM Router — correct URL `https://llm-router.cloud/` | `https://llmrouter.cloud/` only 301-redirects there. Open-source gateway; OpenAI-compatible endpoint in front of vLLM / Ollama / LM Studio / cloud APIs. Local only when its backends are local. |
| Nav placement | New **System** group after Runtime: `Help`, `Backup`, `Settings` | `Runtime` stays execution-only (`Machines`, `Environments`, `Providers`); `Backup`/`Settings` concern the app itself, not execution, and `Help` is documentation, not a runtime setting. `System`, not `Administration`/`Admin` — there are no roles or permissions. Order is read-only first, global config last. Pure reordering of `<a>` anchors in `index.html`; no hash or route changes. |

## 3. Definition of "local" (used on every page)

Three verdicts, shown as a badge on each recipe and stored in the manifest:

- **Local** — model, auth, and config stay on this machine / LAN; no cloud calls
  required for a normal turn (telemetry/update checks disabled or stated).
- **Local via gateway** — the CLI talks only to a local gateway (e.g. LLM Router);
  the gateway's backends must all be local for the verdict to hold.
- **Hybrid only / not local** — the CLI still needs a cloud account, cloud auth, or
  cloud-only features. The recipe says exactly which part cannot be localized
  instead of pretending otherwise.

Each recipe also gets a **"Prove it"** checklist: what to inspect (config files,
EnvSet contents, gateway logs) and what a successful smoke turn looks like.

## 4. Architecture

### 4.1 Docs layout

```
docs/howto/
  manifest.json          # index: slug, file, title, kind, engine, verdict, verified_*, order
  index.md               # landing: what "local" means here, how to use the recipes
  principles.md          # EnvSets vs .env, scrubbing, secrets, telemetry, backups of config
  gateway.md             # LLM Router install + local-only configuration
  claude.md
  codex.md
  copilot.md
  qwen.md
  opencode.md
  gemini.md
```

`docs/` today contains only `docs/screens/` screenshots, so this is a new
section; `README.md` gets one short pointer to it, no duplicated content.

### 4.2 Serving — allowlisted, read-only

- New module `backend/app/api/routes/howto.py`, registered in
  `backend/app/api/routes/__init__.py` like every other domain.
- `GET /api/howto` → the manifest (parsed JSON, validated server-side).
- `GET /api/howto/{slug}` → `{slug, title, markdown}` for **one** slug resolved
  against the manifest only. The handler never joins user input into a path:
  look up `slug` in the manifest, then read the manifest's own `file` name
  under `docs/howto/`. Unknown slug → 404. No listing of the directory, no
  other file types, no writes.
- Docs directory anchored to the repo root derived from `__file__`
  (`backend/app/main.py:33` defines `BASE` as `backend/app`; docs live at
  `BASE.parent.parent / "docs" / "howto"`) — never from the process CWD.
- **Rejected alternative:** mounting `docs/` as static files. It would expose
  every future doc (and invite someone to drop a secret in there) for zero
  benefit; the `/api` route keeps the `APP_TOKEN` guard and the allowlist.

### 4.3 Front-end

- New view `backend/app/static/js/views/howto.js`, route `howto` in
  `backend/app/static/js/main.js:51-68`, nav entry in
  `backend/app/templates/index.html` — in a new **System** group after
  Runtime, as `Help`, `Backup`, `Settings` (see §2). `Backup` and
  `Settings` move out of Runtime; Runtime keeps `Machines`, `Environments`,
  `Providers`. Only anchor reordering, no hash/route changes. Deep links:
  `#/howto` (list) and
  `#/howto/<slug>` (article).
- Layout: list of recipes from the manifest (title, engine, verdict badge,
  "verified with CLI `<version>` on `<date>`"), article rendered with
  `md()` from `md.js`. No new renderer, no frontmatter parsing.
- Fetch through `api.js` so the `X-App-Token` header is attached exactly as
  elsewhere. Missing/unknown slug → a plain "not found" state, no crash.
- Headings already map to `h3`–`h5` in `md.js`; do not restyle per page.
  In-page table of contents: **out of scope** unless Phase 3 shows it is
  needed — keep the view a dumb renderer of the docs.

### 4.4 Manifest shape (draft)

```json
{
  "slug": "claude",
  "file": "claude.md",
  "title": "Claude Code — local setup",
  "kind": "engine",
  "engine": "claude",
  "verdict": "local-via-gateway",
  "verified_cli_version": "…",
  "verified_on": "2026-…",
  "order": 10
}
```

`kind` is one of `guide` (index/principles), `gateway`, `engine`. The
`verified_*` fields are mandatory for engine recipes — a recipe without them
fails review (§8).

## 5. Content outline

### 5.1 `index.md` / `principles.md`

- The three verdicts (§3) and what "local" does **not** cover: model downloads,
  update checks, crash/telemetry reporting, OAuth logins.
- The orchestrator side: engine variables go in attached EnvSets (encrypted,
  per-agent, visible only as previews); the process base env is scrubbed of
  orchestrator secrets (`envs.py:17-24`) but otherwise passes through, so
  shell exports leak to every agent — prefer EnvSets.
- `Providers` (Settings → Providers) is for Helper/provider chats, not engine
  CLIs. Engine detection in the UI (`/api/system/engines`) only proves the CLI
  is installed and (via the auth hints in `registry.py:61-79`) roughly logged
  in — it does not prove locality.
- Backing up engine config files; keeping one local `EnvSet` per engine
  ("Local — Claude", "Local — Codex", …) instead of one mixed set.

### 5.2 `gateway.md` — LLM Router

- Install (method — Docker Compose / Helm / binary — to be verified in Phase 0;
  do not write the install steps from memory).
- Local-only configuration: backends restricted to local servers
  (Ollama, vLLM, LM Studio on localhost/LAN); no cloud backend keys present;
  bind to localhost/LAN only, enable its auth if it has one.
- Which protocol each engine recipe needs from the gateway (OpenAI-compatible
  is the known one; Anthropic-compatible support must be verified, not assumed).
- Wiring: one EnvSet "Local gateway" carrying the gateway URL + key; the same
  set attached to the agents that use it; gateway logs as the "prove it" source.

### 5.3 Engine recipes — one uniform template

Every engine page has the same sections, in this order:

1. **Verdict** — one of the three (§3), with the reason in one sentence.
2. **Prerequisites** — CLI install, local model server or gateway.
3. **Config files** — exact paths (starting from the auth hints the app already
   knows: Claude `~/.claude`, Codex `~/.codex/auth.json`, Copilot `~/.copilot`
   / `COPILOT_GITHUB_TOKEN`, Qwen `~/.qwen`, OpenCode
   `~/.local/share/opencode`, Gemini `~/.gemini` / `GEMINI_API_KEY` —
   `registry.py:61-79`) plus the *local-model* config, which Phase 0 must
   identify separately.
4. **Environment variables** — table: name, where it is set (EnvSet vs CLI
   config file), required?, secret?, effect. Every row verified in Phase 0.
5. **Gateway variant** — the same setup pointing at LLM Router instead of a
   direct local server, or "not supported by this CLI" with evidence.
6. **Disable cloud extras** — telemetry, update checks, auto-login prompts,
   cloud-only features (only switches that were verified to exist).
7. **Verify** — CLI version command, the app's engine status, one smoke turn,
   and the "prove it" inspection list.
8. **Troubleshooting** — the 3–5 failures actually seen during verification,
   not generic advice.

## 6. Phase 0 — research and verification (gate for all writing)

Before any recipe text is written, produce a verification matrix (one row per
engine ×: config file for local models, base-URL / provider env vars, gateway
protocol support, telemetry kill switch, login requirement, installed CLI
version tested). Sources: vendor official docs first, installed CLI
`--help` second. Record the CLI version and date in the matrix; these become
the manifest's `verified_cli_version` / `verified_on`.

Deliverable of Phase 0: a filled matrix (in the plan file's successor or a
`docs/howto/VERIFICATION.md` working note, deleted or kept as an appendix
depending on review) plus the final verdict per engine. If an engine turns
out to have **no** local mode, its recipe is a short honest "hybrid only"
page — that is a successful outcome, not a failure.

## 7. Phases

1. **Docs skeleton + principles + gateway.** `manifest.json` with the
   `index` / `principles` / `gateway` entries, the three pages, and the
   uniform template applied to `gateway.md`. Review verdicts and the
   "100% local" wording with the user before engine pages start.
2. **Engine recipes (all six).** One page per engine from the §6 matrix,
   each ending in a real smoke test on this machine where feasible. No page
   ships without its `verified_*` manifest fields.
3. **Front-end.** `routes/howto.py` + registration, `views/howto.js`,
   route + nav entry. Fetch manifest, render list and article with `md()`.
   Error states: unknown slug, fetch failure, empty manifest.
4. **Integration pass.** README pointer (one section, links only), cross-links
   from `Environments` / `Providers` views if cheap ("See How to → …"),
   CHANGELOG entry. No changes to engines, EnvSet resolution, or
   `model_providers` behaviour.

## 8. Tests and acceptance

Backend (`backend/tests/`, following the existing `app_harness.py` pattern):

- manifest loads; every entry has `slug`, `file`, `title`, `kind`, and engine
  entries have `verified_cli_version` / `verified_on` / `verdict`;
- `GET /api/howto/{slug}` returns the Markdown for a known slug;
- unknown slug → 404; traversal-style slugs (`../`, `..%2f`, absolute paths)
  → 404 and never serve a file outside `docs/howto/`;
- a manifest entry pointing at a non-`.md` or missing file fails loudly
  (test, not silent 200).

Front-end: follow the existing JS-test pattern (`backend/tests/test_md_js.py`,
`test_js_imports.py`) — at minimum the view imports cleanly and the route
resolves; manual check that the article renders identically to the `.md`
file (same headings, tables, code fences).

Acceptance:

- all six engines + gateway + principles present, English only, each engine
  page carries a verdict and `verified_*` metadata;
- no env var or config file in any recipe that Phase 0 did not verify;
- front renders exactly the docs bytes; editing a `.md` changes the UI
  without a code change;
- no real secrets anywhere in `docs/howto/` (placeholders only);
- `rg -i llmrouter` in docs uses the hyphenated `llm-router.cloud` URL.

## 9. Risks and open questions

- **CLI drift** — the main risk. Mitigation: `verified_*` metadata on every
  recipe, verdict badges, and a re-verification pass whenever an engine's
  launch flags change in `backend/app/engines/`.
- **Some engines may be hybrid-only** (cloud auth required even with local
  models). The plan accepts this; the recipe must say so plainly.
- **Gateway install method** — verify in Phase 0 (Compose vs Helm vs binary);
  also whether it offers an Anthropic-compatible endpoint.
- **Custom / demo engines** — out of scope for v1; `custom` recipes would
  just restate the user's own script.
- **Publishing docs elsewhere** (GitHub Pages, etc.) — out of scope; the
  docs are served by the app only.

## 10. File inventory

**New:** `docs/howto/manifest.json`, `docs/howto/{index,principles,gateway,claude,codex,copilot,qwen,opencode,gemini}.md`,
`backend/app/api/routes/howto.py`, `backend/app/static/js/views/howto.js`,
`backend/tests/test_howto.py`.

**Modified:** `backend/app/api/routes/__init__.py` (register route),
`backend/app/static/js/main.js` (route), `backend/app/templates/index.html`
(nav), `README.md` (pointer only), `CHANGELOG.md`.

**Untouched:** engines, EnvSet resolution/scrubbing, `model_providers`,
`md.js` (rendering only — if a docs feature is missing from the renderer,
fix the renderer, not the view).
