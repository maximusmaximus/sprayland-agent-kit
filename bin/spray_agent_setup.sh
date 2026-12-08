#!/usr/bin/env bash
# spray_agent_setup.sh — Install, update, configure & verify SPRAY.LAND Hermes Agent on Raspberry Pi.
#
# Usage:
#   spray_agent_setup.sh --install --venice-key <KEY> [--telegram-token <TOK>] [--chat-id <YOUR_CHAT_ID>]
#   spray_agent_setup.sh --set-telegram-token <TOK> [--chat-id <YOUR_CHAT_ID>]
#   spray_agent_setup.sh --update-soul
#   spray_agent_setup.sh --status
#   spray_agent_setup.sh --verify

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROFILE_NAME="${SPRAYLAND_PROFILE_NAME:-sprayland}"
PROFILE_DIR="$HOME/.hermes/profiles/$PROFILE_NAME"
STATE_DIR="${SPRAYLAND_STATE_DIR:-$HOME/.sprayland}"

HERMES_BIN="$HOME/.hermes/hermes-agent/venv/bin/hermes"
if [ ! -x "$HERMES_BIN" ]; then
  HERMES_BIN="$(command -v hermes || echo "$HOME/.local/bin/hermes")"
fi
PY_BIN="$HOME/.hermes/hermes-agent/venv/bin/python"
if [ ! -x "$PY_BIN" ]; then
  PY_BIN="$(command -v python3)"
fi

CHAT_ID="${SPRAYLAND_DEFAULT_CHAT_ID:-}"
VENICE_KEY=""
TG_TOKEN=""
MODE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --install) MODE="install"; shift ;;
    --update-soul) MODE="update-soul"; shift ;;
    --set-telegram-token) MODE="set-tg"; TG_TOKEN="$2"; shift 2 ;;
    --status) MODE="status"; shift ;;
    --verify) MODE="verify"; shift ;;
    --venice-key) VENICE_KEY="$2"; shift 2 ;;
    --telegram-token) TG_TOKEN="$2"; shift 2 ;;
    --chat-id) CHAT_ID="$2"; shift 2 ;;
    --profile) PROFILE_NAME="$2"; PROFILE_DIR="$HOME/.hermes/profiles/$PROFILE_NAME"; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 1 ;;
  esac
done

