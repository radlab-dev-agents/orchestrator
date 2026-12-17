#!/usr/bin/env bash
# Convenience shortcut: ./scripts/dev.sh == ./init.sh && ./run.sh
# The canonical scripts live in the project root (init.sh, run.sh, migrate.sh).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
[ -d .venv ] && [ -f .env ] || ./init.sh
exec ./run.sh "$@"
