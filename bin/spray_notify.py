#!/usr/bin/env python3
"""
spray_notify.py — Zero-Chatter Telegram Kitchen Sink Dash, Photo Previews & Inline Buttons.

Handles:
- Persistent bottom Kitchen Sink reply keyboard (8 compact buttons)
- Contextual sub-menus (scout, solidify, models3d, activities, dao, venice, system)
- Working inline callback + URL button grids (`inline_keyboard`) directly on messages & photos
- Visual 3D preview photo uploads (sendPhoto multipart) with inline Approve/Reject buttons
- Cross-platform env loading (Raspberry Pi profile .env OR local .env / env vars)
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from spray_crypto import redact_secrets

DEFAULT_PROFILE_NAME = os.environ.get("SPRAYLAND_PROFILE_NAME", "sprayland")
DEFAULT_CHAT_ID = os.environ.get("SPRAYLAND_DEFAULT_CHAT_ID", "")


def profile_dir() -> Path:
    custom = os.environ.get("HERMES_PROFILE_DIR")
    if custom:
        return Path(custom).expanduser()
    return Path.home() / ".hermes" / "profiles" / DEFAULT_PROFILE_NAME


def _parse_env_file(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_profile_env() -> Dict[str, str]:
    """Load merged config from profile .env, local repo .env, and process environment."""
    merged: Dict[str, str] = {}
    repo_root = Path(__file__).resolve().parent.parent
    candidates = [
        repo_root / ".env",
        profile_dir() / ".env",
    ]
    explicit = os.environ.get("SPRAYLAND_ENV_FILE")
    if explicit:
        candidates.append(Path(explicit).expanduser())
    for p in candidates:
        merged.update(_parse_env_file(p))
    for k, v in os.environ.items():
        if k.startswith(("TELEGRAM_", "VENICE_", "SPRAYLAND_", "HERMES_")):
            merged[k] = v
    return merged


def _tg_creds() -> Tuple[str, str]:
    env = load_profile_env()
    token = (env.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (
        env.get("TELEGRAM_HOME_CHANNEL")
        or env.get("TELEGRAM_ALLOWED_USERS", "").split(",")[0]
        or DEFAULT_CHAT_ID
    ).strip()
    return token, chat_id


# ---------------------------------------------------------------------------
# Kitchen Sink & Contextual Reply Keyboard Presets (Clean Mobile 2-Column Grid)
# ---------------------------------------------------------------------------

KEYBOARD_PRESETS: Dict[str, Dict[str, Any]] = {
    "kitchen-sink": {
        "placeholder": "Tap a tool, /alerts, /target <city/area>, or paste GLP-...",
        "rows": [
            ["🗺️ Find Land", "🎯 Target City / Area"],
            ["🏗️ Solidify Land", "🧊 3D Models & Gen"],
            ["🏡 My Lands & Links", "🔔 Alerts & Proposals"],
            ["🤖 Models & Budget", "⚙️ Status, Sync & Pair"],
        ],
    },
    "scout": {
        "placeholder": "Pick a scouting action or send /target <city or neighborhood>...",
        "rows": [
            ["🎯 Target City / Area", "🌍 Scout SF Outward"],
            ["⏳ Expiring Dormant", "📍 My Pinned Zones"],
            ["🗺️ All Live Lands", "⬅️ Main Menu"],
        ],
    },
    "solidify": {
        "placeholder": "Pick a land solidification step...",
        "rows": [
            ["🏗️ Solidify Blueprint", "⏳ 72h Awakening Timers"],
            ["🎯 Create IRL Quest", "📱 Stage Mobile AR (GRF)"],
            ["🧊 Add 3D Model", "⬅️ Main Menu"],
        ],
    },
    "models3d": {
        "placeholder": "Search 6 repos or describe a custom 3D model...",
        "rows": [
            ["🔍 Search 6 Repos (14.7k)", "✨ Generate Custom 3D"],
            ["📦 Repo Sources", "🖼️ Pending Previews"],
            ["✅ Approve Placement", "⬅️ Main Menu"],
        ],
    },
    "activities": {
        "placeholder": "Build or inspect Activities, Triggers & Transports...",
        "rows": [
            ["🎮 7 Activity Templates", "⚡ Triggers & Links"],
            ["🚚 Cross-Land Transport", "📷 Physical Key Consensus"],
            ["🎯 Active Quests", "⬅️ Main Menu"],
        ],
    },
    "dao": {
        "placeholder": "Trigger notifications, inspect Proposals, Land DAOs & Deeds...",
        "rows": [
            ["🔔 Alerts & Proposals", "✍️ Pending Signatures"],
            ["🏛️ Land DAO Status", "💬 Land Chat"],
            ["🏷️ Deeds & Market", "⬅️ Main Menu"],
        ],
    },
    "venice": {
        "placeholder": "Inspect Venice M-tier ($3/day) models & budget...",
        "rows": [
            ["💰 Daily Budget ($3/day)", "🧠 Active Model Map"],
            ["🔄 Refresh Latest Models", "🧪 Smoke Test Venice"],
            ["⬅️ Main Menu"],
        ],
    },
    "system": {
        "placeholder": "Sync skills, pair owner GLP code, or restart safely...",
        "rows": [
            ["🩺 Full Status", "🔄 Sync spray.land Skills"],
            ["🔗 Pair Owner (GLP)", "♻️ Resume Offline Jobs"],
            ["🔁 Safe Restart", "⬅️ Main Menu"],
        ],
    },
    "approve-preview": {
        "placeholder": "Use the inline buttons above or type edits...",
        "rows": [
            ["✅ Approve & Place", "✏️ Edit Scale / Style"],
            ["🔄 Regenerate / Swap", "❌ Reject"],
            ["⬅️ Main Menu"],
        ],
    },
}


def build_reply_keyboard(preset: str) -> Dict[str, Any]:
    spec = KEYBOARD_PRESETS.get(preset, KEYBOARD_PRESETS["kitchen-sink"])
    return {
        "keyboard": [[{"text": label} for label in row] for row in spec["rows"]],
        "resize_keyboard": True,
        "is_persistent": True,
        "input_field_placeholder": spec.get("placeholder", ""),
    }


def build_inline_url_keyboard(links: List[Tuple[str, str]]) -> Optional[Dict[str, Any]]:
    """Build compact inline URL button rows (max 2 buttons per row)."""
    clean = [(lbl[:32], url) for lbl, url in links if lbl and url and url.startswith(("http://", "https://"))]
    if not clean:
        return None
    rows: List[List[Dict[str, str]]] = []
    for i in range(0, len(clean), 2):
        chunk = clean[i : i + 2]
        rows.append([{"text": lbl, "url": url} for lbl, url in chunk])
    return {"inline_keyboard": rows}


def build_inline_keyboard(rows: List[List[Dict[str, str]]]) -> Optional[Dict[str, Any]]:
    """Build a Telegram inline_keyboard supporting mixed callback_data & url buttons."""
    clean_rows: List[List[Dict[str, str]]] = []
    for row in rows:
        clean_row: List[Dict[str, str]] = []
        for btn in row:
            text = str(btn.get("text") or "").strip()[:36]
            if not text:
                continue
            if btn.get("url") and str(btn["url"]).startswith(("http://", "https://")):
                clean_row.append({"text": text, "url": str(btn["url"])})
            elif btn.get("callback_data"):
                cb = str(btn["callback_data"])[:64]
                clean_row.append({"text": text, "callback_data": cb})
        if clean_row:
            clean_rows.append(clean_row)
    return {"inline_keyboard": clean_rows} if clean_rows else None


def _tg_api_json(token: str, method: str, payload: Dict[str, Any], timeout: float = 20.0) -> Dict[str, Any]:
    if not token:
        return {"ok": False, "error": "TELEGRAM_BOT_TOKEN not configured."}
    url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        return {"ok": False, "http_status": e.code, "error": redact_secrets(raw[:300])}
    except Exception as e:
        return {"ok": False, "error": redact_secrets(str(e))}


def send_telegram(
    text: str,
    *,
    chat_id: Optional[str] = None,
    preset: Optional[str] = None,
    url_buttons: Optional[List[Tuple[str, str]]] = None,
    inline_rows: Optional[List[List[Dict[str, str]]]] = None,
    disable_preview: bool = True,
    silent: bool = False,
) -> Dict[str, Any]:
    token, default_cid = _tg_creds()
    cid = str(chat_id or default_cid).strip()
    if not token or not cid:
        return {"ok": False, "error": "Telegram credentials unavailable."}

    payload: Dict[str, Any] = {
        "chat_id": cid,
        "text": str(text)[:4090],
        "disable_web_page_preview": disable_preview,
        "disable_notification": silent,
    }
    if inline_rows:
        ik = build_inline_keyboard(inline_rows)
        if ik:
            payload["reply_markup"] = ik
    elif url_buttons:
        ik = build_inline_url_keyboard(url_buttons)
        if ik:
            payload["reply_markup"] = ik
    elif preset:
        payload["reply_markup"] = build_reply_keyboard(preset)

    return _tg_api_json(token, "sendMessage", payload)


def send_photo(
    photo_path: str | Path,
    caption: str = "",
    *,
    chat_id: Optional[str] = None,
    preset: Optional[str] = None,
    url_buttons: Optional[List[Tuple[str, str]]] = None,
    inline_rows: Optional[List[List[Dict[str, str]]]] = None,
) -> Dict[str, Any]:
    """Send a rendered 3D preview PNG directly into Telegram via multipart/form-data."""
    token, default_cid = _tg_creds()
    cid = str(chat_id or default_cid).strip()
    p = Path(photo_path)
    if not token or not cid:
        return {"ok": False, "error": "Telegram credentials unavailable."}
    if not p.exists():
        return {"ok": False, "error": f"Photo file not found: {p}"}

    boundary = f"----SprayBoundary{secrets.token_hex(8)}"
    fields: Dict[str, str] = {"chat_id": cid}
    if caption:
        fields["caption"] = caption[:1020]
    if inline_rows:
        ik = build_inline_keyboard(inline_rows)
        if ik:
            fields["reply_markup"] = json.dumps(ik)
    elif url_buttons:
        ik = build_inline_url_keyboard(url_buttons)
        if ik:
            fields["reply_markup"] = json.dumps(ik)
    elif preset:
        fields["reply_markup"] = json.dumps(build_reply_keyboard(preset))

    body = bytearray()
    for k, v in fields.items():
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        body.extend(v.encode("utf-8"))
        body.extend(b"\r\n")

    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(f'Content-Disposition: form-data; name="photo"; filename="{p.name}"\r\n'.encode("utf-8"))
    body.extend(f"Content-Type: {mime}\r\n\r\n".encode("utf-8"))
    body.extend(p.read_bytes())
    body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendPhoto",
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    last_err: Dict[str, Any] = {"ok": False, "error": "Photo upload failed."}
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=35.0) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            return {"ok": False, "http_status": e.code, "error": redact_secrets(raw[:300])}
        except Exception as e:
            last_err = {"ok": False, "error": redact_secrets(str(e))}
            if attempt == 0:
                import time as _time
                _time.sleep(1.5)
    return last_err


def pairing_instructions_text() -> str:
    return (
        "🔗 Connect Your SPRAY.LAND Account (Optional)\n"
        "1. Open https://spray.land and sign in.\n"
        "2. Tap Pairing -> AI Agent -> Copy Pairing Code.\n"
        "3. Paste your GLP-XXXX-XXXX-XXXX-XXXX code right here in chat.\n\n"
        "Once linked, all land claims, 3D models, and activities will post directly under your account. "
        "(Until then, I'm ready right now using my built-in agent slots!)"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND Telegram Notifier & Kitchen Sink Keyboard")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_btn = sub.add_parser("buttons", help="Send a text card with a Kitchen Sink / sub-menu keyboard")
    p_btn.add_argument("preset", choices=sorted(KEYBOARD_PRESETS.keys()))
    p_btn.add_argument("--text", default="SPRAY.LAND menu ready.")
    p_btn.add_argument("--chat-id", default=None)

    p_send = sub.add_parser("send", help="Send a concise plain-English Telegram message")
    p_send.add_argument("--text", required=True)
    p_send.add_argument("--chat-id", default=None)
    p_send.add_argument("--preset", default=None)
    p_send.add_argument("--url-btn", action="append", default=[], help="Format: Label|https://...")
    p_send.add_argument("--silent", action="store_true")

    p_pair = sub.add_parser("pair-prompt", help="Send the initial GLP account pairing prompt + Kitchen Sink")
    p_pair.add_argument("--chat-id", default=None)

    p_photo = sub.add_parser("photo", help="Send a rendered 3D model preview PNG to Telegram")
    p_photo.add_argument("--file", required=True)
    p_photo.add_argument("--caption", default="")
    p_photo.add_argument("--chat-id", default=None)
    p_photo.add_argument("--preset", default=None)
    p_photo.add_argument("--url-btn", action="append", default=[], help="Format: Label|https://...")

    args = parser.parse_args()
    if args.cmd == "buttons":
        text = args.text.replace("\\n", "\n")
        res = send_telegram(text, chat_id=args.chat_id, preset=args.preset)
    elif args.cmd == "pair-prompt":
        res = send_telegram(pairing_instructions_text(), chat_id=args.chat_id, preset="kitchen-sink")
    elif args.cmd == "send":
        text = args.text.replace("\\n", "\n")
        url_btns = [tuple(x.split("|", 1)) for x in args.url_btn if "|" in x]
        res = send_telegram(
            text,
            chat_id=args.chat_id,
            preset=args.preset,
            url_buttons=url_btns or None,
            silent=args.silent,
        )
    elif args.cmd == "photo":
        caption = args.caption.replace("\\n", "\n")
        url_btns = [tuple(x.split("|", 1)) for x in args.url_btn if "|" in x]
        res = send_photo(
            args.file,
            caption=caption,
            chat_id=args.chat_id,
            preset=args.preset,
            url_buttons=url_btns or None,
        )
    else:
        res = {"ok": False, "error": "Unknown command"}

    print(json.dumps({"ok": bool(res.get("ok")), "message_id": (res.get("result") or {}).get("message_id"), "error": res.get("error")}, indent=2))
    return 0 if res.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
