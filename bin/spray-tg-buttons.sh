#!/usr/bin/env bash
# spray-tg-buttons.sh — Quick wrapper for SPRAY.LAND Telegram Kitchen Sink & sub-menu keyboards.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${SPRAYLAND_PYTHON:-python3}"
if [ -x "$HOME/.hermes/hermes-agent/venv/bin/python" ]; then
  PY="$HOME/.hermes/hermes-agent/venv/bin/python"
fi

PRESET="${1:-kitchen-sink}"
shift || true

exec "$PY" "$SCRIPT_DIR/spray_notify.py" buttons "$PRESET" "$@"
