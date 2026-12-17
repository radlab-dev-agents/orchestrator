#!/usr/bin/env bash
# Deletes the local database and working data (logs, worktrees, artifacts). Irreversible.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
read -r -p "Delete backend/data (database, logs, worktrees, artifacts)? [yes/N] " answer
case "$answer" in
  tak|t|yes|y) rm -rf backend/data && echo "cleaned" ;;
  *) echo "cancelled" ;;
esac
