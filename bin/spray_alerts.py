#!/usr/bin/env python3
"""
spray_alerts.py — Actionable SPRAY.LAND Notifications & On-Demand Trigger Engine.

Powers BOTH:
1. Automatic watchdog alerts (`spray_watchdog.py`) when new pending proposals, pending
   signatures, or urgent 72h land timers arrive.
2. On-demand 1-tap notification triggers from Telegram (`🔔 Alerts & Proposals` Kitchen Sink
   button, `/alerts`, `/proposals`, and inline `🔄 Refresh Alerts` / `⏳ 72h Timers` buttons).

Every alert card includes working inline buttons to:
- Inspect any proposal in full (`get_proposal_status`: proposer, payload, destination URL)
- Open the exact Land directly on `https://spray.land/?land=<parcelId>` to Accept/Reject
- Preview proposed external URLs (e.g. SoundCloud / web links) before approving
- Re-trigger live notification sweeps on demand
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from spray_confirm import get_state_dir
from spray_http import call_mcp_tool, get_owner_pairing, parcel_web_url
from spray_notify import send_telegram
from spray_scout import hours_until_iso, load_watched_lands

_ACTION_LABELS: Dict[str, str] = {
    "update_land_volume": "Resize land height & area",
    "update_parcel": "Update land name & description",
    "update_land_parcel": "Update land name & description",
    "update_land": "Update land details",
    "rename_land": "Rename land",
    "erase_land": "Erase land",
    "transfer_deed": "Transfer land deed",
    "sell_deed": "List land deed for sale",
    "buy_deed": "Buy land deed",
    "cancel_deed_listing": "Cancel land deed listing",
    "activate_dao": "Start Land DAO",
    "vote_dao": "Vote in Land DAO",
    "create_art_quest": "Create IRL art quest",
    "publish_activity": "Publish interactive activity",
    "add_link": "Add link",
    "add_surface_link": "Add surface link",
    "load_3d_model_on_land": "Place 3D model",
    "put_sculpture_on_land": "Place 3D sculpture",
    "create_sculpture": "Place 3D model",
    "update_sculpture": "Replace 3D model",
    "update_land_sculpture": "Replace 3D model",
    "delete_sculpture": "Remove old 3D model",
    "delete_land_sculpture": "Remove old 3D model",
    "claim_land": "Claim land",
    "edit": "Land edit",
    "link": "New link",
    "sculpture": "3D artwork",
    "quest": "Art quest",
    "dao": "Land DAO",
}

_ROLE_LABELS: Dict[str, str] = {
    "ai_agent": "AI agent",
    "agent": "AI agent",
    "landholder": "Land owner",
    "owner": "Land owner",
    "user": "Member",
    "dao": "Land DAO",
}


def _humanize_inline_snake(text: str) -> str:
    """Turn embedded snake_case tokens like 'proximity_alert' into clean plain words."""
    def _repl(m: re.Match[str]) -> str:
        tok = m.group(0)
        low = tok.lower()
        if low in _ACTION_LABELS:
            return _ACTION_LABELS[low]
        return tok.replace("_", " ")

    return re.sub(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b", _repl, str(text or ""), flags=re.IGNORECASE)


def humanize_action(raw: Any) -> str:
    """Convert raw snake_case action/tool names into clean everyday English."""
    s = str(raw or "").strip()
    if not s:
        return "Action waiting for approval"
    low = s.lower()
    if low in _ACTION_LABELS:
        return _ACTION_LABELS[low]
    if "_" in s or "-" in s:
        cleaned = " ".join(s.replace("_", " ").replace("-", " ").split())
        return cleaned[:1].upper() + cleaned[1:]
    return s


def _humanize_role(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    if s in _ROLE_LABELS:
        return _ROLE_LABELS[s]
    return " ".join(s.replace("_", " ").replace("-", " ").split()).title()


def _resolve_land_name(
    parcel_id: str,
    item: Optional[Dict[str, Any]] = None,
    land_names: Optional[Dict[str, str]] = None,
) -> str:
    """Return a clean human-readable land name instead of raw GLAND-... codes."""
    if isinstance(item, dict):
        for k in ("landName", "parcelName", "customName", "parcelTitle"):
            val = str(item.get(k) or "").strip()
            if val and not val.upper().startswith("GLAND-"):
                return val
    pid = str(parcel_id or "").strip()
    if pid and land_names and pid in land_names:
        val = str(land_names[pid] or "").strip()
        if val and not val.upper().startswith("GLAND-"):
            return val
    return "your land" if pid else ""


def _build_land_name_map(
    proposals: List[Dict[str, Any]],
    signatures: List[Dict[str, Any]],
    *,
    mode: str,
    state_dir: Optional[Path] = None,
) -> Dict[str, str]:
    """Resolve friendly names for any lands referenced in pending alerts."""
    names: Dict[str, str] = {}
    watched = load_watched_lands(state_dir)
    for pid, info in watched.items():
        nm = str(info.get("name") or "").strip()
        if nm and not nm.upper().startswith("GLAND-"):
            names[pid] = nm

    needed: List[str] = []
    for item in list(signatures[:8]) + list(proposals[:8]):
        pid = str(item.get("parcelId") or "").strip()
        if pid and pid not in names and pid not in needed:
            needed.append(pid)

    if needed:
        ml = call_mcp_tool("list_my_lands", {}, mode=mode, state_dir=state_dir, timeout=10.0)
        if ml.get("ok") and isinstance(ml.get("data"), dict):
            for lnd in (ml["data"].get("lands") or ml["data"].get("parcels") or []):
                if not isinstance(lnd, dict):
                    continue
                lpid = str(lnd.get("parcelId") or "").strip()
                lnm = str(lnd.get("customName") or "").strip()
                if lpid and lnm and not lnm.upper().startswith("GLAND-"):
                    names[lpid] = lnm

    for pid in needed:
        if pid in names:
            continue
        gl = call_mcp_tool("get_land", {"parcelId": pid}, mode=mode, state_dir=state_dir, timeout=8.0)
        if gl.get("ok") and isinstance(gl.get("data"), dict):
            parcel_obj = gl["data"].get("parcel") if isinstance(gl["data"].get("parcel"), dict) else gl["data"]
            lnm = str((parcel_obj or {}).get("customName") or "").strip()
            if lnm and not lnm.upper().startswith("GLAND-"):
                names[pid] = lnm
    return names


def fetch_action_needed(
    *,
    mode: Optional[str] = None,
    limit: int = 12,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Fetch live pending proposals, pending signatures, and urgent watched dormant lands."""
    use_mode = mode or ("owner" if get_owner_pairing(state_dir) else "agent")
    proposals: List[Dict[str, Any]] = []
    signatures: List[Dict[str, Any]] = []
    urgent_lands: List[Dict[str, Any]] = []

    pr = call_mcp_tool("list_proposals", {"status": "pending", "limit": int(limit)}, mode=use_mode, state_dir=state_dir)
    if pr.get("ok") and isinstance(pr.get("data"), dict):
        proposals = [p for p in (pr["data"].get("proposals") or []) if isinstance(p, dict)]

    ps = call_mcp_tool("list_pending_signatures", {}, mode=use_mode, state_dir=state_dir)
    if ps.get("ok") and isinstance(ps.get("data"), dict):
        raw_sigs = ps["data"].get("requests") or ps["data"].get("pending") or []
        signatures = [s for s in raw_sigs if isinstance(s, dict)]

    land_names = _build_land_name_map(proposals, signatures, mode=use_mode, state_dir=state_dir)

    watched = load_watched_lands(state_dir)
    for pid, info in watched.items():
        if str(info.get("status", "")).lower() != "dormant":
            continue
        hrs = hours_until_iso(str(info.get("leaseExpiresAt") or ""))
        if hrs is not None and hrs > 0:
            urgent_lands.append(
                {
                    "parcelId": pid,
                    "name": _resolve_land_name(pid, {"customName": info.get("name")}, land_names),
                    "hoursRemaining": hrs,
                    "url": info.get("url") or parcel_web_url(pid),
                }
            )
    urgent_lands.sort(key=lambda x: float(x["hoursRemaining"]))

    return {
        "ok": True,
        "mode": use_mode,
        "proposals": proposals,
        "signatures": signatures,
        "land_names": land_names,
        "urgent_lands": urgent_lands,
        "total_actions": len(proposals) + len(signatures),
    }


