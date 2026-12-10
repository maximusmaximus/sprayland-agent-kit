#!/usr/bin/env python3
"""
spray_cli.py — Unified Full-Function SPRAY.LAND CLI (All 56 MCP Tools + Hybrid Dual-Mode).

Provides fast, single-command `--card` views for Telegram mobile UX (zero chatter) PLUS
a universal `mcp-call <tool> --args-json '<json>'` escape hatch so all 56+ SPRAY.LAND
tools (including future tools discovered by daily upstream sync) work out of the box.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from spray_confirm import get_state_dir, mint_token, verify_and_consume
from spray_crypto import load_or_create_agent_wallet, mask_token
from spray_http import (
    authenticate_agent,
    call_mcp_tool,
    clear_owner_pairing,
    connect_owner_pairing,
    get_owner_pairing,
    list_mcp_tools,
    maps_url,
    parcel_web_url,
)
from spray_scout import hours_until_iso, load_watched_lands, track_land
from spray_venice import fetch_key_budget, load_routing

GATED_DESTRUCTIVE_TOOLS = {
    "erase_land",
    "delete_land_sculpture",
    "transfer_land_deed",
    "list_land_for_sale",
    "buy_land_deed",
    "activate_land_dao",
    "vote_dao_proposal",
    "respond_to_proposal",
    "execute_transport",
    "sign_and_execute_pending",
}


def cmd_status(card: bool = False) -> Dict[str, Any]:
    sdir = get_state_dir()
    wallet = load_or_create_agent_wallet(sdir)
    pairing = get_owner_pairing(sdir)
    routing = load_routing(sdir)
    budget = fetch_key_budget()

    agent_info: Dict[str, Any] = {}
    auth_ok = False
    try:
        auth = authenticate_agent(state_dir=sdir)
        auth_ok = True
        prof = call_mcp_tool("agent_profile", {}, mode="agent", state_dir=sdir)
        if prof.get("ok") and isinstance(prof.get("data"), dict):
            agent_info = prof["data"].get("agent") or prof["data"]
        else:
            agent_info = auth.get("agent") or {}
    except Exception as e:
        agent_info = {"error": str(e)}

    watched = load_watched_lands(sdir)
    out = {
        "ok": True,
        "auth_ok": auth_ok,
        "agent_wallet": wallet["address"],
        "agent_profile": agent_info,
        "owner_paired": bool(pairing),
        "owner_pairing_masked": mask_token(pairing["pairingCode"], 4) if pairing else None,
        "watched_lands_count": len(watched),
        "venice_budget": budget,
        "active_main_model": (routing.get("roles") or {}).get("main_loop", {}).get("model", ""),
        "active_architect_model": (routing.get("roles") or {}).get("architect_3d", {}).get("model", ""),
    }

    if card:
        slots = (
            f"{agent_info.get('availableSlots', '?')}/{agent_info.get('maxSlots', '?')} free"
            if isinstance(agent_info, dict) and "maxSlots" in agent_info
            else "ready"
        )
        owner_str = f"Linked ({out['owner_pairing_masked']})" if pairing else "Not linked (optional GLP-...)"
        bud_str = (
            f"${budget['remaining_usd']:.2f} / ${budget['daily_cap_usd']:.2f} left today ({budget['budget_mode']})"
            if budget.get("ok")
            else "Key check unavailable"
        )
        out["card"] = (
            "⚙️ SPRAY.LAND Status\n"
            f"• Agent Connection: {'Online' if auth_ok else 'Offline'}\n"
            f"• Open Claim Slots: {slots} · Tracked Lands: {len(watched)}\n"
            f"• Account Link: {owner_str}\n"
            f"• Daily AI Budget: {bud_str}"
        )
    return out


def cmd_my_lands(mode: str = "hybrid", card: bool = False) -> Dict[str, Any]:
    sdir = get_state_dir()
    lands: List[Dict[str, Any]] = []
    seen = set()

    modes_to_check = ["agent"]
    if get_owner_pairing(sdir) and mode in ("hybrid", "owner"):
        modes_to_check = ["owner", "agent"] if mode == "hybrid" else ["owner"]

    for m in modes_to_check:
        res = call_mcp_tool("list_my_lands", {}, mode=m, state_dir=sdir)
        if res.get("ok") and isinstance(res.get("data"), dict):
            raw = res["data"].get("lands") or res["data"].get("parcels") or []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("parcelId") or "")
                if pid and pid not in seen:
                    seen.add(pid)
                    item["_sourceMode"] = m
                    item["spraylandUrl"] = parcel_web_url(pid)
                    lands.append(item)
                    if str(item.get("stewardStatus", "")).lower() == "dormant":
                        track_land(
                            pid,
                            name=str(item.get("customName") or pid),
                            lat=item.get("centerLat"),
                            lng=item.get("centerLng"),
                            status="dormant",
                            lease_expires_at=str(item.get("leaseExpiresAt") or ""),
                            state_dir=sdir,
                        )

    out: Dict[str, Any] = {"ok": True, "count": len(lands), "lands": lands}
    if card:
        if not lands:
            out["card"] = "🏡 You don't have any claimed lands yet.\nTap 🗺️ Find Land to scout open spots & claim one!"
        else:
            lines = [f"🏡 My SPRAY.LAND Parcels ({len(lands)})"]
            for i, item in enumerate(lands[:10], 1):
                pid = item.get("parcelId")
                name = item.get("customName") or pid
                st = str(item.get("stewardStatus") or "active")
                hrs = hours_until_iso(str(item.get("leaseExpiresAt") or ""))
                t_str = f" · {hrs:.1f}h left" if (st == "dormant" and hrs is not None) else ""
                sc = item.get("sculptureCount", 0)
                tag = "Owner" if item.get("_sourceMode") == "owner" else "Agent"
                lines.append(f"{i}. {name} [{tag} · {st}{t_str} · {sc} models]\n   🔗 {parcel_web_url(pid)}")
            out["card"] = "\n".join(lines)
    return out


def cmd_inspect_land(parcel_id: str, mode: str = "hybrid", card: bool = False) -> Dict[str, Any]:
    sdir = get_state_dir()
    land_r = call_mcp_tool("get_land", {"parcelId": parcel_id}, mode=mode, state_dir=sdir)
    if not land_r.get("ok"):
        return land_r
    tel_r = call_mcp_tool("get_land_telemetry", {"parcelId": parcel_id}, mode=mode, state_dir=sdir)
    dao_r = call_mcp_tool("get_land_dao", {"parcelId": parcel_id}, mode=mode, state_dir=sdir)

    ldata = land_r.get("data") if isinstance(land_r.get("data"), dict) else {}
    parcel = ldata.get("parcel") or ldata.get("land") or ldata
    sculptures = ldata.get("sculptures") or []
    tdata = tel_r.get("data") if isinstance(tel_r.get("data"), dict) else {}
    ddata = dao_r.get("data") if isinstance(dao_r.get("data"), dict) else {}

    url = parcel_web_url(parcel_id)
    lat, lng = parcel.get("centerLat"), parcel.get("centerLng")
    m_url = maps_url(float(lat), float(lng)) if (lat is not None and lng is not None) else ""
    out: Dict[str, Any] = {
        "ok": True,
        "parcelId": parcel_id,
        "spraylandUrl": url,
        "mapsUrl": m_url,
        "parcel": parcel,
        "telemetry": tdata,
        "dao": ddata,
        "sculptures": sculptures,
    }
    if card:
        hrs = hours_until_iso(str(tdata.get("leaseExpiresAt") or parcel.get("leaseExpiresAt") or ""))
        timer = f" · {hrs:.1f}h to awaken" if hrs is not None else ""
        lines = [
            f"📍 {parcel.get('customName') or parcel_id}",
            f"🔗 {url}",
        ]
        if m_url:
            lines.append(f"🧭 Maps: {m_url}")
        lines.append(
            f"• Status: {tdata.get('stewardStatus') or parcel.get('stewardStatus') or 'active'}{timer} · Sculptures: {len(sculptures)}"
        )
        if ddata.get("active") or ddata.get("dao"):
            lines.append(f"• Land DAO: Active ({ddata.get('quorum', 'multisig')})")
        if sculptures:
            lines.append("• Placed 3D Models / Art:")
            for s in sculptures[:5]:
                lines.append(f"  - {s.get('title') or '3D Artwork'}")
        out["card"] = "\n".join(lines)
    return out


def cmd_templates(card: bool = False) -> Dict[str, Any]:
    res = call_mcp_tool("list_activity_templates", {}, mode="agent")
    if not res.get("ok"):
        return res
    templates = res["data"].get("templates") if isinstance(res.get("data"), dict) else res.get("data")
    templates = templates or []
    out: Dict[str, Any] = {"ok": True, "count": len(templates), "templates": templates}
    if card:
        lines = [f"🎮 Playable SPRAY.LAND Activities ({len(templates)}):"]
        for i, t in enumerate(templates, 1):
            lines.append(f"{i}. {t.get('title')} ({str(t.get('difficulty', 'simple')).capitalize()})")
            lines.append(f"   {str(t.get('description', ''))[:105]}")
        out["card"] = "\n".join(lines)
    return out


def cmd_proposals(parcel_id: Optional[str] = None, mode: str = "hybrid", card: bool = False) -> Dict[str, Any]:
    args: Dict[str, Any] = {"status": "pending", "limit": 15}
    if parcel_id:
        args["parcelId"] = parcel_id
    res = call_mcp_tool("list_proposals", args, mode=mode)
    if not res.get("ok"):
        return res
    props = res["data"].get("proposals") if isinstance(res.get("data"), dict) else []
    props = props or []
    out: Dict[str, Any] = {"ok": True, "count": len(props), "proposals": props}
    if card:
        from spray_alerts import format_alerts_card

        out["card"] = format_alerts_card({"proposals": props, "signatures": [], "urgent_lands": []})
    return out


def cmd_pending_sigs(mode: str = "hybrid", card: bool = False) -> Dict[str, Any]:
    res = call_mcp_tool("list_pending_signatures", {}, mode=mode)
    if not res.get("ok"):
        return res
    reqs = res["data"].get("requests") or res["data"].get("pending") if isinstance(res.get("data"), dict) else []
    reqs = reqs or []
    out: Dict[str, Any] = {"ok": True, "count": len(reqs), "requests": reqs}
    if card:
        from spray_alerts import _build_land_name_map, format_alerts_card

        names = _build_land_name_map([], reqs, mode=mode)
        out["card"] = format_alerts_card({"proposals": [], "signatures": reqs, "land_names": names, "urgent_lands": []})
    return out


def cmd_mcp_call(
    tool_name: str,
    args_json: str,
    *,
    mode: str = "hybrid",
    dry_run: bool = False,
    confirm_token: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        parsed_args = json.loads(args_json) if args_json.strip() else {}
    except Exception as e:
        return {"ok": False, "error": f"Invalid --args-json: {e}"}

    if tool_name in ("load_3d_model_on_land", "put_sculpture_on_land") or (
        tool_name == "batch_build_land" and bool(parsed_args.get("items"))
    ):
        from spray_models3d import is_human_inline_authorized, is_telegram_preview_gated

        if is_telegram_preview_gated(None) and not is_human_inline_authorized():
            return {
                "ok": False,
                "tool": tool_name,
                "blocked": "preview_review_required",
                "error": (
                    "Blocked: direct 3D model placement via mcp-call is disabled when Telegram visual review is active. "
                    "Send the preview photo first using spray_models3d.py (WITHOUT --no-tg) or spray_batch.py create "
                    "(WITHOUT --no-tg), confirm telegram_sent=true, and let the user tap Approve beneath the photo."
                ),
            }

    if tool_name in GATED_DESTRUCTIVE_TOOLS:
        target = str(parsed_args.get("parcelId") or parsed_args.get("sculptureId") or parsed_args.get("listingId") or tool_name)
        if dry_run or not confirm_token:
            from spray_alerts import humanize_action

            tok = mint_token(f"mcp:{tool_name}", target, parsed_args)
            return {
                "ok": True,
                "dry_run": True,
                "tool": tool_name,
                "target": target,
                "confirm_token": tok["token"],
                "card": (
                    f"⚠️ Confirmation Needed — {humanize_action(tool_name)}\n"
                    "Please confirm before I run this action."
                ),
            }
        ok, reason, _ = verify_and_consume(confirm_token, f"mcp:{tool_name}", target, parsed_args)
        if not ok:
            return {"ok": False, "error": reason}

    from spray_validate import submit_mcp_with_self_heal

    return submit_mcp_with_self_heal(tool_name, parsed_args, mode=mode)


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND Unified CLI (All 56 MCP Tools & Hybrid Dual-Mode)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="Overall agent, wallet, pairing & Venice status")
    p_st.add_argument("--card", action="store_true")

    p_ml = sub.add_parser("my-lands", help="List owned agent & paired owner lands with links")
    p_ml.add_argument("--mode", default="hybrid", choices=["agent", "owner", "hybrid"])
    p_ml.add_argument("--card", action="store_true")

    p_in = sub.add_parser("inspect-land", help="Inspect a parcel's details, telemetry, DAO & models")
    p_in.add_argument("--parcel", required=True)
    p_in.add_argument("--mode", default="hybrid", choices=["agent", "owner", "hybrid"])
    p_in.add_argument("--card", action="store_true")

    p_tp = sub.add_parser("templates", help="List all 7 playable Activity templates")
    p_tp.add_argument("--card", action="store_true")

    p_pr = sub.add_parser("proposals", help="List pending proposals")
    p_pr.add_argument("--parcel", default=None)
    p_pr.add_argument("--mode", default="hybrid", choices=["agent", "owner", "hybrid"])
    p_pr.add_argument("--card", action="store_true")

    p_ps = sub.add_parser("pending-sigs", help="List pending signature requests")
    p_ps.add_argument("--mode", default="hybrid", choices=["agent", "owner", "hybrid"])
    p_ps.add_argument("--card", action="store_true")

    p_pair = sub.add_parser("pair-owner", help="Link your personal GLP-... owner pairing code")
    p_pair.add_argument("--code", required=True)
    p_pair.add_argument("--label", default="Owner")

    sub.add_parser("unpair-owner", help="Remove stored GLP-... owner pairing code")

    sub.add_parser("list-tools", help="List live MCP tools advertised by https://api.spray.land/api/mcp")

    p_mc = sub.add_parser("mcp-call", help="Invoke any of SPRAY.LAND's 60+ MCP tools directly")
    p_mc.add_argument("tool")
    p_mc.add_argument("--args-json", default="{}")
    p_mc.add_argument("--mode", default="hybrid", choices=["agent", "owner", "hybrid", "none"])
    p_mc.add_argument("--dry-run", action="store_true")
    p_mc.add_argument("--confirm", default=None)

    args = parser.parse_args()
    if args.cmd == "status":
        res = cmd_status(card=args.card)
    elif args.cmd == "my-lands":
        res = cmd_my_lands(mode=args.mode, card=args.card)
    elif args.cmd == "inspect-land":
        res = cmd_inspect_land(args.parcel, mode=args.mode, card=args.card)
    elif args.cmd == "templates":
        res = cmd_templates(card=args.card)
    elif args.cmd == "proposals":
        res = cmd_proposals(args.parcel, mode=args.mode, card=args.card)
    elif args.cmd == "pending-sigs":
        res = cmd_pending_sigs(mode=args.mode, card=args.card)
    elif args.cmd == "pair-owner":
        res = connect_owner_pairing(args.code)
        if res.get("ok"):
            uname = f" (@{res['username']})" if res.get("username") else ""
            res["card"] = (
                f"✅ Connected to your SPRAY.LAND account{uname} ({res['maskedCode']})!\n"
                "New claims, 3D models, and Activities will now post under your user account."
            )
    elif args.cmd == "unpair-owner":
        res = clear_owner_pairing()
    elif args.cmd == "list-tools":
        res = list_mcp_tools()
    elif args.cmd == "mcp-call":
        res = cmd_mcp_call(
            args.tool,
            args.args_json,
            mode=args.mode,
            dry_run=args.dry_run,
            confirm_token=args.confirm,
        )
    else:
        return 2

    if getattr(args, "card", False) and res.get("card"):
        print(res["card"])
    else:
        print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
