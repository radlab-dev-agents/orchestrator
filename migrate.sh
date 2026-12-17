#!/usr/bin/env bash
# Schema migrations. Safe to run against an existing database.
#
#   ./migrate.sh              # add the missing tables and columns
#   ./migrate.sh --dry-run    # only show the plan
#   ./migrate.sh --json       # machine-readable report
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

# --- Python: resolved ONCE for the whole script (absolute path, we cd into backend/) ---
if [ -n "${PYTHON:-}" ] && command -v "$PYTHON" >/dev/null 2>&1; then
  PY="$(command -v "$PYTHON")"
elif [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
else
  echo "no python 3 in PATH (set PYTHON=...)" >&2; exit 1
fi

if [ ! -f .env ]; then
  echo "! no .env — copying from .env.example (run ./init.sh to finish the setup)"
  cp .env.example .env
fi

mkdir -p backend/data
cd backend
exec "$PY" -m app.migrate "$@"