def format_alerts_card(
    data: Dict[str, Any],
    *,
    only_proposal_ids: Optional[set[str]] = None,
    only_sig_ids: Optional[set[str]] = None,
    title: str = "🏛️ Action Needed on SPRAY.LAND",
) -> str:
    proposals = data.get("proposals") or []
    signatures = data.get("signatures") or []
    urgent = data.get("urgent_lands") or []
    land_names = data.get("land_names") if isinstance(data.get("land_names"), dict) else {}

    if only_proposal_ids is not None:
        proposals = [p for p in proposals if str(p.get("id") or "") in only_proposal_ids]
    if only_sig_ids is not None:
        signatures = [s for s in signatures if str(s.get("requestId") or s.get("id") or "") in only_sig_ids]

    if not proposals and not signatures:
        lines = [
            "✅ All Caught Up on SPRAY.LAND",
            "• Nothing waiting for your approval or signature right now.",
        ]
        if urgent:
            lines.append("")
            lines.append(f"⏳ Lands Waiting to Awaken ({len(urgent)}):")
            for u in urgent[:3]:
                lines.append(f"• {u['name']} ({u['hoursRemaining']:.1f}h left) — {u['url']}")
        return "\n".join(lines)

    lines = [title]
    if signatures:
        lines.append(f"\n✍️ Waiting for Your Signature ({len(signatures)}):")
        grouped_sigs: List[Tuple[str, str, int]] = []
        sig_index: Dict[Tuple[str, str], int] = {}
        for s in signatures:
            act = _humanize_inline_snake(humanize_action(s.get("summaryTitle") or s.get("summary") or s.get("action") or "Signature needed"))
            pid = str(s.get("parcelId") or "").strip()
            land_lbl = _resolve_land_name(pid, s, land_names)
            gkey = (act, land_lbl)
            if gkey in sig_index:
                idx = sig_index[gkey]
                oa, ol, oc = grouped_sigs[idx]
                grouped_sigs[idx] = (oa, ol, oc + 1)
            else:
                sig_index[gkey] = len(grouped_sigs)
                grouped_sigs.append((act, land_lbl, 1))
        for i, (act, land_lbl, cnt) in enumerate(grouped_sigs[:5], 1):
            loc = f" — {land_lbl}" if land_lbl else ""
            dup = f" (×{cnt})" if cnt > 1 else ""
            lines.append(f"{i}. {act}{dup}{loc}")
        shown_total = sum(c for _a, _l, c in grouped_sigs[:5])
        if len(signatures) > shown_total:
            lines.append(f"...and {len(signatures) - shown_total} more waiting on SPRAY.LAND.")

    if proposals:
        lines.append(f"\n📋 Proposals to Review ({len(proposals)}):")
        for i, p in enumerate(proposals[:6], 1):
            parcel_id = str(p.get("parcelId") or "").strip()
            land_lbl = _resolve_land_name(parcel_id, p, land_names)
            ptitle = _humanize_inline_snake(str(p.get("title") or p.get("summary") or "Land proposal").strip())[:72]
            proposer = str(p.get("proposerName") or "").strip()
            meta_parts: List[str] = []
            if land_lbl:
                meta_parts.append(land_lbl)
            if proposer:
                meta_parts.append(f"from {proposer}")
            meta = f" ({' · '.join(meta_parts)})" if meta_parts else ""
            lines.append(f"{i}. {ptitle}{meta}")
        if len(proposals) > 6:
            lines.append(f"...and {len(proposals) - 6} more proposals.")

    if urgent:
        lines.append(f"\n⏳ Lands Waiting to Awaken ({len(urgent)}):")
        for u in urgent[:2]:
            lines.append(f"• {u['name']} ({u['hoursRemaining']:.1f}h left)")

    if proposals and signatures:
        lines.append("\nTap a button below to view details or open SPRAY.LAND to sign and approve.")
    elif proposals:
        lines.append("\nTap any item below for full details or to accept or decline on SPRAY.LAND.")
    else:
        lines.append("\nTap any land below to open SPRAY.LAND and sign or cancel.")
    return "\n".join(lines)


