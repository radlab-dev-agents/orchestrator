#!/usr/bin/env bash
# Environment and database bootstrap. Idempotent: safe to run many times.
#
#   ./init.sh                 # venv + dependencies + .env + empty (no demo data)
#   ./init.sh --insert-demo   # additionally the playground (demo repo, 3 agents, flow)
#   ./init.sh --reset         # WARNING: deletes backend/data (database, logs, artifacts)
#   ./init.sh --no-venv       # no venv, use the system python
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

INSERT_DEMO=0
RESET=0
USE_VENV=1
for arg in "$@"; do
  case "$arg" in
    --insert-demo|--seed) INSERT_DEMO=1 ;;   # --seed: the old name, still works
    --reset) RESET=1 ;;
    --no-venv) USE_VENV=0 ;;
    -h|--help) awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

# --- Python: resolved ONCE, from here on the script only uses "$PY" -------------
# Order: $PYTHON (if given) -> project venv -> python3 from PATH.
resolve_python() {
  local candidate
  for candidate in "${PYTHON:-}" "$ROOT/.venv/bin/python" "python3" "python"; do
    [ -n "$candidate" ] || continue
    if command -v "$candidate" >/dev/null 2>&1; then
      command -v "$candidate"
      return 0
    fi
  done
  return 1
}

PY="$(resolve_python)" || { echo "no python 3 in PATH (set PYTHON=...)" >&2; exit 1; }
echo "-> Python: $("$PY" -V 2>&1) [$PY]"

if [ "$RESET" = 1 ]; then
  echo "-> cleaning backend/data (database, logs, artifacts)"
  echo "   (the agents' git copies in ~/.syqenza/worktrees or SYQENZA_WORKTREES_DIR are kept)"
  rm -rf backend/data
fi

if [ "$USE_VENV" = 1 ] && [ ! -x "$ROOT/.venv/bin/python" ]; then
  echo "-> creating the venv (.venv)"
  "$PY" -m venv .venv
  PY="$ROOT/.venv/bin/python"          # from here on always the venv — no `source activate`
fi

if [ "$USE_VENV" = 1 ]; then
  PY="$ROOT/.venv/bin/python"
  echo "-> using the venv: $PY"
fi

echo "-> installing dependencies"
"$PY" -m pip install -q --upgrade pip
"$PY" -m pip install -q -r backend/requirements.txt

if [ ! -f .env ]; then
  cp .env.example .env
  echo "-> created .env from .env.example"
else
  echo "-> .env already exists, not overwriting"
fi

# A network-exposed app (APP_HOST outside loopback, or SYQENZA_LAN=1) needs
# APP_TOKEN — generate one now so the first start is already protected
# (the server enforces this too).
if { grep -Eqi '^SYQENZA_LAN=(1|true|yes|on)' .env || \
     ( grep -Eq '^APP_HOST=(0\.0\.0\.0|::|[A-Za-z0-9-]+)' .env && \
       ! grep -Eq '^APP_HOST=(127\.0\.0\.1|localhost)' .env ); } && \
   grep -Eq '^APP_TOKEN=$' .env; then
  TOKEN="$("$PY" -c 'import secrets; print(secrets.token_urlsafe(24))')"
  # portable in-place edit (no sed -i, works on macOS too)
  TMP_ENV="$(mktemp)" && while IFS= read -r line; do
    case "$line" in APP_TOKEN=*) printf 'APP_TOKEN=%s\n' "$TOKEN" ;; *) printf '%s\n' "$line" ;; esac
  done < .env > "$TMP_ENV" && mv "$TMP_ENV" .env
  echo "-> app is network-exposed (APP_HOST/SYQENZA_LAN): generated APP_TOKEN into .env"
fi

mkdir -p backend/data
echo "-> initializing / migrating the schema (no demo data at all)"
( cd backend && "$PY" -m app.migrate )

if [ "$INSERT_DEMO" = 1 ]; then
  echo "-> adding demo data: starting the server in the background for seeding"
  ( cd backend && exec "$PY" run.py ) >/tmp/orchestrator-init.log 2>&1 &
  SEED_SERVER_PID=$!
  for _ in $(seq 1 40); do
    if curl -fsS "http://127.0.0.1:${APP_PORT:-8080}/healthz" >/dev/null 2>&1; then break; fi
    sleep 0.5
  done
  "$PY" scripts/seed_demo.py || echo "! seeding failed (did the server start?) — see /tmp/orchestrator-init.log"
  # We kill ONLY the process we started ourselves (never someone else's server on that port).
  kill "$SEED_SERVER_PID" 2>/dev/null || true
  sleep 1
fi

echo
if [ "$INSERT_DEMO" = 1 ]; then
  echo "✅ done (with demo data). Start: ./run.sh"
else
  echo "✅ done. Database without demo data — add an agent in the UI or run: ./init.sh --insert-demo"
fi
echo "   start: ./run.sh    (or: ./run.sh --port 8090)"
echo "   migrations: ./migrate.sh [--dry-run]    reset: ./init.sh --reset"