install_systemd_units() {
  mkdir -p "$HOME/.config/systemd/user"
  for u in "$REPO_DIR"/systemd/*; do
    [ -f "$u" ] || continue
    cp "$u" "$HOME/.config/systemd/user/$(basename "$u")"
  done
  systemctl --user daemon-reload
  systemctl --user enable --now sprayland-watchdog.timer
  systemctl --user enable --now sprayland-upstream-sync.timer
  systemctl --user enable --now sprayland-model-refresh.timer
  systemctl --user enable --now sprayland-autoupdate.timer
  systemctl --user enable sprayland-boot-notify.service
}

sync_soul_and_skills() {
  mkdir -p "$PROFILE_DIR/skills" "$PROFILE_DIR/plugins" "$HOME/.hermes/plugins"
  cp "$REPO_DIR/SOUL.md" "$PROFILE_DIR/SOUL.md"
  find "$PROFILE_DIR/skills" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
  for sk in "$REPO_DIR"/skills/*; do
    [ -d "$sk" ] || continue
    ln -sfn "$sk" "$PROFILE_DIR/skills/$(basename "$sk")"
  done
  if [ -d "$STATE_DIR/upstream/skills" ]; then
    for usk in "$STATE_DIR"/upstream/skills/*; do
      [ -d "$usk" ] || continue
      ln -sfn "$usk" "$PROFILE_DIR/skills/upstream-$(basename "$usk")"
    done
  fi
  # Link and enable native Hermes Telegram inline-button plugin (sprayland-inline)
  # IMPORTANT: Under Hermes multiplex mode, each profile has its own PluginManager reading
  # $PROFILE_DIR/config.yaml — enable inside HERMES_HOME="$PROFILE_DIR" explicitly!
  if [ -d "$REPO_DIR/hermes_plugin/sprayland-inline" ]; then
    ln -sfn "$REPO_DIR/hermes_plugin/sprayland-inline" "$HOME/.hermes/plugins/sprayland-inline"
    ln -sfn "$REPO_DIR/hermes_plugin/sprayland-inline" "$PROFILE_DIR/plugins/sprayland-inline"
    HERMES_HOME="$PROFILE_DIR" "$HERMES_BIN" plugins enable sprayland-inline >/dev/null 2>&1 || true
    "$HERMES_BIN" plugins enable sprayland-inline >/dev/null 2>&1 || true
  fi
  rm -f "$PROFILE_DIR/.skills_prompt_snapshot.json"
}

case "$MODE" in
  update-soul)
    sync_soul_and_skills
    echo "Updated SOUL.md and refreshed skill symlinks for profile '$PROFILE_NAME'."
    exit 0
    ;;

  set-tg)
    [ -n "$TG_TOKEN" ] || { echo "Telegram bot token required." >&2; exit 1; }
    mkdir -p "$PROFILE_DIR"
    ENV_FILE="$PROFILE_DIR/.env"
    touch "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    "$PY_BIN" - "$ENV_FILE" "$TG_TOKEN" "$CHAT_ID" << 'PYEOF'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
tok, cid = sys.argv[2], sys.argv[3]
lines = [l for l in p.read_text(encoding="utf-8", errors="replace").splitlines()
         if not l.startswith(("TELEGRAM_BOT_TOKEN=", "TELEGRAM_ALLOWED_USERS=", "TELEGRAM_HOME_CHANNEL="))]
lines.extend([
    f"TELEGRAM_BOT_TOKEN={tok}",
    f"TELEGRAM_ALLOWED_USERS={cid}",
    f"TELEGRAM_HOME_CHANNEL={cid}",
])
p.write_text("\n".join(lines) + "\n", encoding="utf-8")
PYEOF
    chmod 600 "$ENV_FILE"
    systemctl --user restart hermes-gateway.service
    sleep 4
    "$PY_BIN" "$REPO_DIR/bin/spray_notify.py" buttons kitchen-sink \
      --text "🟢 SPRAY.LAND Agent Online (@your_sprayland_bot)\n• Ready to find & solidify land\n• 14,793+ 3D models (6 repos) + Custom 3D Preview Gate\n• Venice M-tier ($3/day) Uncensored-First Auto-Router" || true
    exit 0
    ;;

  install)
    echo "Installing SPRAY.LAND Hermes Agent profile '$PROFILE_NAME'..."
    mkdir -p "$PROFILE_DIR/skills" "$STATE_DIR/previews" "$STATE_DIR/pending_placements" "$STATE_DIR/resume_queue" "$STATE_DIR/upstream"
    chmod 700 "$STATE_DIR" "$STATE_DIR/resume_queue"
    chmod +x "$REPO_DIR"/bin/*.sh "$REPO_DIR"/bin/*.py

    sync_soul_and_skills

    # Render config.yaml
    "$PY_BIN" - "$REPO_DIR/config/config.template.yaml" "$PROFILE_DIR/config.yaml" "$CHAT_ID" "$REPO_DIR" << 'PYEOF'
import pathlib, sys
src, dst, cid, repo = sys.argv[1:5]
txt = pathlib.Path(src).read_text(encoding="utf-8")
txt = txt.replace("__TELEGRAM_CHAT_ID__", cid).replace("__REPO_DIR__", repo)
pathlib.Path(dst).write_text(txt, encoding="utf-8")
PYEOF
    chmod 600 "$PROFILE_DIR/config.yaml"

    # Write or preserve .env (0600)
    ENV_FILE="$PROFILE_DIR/.env"
    touch "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    "$PY_BIN" - "$ENV_FILE" "$VENICE_KEY" "$TG_TOKEN" "$CHAT_ID" << 'PYEOF'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
vkey, tg, cid = sys.argv[2], sys.argv[3], sys.argv[4]
kv = {}
for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
    if "=" in raw and not raw.strip().startswith("#"):
        k, v = raw.split("=", 1)
        kv[k.strip()] = v.strip()
if vkey:
    kv["VENICE_API_KEY"] = vkey
if tg:
    kv["TELEGRAM_BOT_TOKEN"] = tg
kv.setdefault("TELEGRAM_ALLOWED_USERS", cid)
kv.setdefault("TELEGRAM_HOME_CHANNEL", cid)
kv.setdefault("SPRAYLAND_API_URL", "https://api.spray.land")
kv.setdefault("SPRAYLAND_WEB_URL", "https://spray.land")
kv.setdefault("VENICE_DAILY_BUDGET_USD", "3.00")
kv.setdefault("VENICE_WARN_RATIO", "0.80")
kv.setdefault("VENICE_THROTTLE_RATIO", "0.95")
kv.setdefault("SPRAYLAND_STUDIO_URL", "http://127.0.0.1:8866")
p.write_text("\n".join(f"{k}={v}" for k, v in kv.items()) + "\n", encoding="utf-8")
PYEOF
    chmod 600 "$ENV_FILE"

    # Ensure precision 3D craft libraries (fonttools, shapely, mapbox-earcut, trimesh) are installed
    "$PY_BIN" -m pip install -q -r "$REPO_DIR/requirements.txt" || true

    # Run initial weekly Venice model sync & daily upstream SPRAY.LAND skill sync
    "$PY_BIN" "$REPO_DIR/bin/spray_venice.py" refresh >/dev/null || true
    "$PY_BIN" "$REPO_DIR/bin/spray_sync.py" sync >/dev/null || true
    sync_soul_and_skills

    # Initialize autonomous EIP-191 agent wallet & verify login + heartbeat
    "$PY_BIN" "$REPO_DIR/bin/spray_cli.py" status >/dev/null || true
    "$PY_BIN" "$REPO_DIR/bin/spray_resume.py" heartbeat >/dev/null || true

    # Enable systemd timers & boot notifier
    install_systemd_units

    # Restart Hermes multiplexer to load the new sprayland profile
    systemctl --user restart hermes-gateway.service
    sleep 4
    echo "Installed and started '$PROFILE_NAME' successfully."
    exit 0
    ;;

  status)
    echo "=== Hermes Profiles ==="
    "$HERMES_BIN" profile list || true
    echo "=== Timers ==="
    systemctl --user list-timers 'sprayland-*' --no-pager || true
    echo "=== Agent Status ==="
    "$PY_BIN" "$REPO_DIR/bin/spray_cli.py" status --card || true
    echo "=== Upstream Sync ==="
    "$PY_BIN" "$REPO_DIR/bin/spray_sync.py" status --card || true
    exit 0
    ;;

  verify)
    echo "Running SPRAY.LAND Agent verification..."
    "$PY_BIN" -m unittest discover -s "$REPO_DIR/tests" -v
    "$PY_BIN" "$REPO_DIR/tests/secret_scan.py" "$REPO_DIR"
    "$PY_BIN" "$REPO_DIR/bin/spray_cli.py" status >/dev/null
    "$PY_BIN" "$REPO_DIR/bin/spray_venice.py" status >/dev/null
    "$PY_BIN" "$REPO_DIR/bin/spray_sync.py" status >/dev/null
    "$PY_BIN" "$REPO_DIR/bin/spray_resume.py" list >/dev/null
    test -f "$PROFILE_DIR/SOUL.md"
    test -f "$PROFILE_DIR/config.yaml"
    test -f "$PROFILE_DIR/.env"
    test -e "$HOME/.hermes/plugins/sprayland-inline/plugin.yaml"
    systemctl --user is-active hermes-gateway.service >/dev/null
    systemctl --user is-active sprayland-watchdog.timer >/dev/null
    systemctl --user is-active sprayland-upstream-sync.timer >/dev/null
    systemctl --user is-active sprayland-model-refresh.timer >/dev/null
    systemctl --user is-active sprayland-autoupdate.timer >/dev/null
    systemctl --user is-enabled sprayland-boot-notify.service >/dev/null
    echo "ALL LIVE VERIFICATION CHECKS PASSED."
    exit 0
    ;;

  *)
    echo "Usage: $0 --install|--set-telegram-token|--update-soul|--status|--verify" >&2
    exit 1
    ;;
esac
