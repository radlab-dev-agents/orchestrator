#!/usr/bin/env bash
# Remote machine worker. You run THIS on the computer that should host the agents.
#
# 1. In the orchestrator: the "Machines" tab -> + New machine -> copy the ready command.
# 2. Here: paste it and run it. The worker connects to the server itself (no open ports).
#
#   ./run-worker.sh --url http://192.168.0.10:8080 --id <id> --secret <secret>
#   ./run-worker.sh ... --max-concurrency 2
#   ./run-worker.sh ... --path-map /srv/repo=/home/you/repo
#
# Extra options: --name, --scope, --keep-worktrees, --insecure, --once (see --help).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

# --- Python: resolved ONCE for the whole script ---
if [ -n "${PYTHON:-}" ] && command -v "$PYTHON" >/dev/null 2>&1; then
  PY="$(command -v "$PYTHON")"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
else
  echo "no python3 in PATH (set PYTHON=...)" >&2; exit 1
fi

# a venv only for the worker dependencies (websockets) — we never touch the server venv
WORKER_PY="$ROOT/.worker-venv/bin/python"
if [ ! -x "$WORKER_PY" ]; then
  echo "-> creating .worker-venv and installing 'websockets'"
  "$PY" -m venv .worker-venv
  "$WORKER_PY" -m pip install -q --upgrade pip
  "$WORKER_PY" -m pip install -q "websockets>=12 install sqlalchemy greenlet aiosqlite cryptography"
fi
PY="$WORKER_PY"        # from here on the script uses only this path

echo "-> checking the available CLI engines"
for bin in claude codex; do
  if command -v "$bin" >/dev/null; then echo "   ✓ $bin ($("$bin" --version 2>/dev/null | head -1))"
  else echo "   ✗ $bin — not in PATH (install it if you want to use it)"; fi
done

exec "$PY" worker/worker.py "$@"
