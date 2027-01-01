#!/usr/bin/env bash
# Deletes the local database and working data (logs, artifacts). Irreversible.
# The agents' git copies (~/.syqenza/worktrees or SYQENZA_WORKTREES_DIR) are kept.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
read -r -p "Delete backend/data (database, logs, artifacts)? [yes/N] " answer
case "$answer" in
  tak|t|yes|y) rm -rf backend/data && echo "cleaned" ;;
  *) echo "cancelled" ;;
esac
