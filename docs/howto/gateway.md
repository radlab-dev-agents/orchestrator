# LLM Router gateway — local-only setup

**Verdict: Local via gateway.** LLM Router is an open-source gateway
(<https://llm-router.cloud/>) that sits in front of local and hosted model
servers behind one configurable entry point. It is local only while every
backend it is configured with is local. One cloud backend, one cloud API
key in the config, and the verdict is gone — the gateway does not care
which backend served a given request.

## Prerequisites

- Python 3.10+ for the pip install, or Docker for the container.
- A local model server to front: Ollama, vLLM, llama.cpp, or LM Studio.
  Discovery also covers KoboldCpp and TabbyAPI.
- The gateway machine reachable from the agents that use it (localhost or
  LAN). Bind it to localhost/LAN only — see below.

## Install

Pick one. All three install the same `llm-router` CLI (verified with
1.1.12; the project site currently lists a newer release).

pip:

```bash
pip install "radlab-llm-router[api]"
llm-router --version
```

Docker:

```bash
docker run -d -p 5555:8080 quay.io/radlab/llm-router:v1.1.13
```

Helm (chart in the project repository):

```bash
helm upgrade --install my-llm-router ./helm_charts/llm-router \
  --namespace my-namespace --create-namespace --set redis.enabled=true
```

## Local-only configuration

1. Discover local backends and generate the config:

   ```bash
   llm-router config discover localhost
   ```

   This scans localhost for local LLM servers and writes
   `models-config.json`. Review the file: every provider entry must point
   at a localhost/LAN address. Delete any cloud provider entries the
   discovery or a template added.

2. Start the server bound to localhost/LAN, with auth on, and the config
   you reviewed:

   ```bash
   llm-router server start --host 127.0.0.1 --port 5555 --auth 1 \
     --models-config ./models-config.json
   ```

   `--auth 1` turns on key authentication (auth is off by default).
   Check with `llm-router server status`; follow the log with
   `llm-router server log`.

3. Issue a key for the agents:

   ```bash
   llm-router auth key generate --policy internal-only --store redis
   ```

   Keys look like `sk-llmr-live-…`. Store the key in an EnvSet (see
   below), never in the config file or a shell profile. Rotate or disable
   keys with `llm-router auth key rotate` / `disable`.

4. Prove the gateway is local-only: in `models-config.json` there is no
   cloud provider, no cloud API key, and no `https://` backend other than
   your own LAN hosts. The server binds `127.0.0.1` (or a LAN address),
   not `0.0.0.0` facing the internet.

## Protocols each engine needs

| Engine | Protocol | Gateway path |
|---|---|---|
| Claude Code | Anthropic Messages API | `/v1/messages` |
| Codex | OpenAI Responses API | `/v1/responses` |
| Copilot CLI | OpenAI-compatible (`completions` or `responses`) | `/v1/chat/completions` or `/v1/responses` |
| Qwen Code | OpenAI-compatible (or Anthropic/Gemini) | `/v1/chat/completions` |
| OpenCode | OpenAI-compatible | `/v1/chat/completions` |
| Gemini CLI | — | No gateway support verified |

LLM Router exposes `/v1/chat/completions`, `/v1/responses`,
`/v1/embeddings`, and the Anthropic-style `/v1/messages`, so every engine
above except Gemini CLI can go through it. The engine recipes say which
path and which variables to set.

## Wiring: one EnvSet for the gateway

Create one EnvSet, e.g. "Local gateway", holding only the gateway URL and
key:

| Variable | Example | Secret? |
|---|---|---|
| `LLM_ROUTER_URL` | `http://127.0.0.1:5555` | no |
| `LLM_ROUTER_KEY` | `sk-llmr-live-REPLACE-ME` | yes |

The engine recipes then reference these by name — each recipe tells you
which of its own variables to point at `LLM_ROUTER_URL` and which at
`LLM_ROUTER_KEY`. Attach the set only to agents that use the gateway.
Keep the gateway key out of the orchestrator's `.env` and out of shell
profiles: the base env passes through to every agent.

## Verify

1. `llm-router server status` — the server is up, bound to the address
   you chose, with the config you reviewed.
2. A direct request through the gateway (replace the model with one from
   your `models-config.json`):

   ```bash
   curl -sS http://127.0.0.1:5555/v1/chat/completions \
     -H "Authorization: Bearer $LLM_ROUTER_KEY" \
     -H "content-type: application/json" \
     -d '{"model": "local-model", "messages": [{"role": "user", "content": "."}], "max_tokens": 1}'
   ```

   A JSON response means the gateway reached a local backend. A `401`
   means the key was rejected — regenerate it, do not disable auth.
3. One smoke turn from the engine, following that engine's recipe.
4. **Prove it:** the gateway log (`llm-router server log`) shows the
   request hitting a local backend, and `models-config.json` still has no
   cloud entries. If a request shows up in a cloud provider's logs, the
   config drifted — remove the backend and restart the server.

## Troubleshooting

- **Server starts but requests fail with 401.** Auth is on and the key is
  missing or wrong. Generate a key and put it in the EnvSet; do not
  restart with `--auth 0` to "fix" it.
- **`config discover` finds nothing.** The local server is not listening
  on a scanned port, or it needs a moment to come up. Start Ollama/vLLM
  first, then re-run discovery. Check `--all-ports` if the server listens
  on a non-standard port.
- **The gateway works, the engine does not.** Usually a protocol or path
  mismatch (see the table above) or a trailing-slash difference in the
  base URL. Run the engine's curl check first, then the smoke turn.
- **A model name works in curl but not in the engine.** The engine sends
  its own model name; set the recipe's model variable to the exact id
  from `models-config.json`.