def build_alerts_inline_rows(
    data: Dict[str, Any],
    *,
    only_proposal_ids: Optional[set[str]] = None,
    only_sig_ids: Optional[set[str]] = None,
) -> List[List[Dict[str, str]]]:
    """Build clean user-friendly inline buttons right under every Action Needed notification card."""
    proposals = data.get("proposals") or []
    signatures = data.get("signatures") or []
    land_names = data.get("land_names") if isinstance(data.get("land_names"), dict) else {}
    if only_proposal_ids is not None:
        proposals = [p for p in proposals if str(p.get("id") or "") in only_proposal_ids]
    if only_sig_ids is not None:
        signatures = [s for s in signatures if str(s.get("requestId") or s.get("id") or "") in only_sig_ids]

    rows: List[List[Dict[str, str]]] = []
    # Per-proposal row: [ 🔍 #1 Short Title ] [ 🏛️ Review Land ]
    for i, p in enumerate(proposals[:5], 1):
        prop_id = str(p.get("id") or "").strip()
        parcel_id = str(p.get("parcelId") or "").strip()
        short_title = str(p.get("title") or f"Proposal #{i}").replace("Add Link: ", "").strip()[:16]
        land_lbl = _resolve_land_name(parcel_id, p, land_names)
        review_lbl = f"🏛️ {land_lbl[:14]}" if land_lbl and land_lbl != "your land" else "🏛️ Review"
        row: List[Dict[str, str]] = []
        if prop_id:
            row.append({"text": f"🔍 #{i} {short_title}", "callback_data": f"spl:pinsp:{prop_id}"})
        if parcel_id:
            row.append({"text": review_lbl, "url": parcel_web_url(parcel_id)})
        if row:
            rows.append(row)

    # Clickable Review/Sign buttons for pending signatures (2 per row, deduplicated by land)
    if signatures:
        sig_btns: List[Dict[str, str]] = []
        seen_pids: set[str] = set()
        for i, s in enumerate(signatures[:5], 1):
            pid = str(s.get("parcelId") or "").strip()
            if pid and pid in seen_pids:
                continue
            if pid:
                seen_pids.add(pid)
            land_lbl = _resolve_land_name(pid, s, land_names)
            btn_lbl = f"✍️ #{i} {land_lbl[:15]}" if land_lbl and land_lbl != "your land" else f"✍️ Sign #{i}"
            url = parcel_web_url(pid) if pid else "https://spray.land"
            sig_btns.append({"text": btn_lbl, "url": url})
        for j in range(0, len(sig_btns), 2):
            rows.append(sig_btns[j : j + 2])

    # Bottom trigger & refresh controls
    rows.append([
        {"text": "🔄 Refresh Alerts", "callback_data": "spl:alerts:all"},
        {"text": "⏳ Awakening Timers", "callback_data": "spl:alerts:timers"},
    ])
    return rows


