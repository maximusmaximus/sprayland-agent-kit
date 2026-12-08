#!/usr/bin/env bash
# spray_autoupdate.sh — Safe fast-forward auto-updater for sprayland-agent-kit-kit repo.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY_BIN="$HOME/.hermes/hermes-agent/venv/bin/python"
if [ ! -x "$PY_BIN" ]; then
  PY_BIN="$(command -v python3)"
fi

cd "$REPO_DIR"
git config core.fileMode false >/dev/null 2>&1 || true
OLD_SHA="$(git rev-parse HEAD 2>/dev/null || echo none)"
git fetch origin main --quiet || exit 0
NEW_SHA="$(git rev-parse origin/main 2>/dev/null || echo "$OLD_SHA")"

if [ "$OLD_SHA" = "$NEW_SHA" ]; then
  exit 0
fi

git merge --ff-only origin/main --quiet || exit 0

# Verify tests & secret scan before activating updated code
"$PY_BIN" -m unittest discover -s "$REPO_DIR/tests" >/dev/null
"$PY_BIN" "$REPO_DIR/tests/secret_scan.py" "$REPO_DIR" >/dev/null

bash "$REPO_DIR/bin/spray_restart_safe.sh" --reason "repo-autoupdate-${NEW_SHA:0:8}" >/dev/null
