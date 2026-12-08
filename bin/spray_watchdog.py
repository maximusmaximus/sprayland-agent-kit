#!/usr/bin/env python3
"""
spray_watchdog.py — 5-Minute Always-Online Watchdog (Quiet Action-Only Policy).

Runs every 5 minutes via `sprayland-watchdog.timer`:
1. Refreshes offline-resume heartbeat (`offline_cursor.json`).
2. Checks `hermes-gateway.service` liveness (auto-restarts if down, alerts once).
3. Completes any deferred safe restart once active jobs finish.
4. Checks tracked dormant lands' 72h awakening timers: stays SILENT unless a land
   crosses under 18h or 6h remaining (sends 1 crisp alert with clickable link).
5. Checks pending owner signatures & proposals (alerts once per new ID).
6. Checks Venice M-tier ($3/day) budget (alerts once per day at 80% / 95% throttle).
7. Checks disk usage (warns >= 88%).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from spray_alerts import build_alerts_inline_rows, fetch_action_needed, format_alerts_card
from spray_confirm import get_state_dir
from spray_http import call_mcp_tool, get_owner_pairing, parcel_web_url
from spray_notify import send_telegram
from spray_resume import list_jobs, record_heartbeat, resume_from_offline
from spray_scout import hours_until_iso, load_watched_lands, save_watched_lands
from spray_target import resume_due_campaigns
from spray_venice import fetch_key_budget

COOLDOWN_S = 1800


def _state_path() -> Path:
    return get_state_dir() / "watchdog_state.json"


def _load_state() -> Dict[str, Any]:
    p = _state_path()
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {"alerts": {}, "seen_proposals": [], "seen_signatures": [], "budget_alert_day": ""}


def _save_state(st: Dict[str, Any]) -> None:
    _state_path().write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")


def _can_alert(st: Dict[str, Any], key: str, cooldown_s: int = COOLDOWN_S) -> bool:
    now = time.time()
    last = float(st.setdefault("alerts", {}).get(key, 0))
    if now - last >= cooldown_s:
        st["alerts"][key] = now
        return True
    return False


def check_gateway(st: Dict[str, Any]) -> Dict[str, Any]:
    if os.name == "nt":
        return {"ok": True, "skipped": "windows"}
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", "hermes-gateway.service"], capture_output=True, text=True, timeout=6)
        if r.stdout.strip() == "active":
            return {"ok": True, "active": True}
        subprocess.run(["systemctl", "--user", "restart", "hermes-gateway.service"], capture_output=True, timeout=20)
        time.sleep(3)
        r2 = subprocess.run(["systemctl", "--user", "is-active", "hermes-gateway.service"], capture_output=True, text=True, timeout=6)
        recovered = r2.stdout.strip() == "active"
        if _can_alert(st, "gateway_restart", 900):
            if recovered:
                send_telegram("🔄 SPRAY.LAND gateway restarted and recovered automatically.")
                resume_from_offline(boot=False, notify=False)
            else:
                send_telegram("❌ SPRAY.LAND gateway is down and needs attention on raspberrypi.")
        return {"ok": recovered, "restarted": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def check_deferred_restart() -> Dict[str, Any]:
    if os.name == "nt":
        return {"pending": False}
    pend = get_state_dir() / "restart_pending.json"
    if not pend.exists():
        return {"pending": False}
    if list_jobs().get("active_count", 0) > 0:
        return {"pending": True, "deferred": True}
    repo_root = Path(__file__).resolve().parent.parent
    sh = repo_root / "bin" / "spray_restart_safe.sh"
    if sh.exists():
        r = subprocess.run(["bash", str(sh), "--reason", "deferred-restart-complete"], capture_output=True, text=True, timeout=45)
        return {"pending": False, "executed": r.returncode == 0}
    return {"pending": False}


def check_dormant_timers() -> List[Dict[str, Any]]:
    watched = load_watched_lands()
    changed = False
    alerts: List[Dict[str, Any]] = []
    for pid, info in list(watched.items()):
        if str(info.get("status", "")).lower() != "dormant":
            continue
        # Refresh live telemetry quietly
        tel = call_mcp_tool("get_land_telemetry", {"parcelId": pid}, mode="agent")
        if tel.get("ok") and isinstance(tel.get("data"), dict):
            new_status = str(tel["data"].get("stewardStatus") or info.get("status") or "dormant").lower()
            new_exp = str(tel["data"].get("leaseExpiresAt") or info.get("leaseExpiresAt") or "")
            if new_status != info.get("status"):
                info["status"] = new_status
                changed = True
                if new_status == "awakened":
                    send_telegram(
                        f"✨ Land Awakened & Solidified: {info.get('name', pid)}\n🔗 {parcel_web_url(pid)}",
                        url_buttons=[("✨ Visit Solidified Land", parcel_web_url(pid))],
                    )
                    continue
            if new_exp and new_exp != info.get("leaseExpiresAt"):
                info["leaseExpiresAt"] = new_exp
                changed = True

        hrs = hours_until_iso(str(info.get("leaseExpiresAt") or ""))
        if hrs is None or hrs <= 0:
            continue
        url = info.get("url") or parcel_web_url(pid)
        if hrs <= 6.0 and not info.get("alerted6h"):
            info["alerted6h"] = True
            info["alerted18h"] = True
            changed = True
            send_telegram(
                f"🚨 Urgent: {info.get('name', pid)} expires in {hrs:.1f}h!\n"
                f"🔗 Open in AR to solidify: {url}",
                url_buttons=[("🏗️ Solidify Now", url)],
            )
            alerts.append({"parcelId": pid, "tier": "6h", "hours": hrs})
        elif hrs <= 18.0 and not info.get("alerted18h"):
            info["alerted18h"] = True
            changed = True
            send_telegram(
                f"⏳ Awakening Reminder: {info.get('name', pid)} has {hrs:.1f}h left before 72h expiry.\n"
                f"🔗 {url}",
                url_buttons=[("🗺️ Open Land", url)],
            )
            alerts.append({"parcelId": pid, "tier": "18h", "hours": hrs})

    if changed:
        save_watched_lands(watched)
    return alerts


def check_pending_governance(st: Dict[str, Any]) -> Dict[str, Any]:
    data = fetch_action_needed()
    seen_p = set(st.get("seen_proposals") or [])
    seen_s = set(st.get("seen_signatures") or [])

    new_prop_ids: set[str] = set()
    for item in data.get("proposals") or []:
        pid_id = str(item.get("id") or "")
        if pid_id and pid_id not in seen_p:
            seen_p.add(pid_id)
            new_prop_ids.add(pid_id)
    st["seen_proposals"] = sorted(seen_p)[-200:]

    new_sig_ids: set[str] = set()
    for item in data.get("signatures") or []:
        rid = str(item.get("requestId") or item.get("id") or "")
        if rid and rid not in seen_s:
            seen_s.add(rid)
            new_sig_ids.add(rid)
    st["seen_signatures"] = sorted(seen_s)[-200:]

    if new_prop_ids or new_sig_ids:
        card = format_alerts_card(
            data,
            only_proposal_ids=new_prop_ids if new_prop_ids else set(),
            only_sig_ids=new_sig_ids if new_sig_ids else set(),
        )
        rows = build_alerts_inline_rows(
            data,
            only_proposal_ids=new_prop_ids if new_prop_ids else set(),
            only_sig_ids=new_sig_ids if new_sig_ids else set(),
        )
        send_telegram(card, inline_rows=rows)

    return {"new_proposals": len(new_prop_ids), "new_signatures": len(new_sig_ids)}


def check_venice_budget(st: Dict[str, Any]) -> Dict[str, Any]:
    b = fetch_key_budget()
    if not b.get("ok"):
        return b
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    mode = b.get("budget_mode")
    if mode in ("ECONOMY", "THROTTLED"):
        tag = f"{today}:{mode}"
        if st.get("budget_alert_day") != tag:
            st["budget_alert_day"] = tag
            if mode == "THROTTLED":
                send_telegram(
                    f"⚠️ Venice Daily Budget Near Cap: ${b['remaining_usd']:.2f} / ${b['daily_cap_usd']:.2f} left today.\n"
                    "Heavy 3D generation is throttled to fast models until 00:00 UTC reset."
                )
            else:
                send_telegram(
                    f"💡 Venice Daily Budget 80%+ Used: ${b['remaining_usd']:.2f} / ${b['daily_cap_usd']:.2f} left today.\n"
                    "Routing background tasks to fast models automatically."
                )
    return b


def check_disk(st: Dict[str, Any]) -> Dict[str, Any]:
    usage = shutil.disk_usage(Path.home())
    pct = round((usage.used / max(usage.total, 1)) * 100.0, 1)
    if pct >= 88.0 and _can_alert(st, "disk_high", 21600):
        send_telegram(f"⚠️ Raspberry Pi disk usage is {pct}% — consider cleaning old preview PNGs.")
    return {"used_pct": pct}


def main() -> int:
    st = _load_state()
    record_heartbeat()
    out = {
        "ok": True,
        "gateway": check_gateway(st),
        "deferred_restart": check_deferred_restart(),
        "resumed_campaigns": resume_due_campaigns(notify=True),
        "dormant_alerts": check_dormant_timers(),
        "governance": check_pending_governance(st),
        "venice_budget": check_venice_budget(st),
        "disk": check_disk(st),
    }
    _save_state(st)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