def inspect_proposal_detail(
    proposal_id: str,
    *,
    mode: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Fetch full details for a single proposal and format a clean plain-English Telegram card + buttons."""
    use_mode = mode or ("owner" if get_owner_pairing(state_dir) else "agent")
    res = call_mcp_tool("get_proposal_status", {"proposalId": proposal_id.strip()}, mode=use_mode, state_dir=state_dir)
    if not res.get("ok"):
        return res

    raw = res.get("data") if isinstance(res.get("data"), dict) else {}
    p = raw.get("proposal") or raw
    parcel_id = str(p.get("parcelId") or "").strip()
    qtype = humanize_action(p.get("queueType") or "edit")
    status = str(p.get("status") or "pending").strip().capitalize()
    title = _humanize_inline_snake(str(p.get("title") or "Proposal").strip())
    summary = _humanize_inline_snake(str(p.get("summary") or "").strip())
    proposer = str(p.get("proposerName") or "A member").strip()
    role = _humanize_role(p.get("proposerRole") or "")
    gov_mode = _humanize_role(p.get("governanceMode") or "landholder")
    payload = p.get("payload") if isinstance(p.get("payload"), dict) else {}

    land_names = _build_land_name_map([p], [], mode=use_mode, state_dir=state_dir) if parcel_id else {}
    land_lbl = _resolve_land_name(parcel_id, p, land_names) or "Your Land"

    target_url = ""
    link_input = payload.get("linkInput") if isinstance(payload.get("linkInput"), dict) else {}
    if link_input:
        target_url = str(link_input.get("targetUrl") or link_input.get("fullResUrl") or "").strip()
    elif payload.get("targetUrl"):
        target_url = str(payload.get("targetUrl")).strip()

    land_url = parcel_web_url(parcel_id) if parcel_id else "https://spray.land"
    lines = [
        f"🔍 {qtype} — {status}",
        f"• Title: {title}",
        f"• Land: {land_lbl}",
        f"• From: {proposer}" + (f" ({role})" if role else ""),
        f"• Approvals: {p.get('acceptCount', 0)} of {p.get('requiredApprovals', 1)} ({gov_mode})",
    ]
    if summary:
        lines.append(f"• Note: {summary[:160]}")
    if target_url:
        lines.append(f"• Proposed Link: {target_url}")
    lines.append("")
    lines.append("Tap below to open this land on SPRAY.LAND and accept or decline.")

    rows: List[List[Dict[str, str]]] = []
    row1: List[Dict[str, str]] = [{"text": "🏛️ Accept / Reject on SPRAY.LAND", "url": land_url}]
    rows.append(row1)
    row2: List[Dict[str, str]] = []
    if target_url.startswith(("http://", "https://")):
        row2.append({"text": "🔗 Preview Proposed Link", "url": target_url})
    row2.append({"text": "⬅️ Back to All Alerts", "callback_data": "spl:alerts:all"})
    rows.append(row2)

    return {
        "ok": True,
        "proposalId": proposal_id,
        "parcelId": parcel_id,
        "landUrl": land_url,
        "targetUrl": target_url,
        "proposal": p,
        "card": "\n".join(lines),
        "inline_rows": rows,
    }


def format_timers_card_and_rows(state_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Check live 72h awakening timers on watched lands and return actionable card + buttons."""
    watched = load_watched_lands(state_dir)
    items: List[Dict[str, Any]] = []
    for pid, info in watched.items():
        if str(info.get("status", "")).lower() != "dormant":
            continue
        hrs = hours_until_iso(str(info.get("leaseExpiresAt") or ""))
        items.append(
            {
                "parcelId": pid,
                "name": info.get("name", pid),
                "hoursRemaining": hrs,
                "url": info.get("url") or parcel_web_url(pid),
            }
        )
    items.sort(key=lambda x: float(x["hoursRemaining"]) if x["hoursRemaining"] is not None else 9999.0)

    if not items:
        return {
            "ok": True,
            "count": 0,
            "card": "⏳ No dormant 72h awakening timers active right now.\nTap 🗺️ Find Land or 🎯 Target City / Area to claim new land!",
            "inline_rows": [
                [
                    {"text": "🎯 Target City / Area", "callback_data": "spl:tprompt"},
                    {"text": "🔄 Refresh Alerts", "callback_data": "spl:alerts:all"},
                ]
            ],
        }

    lines = [f"⏳ 72h Land Awakening Timers ({len(items)} dormant):"]
    rows: List[List[Dict[str, str]]] = []
    for it in items[:5]:
        hrs = it["hoursRemaining"]
        t_str = f"{hrs:.1f}h left" if isinstance(hrs, (int, float)) else "timer active"
        lines.append(f"• {it['name']} — {t_str}\n  🔗 {it['url']}")
        short = str(it["name"])[:16]
        rows.append([
            {"text": f"🔗 {short}", "url": it["url"]},
            {"text": f"🏗️ Solidify {short}", "callback_data": f"spl:solidify:{it['parcelId']}"},
        ])
    rows.append([{"text": "🔄 Refresh Alerts", "callback_data": "spl:alerts:all"}])
    return {"ok": True, "count": len(items), "card": "\n".join(lines), "inline_rows": rows}


def trigger_alerts_notification(
    *,
    chat_id: Optional[str] = None,
    mode: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    data = fetch_action_needed(mode=mode, state_dir=state_dir)
    card = format_alerts_card(data)
    rows = build_alerts_inline_rows(data)
    tg = send_telegram(card, chat_id=chat_id, inline_rows=rows)
    return {"ok": bool(tg.get("ok")), "data": data, "card": card, "message_id": (tg.get("result") or {}).get("message_id")}


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND Actionable Notifications & Proposal Inspector")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ch = sub.add_parser("check", help="Check live pending proposals, signatures & 72h timers")
    p_ch.add_argument("--notify", action="store_true", help="Send actionable card with inline buttons to Telegram")
    p_ch.add_argument("--card", action="store_true")

    p_in = sub.add_parser("inspect", help="Inspect a single proposal in detail")
    p_in.add_argument("--proposal", required=True)
    p_in.add_argument("--notify", action="store_true")
    p_in.add_argument("--card", action="store_true")

    p_tm = sub.add_parser("timers", help="Check 72h awakening timers")
    p_tm.add_argument("--notify", action="store_true")
    p_tm.add_argument("--card", action="store_true")

    args = parser.parse_args()
    if args.cmd == "check":
        if args.notify:
            res = trigger_alerts_notification()
            print(res["card"] if args.card else json.dumps(res, indent=2))
            return 0 if res.get("ok") else 2
        data = fetch_action_needed()
        print(format_alerts_card(data) if args.card else json.dumps(data, indent=2))
        return 0

    if args.cmd == "inspect":
        res = inspect_proposal_detail(args.proposal)
        if args.notify and res.get("ok"):
            send_telegram(res["card"], inline_rows=res["inline_rows"])
        print(res["card"] if (args.card and res.get("card")) else json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2

    if args.cmd == "timers":
        res = format_timers_card_and_rows()
        if args.notify:
            send_telegram(res["card"], inline_rows=res["inline_rows"])
        print(res["card"] if args.card else json.dumps(res, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
