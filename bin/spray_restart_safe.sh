#!/usr/bin/env bash
# spray_restart_safe.sh — Settings-preserving safe restart & auto-resume for SPRAY.LAND Agent.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROFILE_NAME="${SPRAYLAND_PROFILE_NAME:-sprayland}"
PROFILE_DIR="$HOME/.hermes/profiles/$PROFILE_NAME"
STATE_DIR="${SPRAYLAND_STATE_DIR:-$HOME/.sprayland}"
PENDING_FILE="$STATE_DIR/restart_pending.json"

PY_BIN="$HOME/.hermes/hermes-agent/venv/bin/python"
if [ ! -x "$PY_BIN" ]; then
  PY_BIN="$(command -v python3)"
fi

FORCE=0
NO_NOTIFY=0
RENDER_CONFIG=0
REASON="manual"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --force) FORCE=1; shift ;;
    --no-notify) NO_NOTIFY=1; shift ;;
    --render-config) RENDER_CONFIG=1; shift ;;
    --reason) REASON="$2"; shift 2 ;;
    *) shift ;;
  esac
done

mkdir -p "$STATE_DIR"

ACTIVE_COUNT="$("$PY_BIN" - "$REPO_DIR/bin" << 'PYEOF'
import sys
sys.path.insert(0, sys.argv[1])
from spray_resume import list_jobs
print(int(list_jobs().get("active_count", 0)))
PYEOF
)"

if [ "$ACTIVE_COUNT" -gt 0 ] && [ "$FORCE" -eq 0 ]; then
  "$PY_BIN" - "$PENDING_FILE" "$REASON" "$ACTIVE_COUNT" << 'PYEOF'
import json, pathlib, sys, time
pathlib.Path(sys.argv[1]).write_text(json.dumps({
    "requested_at": int(time.time()),
    "reason": sys.argv[2],
    "active_count": int(sys.argv[3]),
}, indent=2) + "\n", encoding="utf-8")
PYEOF
  echo "{\"ok\": true, \"deferred\": true, \"active_count\": $ACTIVE_COUNT}"
  exit 0
fi

# Refresh SOUL.md & skills (preserving live model routing & .env secrets)
bash "$REPO_DIR/bin/spray_agent_setup.sh" --update-soul --profile "$PROFILE_NAME" >/dev/null

if [ "$RENDER_CONFIG" -eq 1 ] && [ -f "$PROFILE_DIR/config.yaml" ]; then
  "$PY_BIN" - "$REPO_DIR/bin" "$PROFILE_DIR/config.yaml" << 'PYEOF'
import pathlib, sys
sys.path.insert(0, sys.argv[1])
from spray_venice import load_routing, apply_routing_to_config_yaml
r = load_routing()
apply_routing_to_config_yaml(r["roles"], config_path=pathlib.Path(sys.argv[2]))
PYEOF
fi

# Record heartbeat right before restart so offline cursor stays accurate
"$PY_BIN" "$REPO_DIR/bin/spray_resume.py" heartbeat >/dev/null 2>&1 || true

systemctl --user restart hermes-gateway.service
ACTIVE_OK=0
for _ in 1 2 3 4 5 6 7 8 9 10; do
  sleep 2
  if [ "$(systemctl --user is-active hermes-gateway.service 2>/dev/null || true)" = "active" ]; then
    ACTIVE_OK=1
    break
  fi
done

if [ "$ACTIVE_OK" -ne 1 ]; then
  echo '{"ok": false, "error": "hermes-gateway.service failed to become active after restart."}' >&2
  exit 2
fi

rm -f "$PENDING_FILE"

RESUME_ARGS=("resume")
if [ "$NO_NOTIFY" -eq 0 ]; then
  RESUME_ARGS+=("--notify")
fi
RESUME_OUT="$("$PY_BIN" "$REPO_DIR/bin/spray_resume.py" "${RESUME_ARGS[@]}" 2>/dev/null || echo '{"ok":true}')"

echo "{\"ok\": true, \"restarted\": true, \"reason\": \"$REASON\", \"resume\": $RESUME_OUT}"
