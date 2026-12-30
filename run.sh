#!/usr/bin/env bash
# Start the application (foreground, Ctrl+C stops it).
#
#   ./run.sh                     # http://127.0.0.1:8080
#   ./run.sh --port 8090         # another port (overrides APP_PORT from .env)
#   ./run.sh --no-migrate        # skip the automatic migration on startup
#   ./run.sh --insert-demo       # if the database is empty: add the playground
#
# The script pulls in the venv and dependencies by itself when they are missing (./init.sh).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

MIGRATE=1
INSERT_DEMO=0
ARGS=()      # expanded as ${ARGS[@]+…}: bash 3.2 of macOS takes an empty array for an unset one
while [ $# -gt 0 ]; do
  case "$1" in
    --no-migrate) MIGRATE=0; shift ;;
    --insert-demo|--seed) INSERT_DEMO=1; shift ;;
    -h|--help) awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "$0"; exit 0 ;;
    *) ARGS+=("$1"); shift ;;
  esac
done

if [ ! -x "$ROOT/.venv/bin/python" ] || [ ! -f .env ]; then
  echo "-> first run: bootstrapping the environment"
  ./init.sh
fi

# --- Python: resolved ONCE for the whole script -------------------------------
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || command -v python)"

if [ "$MIGRATE" = 1 ]; then
  echo "-> checking the database schema"
  ( cd backend && "$PY" -m app.migrate ) || {
    echo "! migration failed — details above. Start anyway? [y/N]"
    read -r answer; case "$answer" in t|y|yes) ;; *) exit 1 ;; esac
  }
fi

if [ "$INSERT_DEMO" = 1 ]; then
  ( cd backend && exec "$PY" run.py ${ARGS[@]+"${ARGS[@]}"} ) >/tmp/orchestrator-run.log 2>&1 &
  SEED_SERVER_PID=$!
  for _ in $(seq 1 40); do
    curl -fsS "http://127.0.0.1:8080/healthz" >/dev/null 2>&1 && break
    sleep 0.5
  done
  "$PY" scripts/seed_demo.py || echo "! seeding failed"
  kill "$SEED_SERVER_PID" 2>/dev/null || true
  sleep 1
fi

cd backend
echo "-> start: http://127.0.0.1:8080  (Ctrl+C stops)"
exec "$PY" run.py ${ARGS[@]+"${ARGS[@]}"}
