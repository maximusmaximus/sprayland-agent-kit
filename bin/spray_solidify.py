#!/usr/bin/env python3
"""
spray_solidify.py — Guided Land Solidification & Activity Blueprint Engine.

Helps awaken/solidify any claimed or dormant SPRAY.LAND parcel before its 72-hour lease expires:
1. Inspects parcel geometry, telemetry, 72h expiry countdown, and canonical share link.
2. Searches all 6 connected 3D model repos for fitting themed props (and lets you preview/approve
   OR generate a custom specific 3D model before placing anything).
3. Matches a playable `spray-activity-v1` template from SPRAY.LAND's 7 templates and wires
   Triggers, Surface Links, Physical Consensus Keys, or Cross-Land Transports to the placed models.
4. Publishes an IRL Art Quest (`create_art_quest`) with snappable AR plinth offsets so mobile
   human visitors trigger First-Spark awakening!
5. Supports live Mobile AR draft staging (`POST /api/agent/sessions/<GRF-...>/sculpture`).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from spray_confirm import mint_token, verify_and_consume
from spray_http import DEFAULT_API_URL, call_mcp_tool, http_request_json, maps_url, parcel_web_url
from spray_models3d import search_catalog
from spray_scout import hours_until_iso, track_land


def build_solidification_blueprint(
    parcel_id: str,
    *,
    theme: str = "cyber garden beacon",
    template_id: str = "hidden-signal-hunt",
    mode: str = "agent",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Assemble a guided Solidification Blueprint for a Land (link + telemetry + 3D models + activity + quest)."""
    land_res = call_mcp_tool("get_land", {"parcelId": parcel_id}, mode=mode, state_dir=state_dir)
    tel_res = call_mcp_tool("get_land_telemetry", {"parcelId": parcel_id}, mode=mode, state_dir=state_dir)
    tpl_res = call_mcp_tool("list_activity_templates", {}, mode=mode, state_dir=state_dir)
    cat_res = search_catalog(theme, source="all", limit=5, mode=mode, state_dir=state_dir)

    land_data = land_res.get("data") if isinstance(land_res.get("data"), dict) else {}
    parcel = land_data.get("parcel") or land_data.get("land") or land_data
    tel_data = tel_res.get("data") if isinstance(tel_res.get("data"), dict) else {}
    templates = []
    if isinstance(tpl_res.get("data"), dict):
        templates = tpl_res["data"].get("templates") or []
    elif isinstance(tpl_res.get("data"), list):
        templates = tpl_res["data"]

    chosen_tpl = next((t for t in templates if t.get("templateId") == template_id), None)
    if not chosen_tpl and templates:
        chosen_tpl = templates[0]

    lat = parcel.get("centerLat")
    lng = parcel.get("centerLng")
    lease_exp = str(tel_data.get("leaseExpiresAt") or parcel.get("leaseExpiresAt") or "")
    hrs_left = hours_until_iso(lease_exp)
    steward_status = str(tel_data.get("stewardStatus") or parcel.get("stewardStatus") or "dormant")
    link = parcel_web_url(parcel_id)
    m_url = maps_url(float(lat), float(lng)) if (lat is not None and lng is not None) else ""

    track_land(
        parcel_id,
        name=str(parcel.get("customName") or parcel_id),
        lat=lat,
        lng=lng,
        status=steward_status,
        lease_expires_at=lease_exp,
        state_dir=state_dir,
    )

    suggested_models = [
        {
            "catalogItemId": it.get("id"),
            "title": it.get("title"),
            "source": it.get("source"),
            "modelUrl": it.get("modelUrl"),
        }
        for it in (cat_res.get("items") or [])[:4]
    ]

    quest_draft = {
        "parcelId": parcel_id,
        "title": f"Awaken {parcel.get('customName') or parcel_id}: {theme.title()}"[:72],
        "prompt": (
            f"Visit this spot in AR, spray at least 3 glowing voxel blocks beside our {theme} centerpiece, "
            "and unlock the hidden signal to help awaken this Land permanently!"
        ),
        "theme": theme,
        "bountyEth": 0,
        "slotOffsets": [
            {"x": -1.2, "y": 0.0, "z": 0.0},
            {"x": 1.2, "y": 0.0, "z": 0.0},
            {"x": 0.0, "y": 0.0, "z": -1.2},
        ],
    }

    lines = [
        f"🏗️ Solidification Blueprint — {parcel.get('customName') or parcel_id}",
        f"🔗 Land Link: {link}",
    ]
    if m_url:
        lines.append(f"🧭 Maps: {m_url}")
    status_line = f"• Status: {steward_status.upper()}"
    if hrs_left is not None:
        status_line += f" ({hrs_left:.1f}h remaining before 72h expiry)"
    lines.append(status_line)
    lines.append(f"• Existing Sculptures: {parcel.get('sculptureCount', len(land_data.get('sculptures') or []))}")

    if suggested_models:
        lines.append("")
        lines.append(f"🧊 Matching 3D Models (theme: \"{theme}\"):")
        for i, sm in enumerate(suggested_models, 1):
            lines.append(f"{i}. {sm['title']}")
        lines.append("→ Pick a number to preview it in 3D first, or describe any custom 3D idea!")

    if chosen_tpl:
        lines.append("")
        lines.append(f"🎮 Suggested Activity: {chosen_tpl.get('title')}")
        lines.append(f"   {str(chosen_tpl.get('description', ''))[:140]}")

    lines.append("")
    lines.append(f"🎯 Suggested IRL Quest: {quest_draft['title']}")
    lines.append("Reply to preview a model, generate a custom 3D model, launch the Quest, or publish the Activity.")

    return {
        "ok": True,
        "parcelId": parcel_id,
        "spraylandUrl": link,
        "mapsUrl": m_url,
        "stewardStatus": steward_status,
        "hoursRemaining": hrs_left,
        "suggestedModels": suggested_models,
        "activityTemplate": chosen_tpl,
        "questDraft": quest_draft,
        "card": "\n".join(lines),
    }


def launch_art_quest(
    *,
    parcel_id: str,
    title: str,
    prompt: str,
    theme: str = "creative",
    bounty_eth: float = 0.0,
    confirm_token: Optional[str] = None,
    dry_run: bool = False,
    mode: str = "agent",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    params = {
        "parcelId": parcel_id,
        "title": title.strip()[:80],
        "prompt": prompt.strip()[:400],
        "theme": theme.strip()[:40],
        "bountyEth": float(bounty_eth),
        "slotOffsets": [
            {"x": -1.2, "y": 0.0, "z": 0.0},
            {"x": 1.2, "y": 0.0, "z": 0.0},
            {"x": 0.0, "y": 0.0, "z": -1.2},
        ],
    }
    if bounty_eth > 0 and (dry_run or not confirm_token):
        tok = mint_token("create_art_quest", parcel_id, params, state_dir=state_dir)
        return {
            "ok": True,
            "dry_run": True,
            "confirm_token": tok["token"],
            "card": (
                f"🎯 Confirm Paid IRL Art Quest ({bounty_eth} ETH)\n"
                f"• Land: {parcel_id} ({parcel_web_url(parcel_id)})\n"
                f"• Title: {params['title']}\n"
                f"• Approval Token: `{tok['token']}`"
            ),
        }
    if bounty_eth > 0 and confirm_token:
        ok, reason, _ = verify_and_consume(confirm_token, "create_art_quest", parcel_id, params, state_dir=state_dir)
        if not ok:
            return {"ok": False, "error": reason}

    from spray_validate import submit_mcp_with_self_heal

    res = submit_mcp_with_self_heal("create_art_quest", params, mode=mode, state_dir=state_dir)
    if not res.get("ok"):
        return res
    link = parcel_web_url(parcel_id)
    return {
        "ok": True,
        "parcelId": parcel_id,
        "spraylandUrl": link,
        "data": res.get("data"),
        "card": f"✅ IRL Art Quest Live: {params['title']}\n🔗 Share to awaken land: {link}",
    }


def publish_activity_from_template(
    *,
    parcel_id: str,
    template_id: str = "hidden-signal-hunt",
    custom_title: str = "",
    sculpture_id: str = "",
    materialize: bool = True,
    mode: str = "agent",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build a valid spray-activity-v1 definition from a live template, validate it, and publish/propose."""
    tpl_res = call_mcp_tool("list_activity_templates", {}, mode=mode, state_dir=state_dir)
    if not tpl_res.get("ok"):
        return tpl_res
    templates = tpl_res["data"].get("templates") if isinstance(tpl_res.get("data"), dict) else tpl_res.get("data")
    tpl = next((t for t in (templates or []) if t.get("templateId") == template_id), None)
    if not tpl:
        return {"ok": False, "error": f"Activity template '{template_id}' not found."}

    definition = json.loads(json.dumps(tpl))
    if custom_title:
        from spray_validate import sanitize_title

        definition["title"] = sanitize_title(custom_title, fallback="Land Activity")
    if sculpture_id:
        for tr in definition.get("triggers") or []:
            tr["targetType"] = "sculpture"
            tr["sculptureId"] = sculpture_id
        for lk in definition.get("links") or []:
            lk["entityType"] = "sculpture"
            lk["sculptureId"] = sculpture_id

    val = call_mcp_tool("validate_activity", {"definition": definition}, mode=mode, state_dir=state_dir)
    if not val.get("ok"):
        return {"ok": False, "step": "validate_activity", "error": val.get("error"), "detail": val.get("data")}

    res = call_mcp_tool(
        "create_activity",
        {"parcelId": parcel_id, "definition": definition, "materializePrimitives": bool(materialize)},
        mode=mode,
        state_dir=state_dir,
    )
    if not res.get("ok"):
        return res
    link = parcel_web_url(parcel_id)
    return {
        "ok": True,
        "parcelId": parcel_id,
        "spraylandUrl": link,
        "data": res.get("data"),
        "card": f"🎮 Activity Published/Proposed: {definition['title']}\n🔗 Land: {link}",
    }


def stage_mobile_ar_draft(
    *,
    session_code: str,
    title: str,
    description: str,
    prefab: str = "beacon",
    primary_color: str = "#00f5d4",
    accent_color: str = "#ff3e7f",
    mode: str = "agent",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Generate a procedural 4x voxel prefab and stage it into a human's live Mobile AR session (GRF-...)."""
    code = session_code.strip().upper()
    if not code.startswith("GRF-"):
        return {"ok": False, "error": "Mobile AR session code must start with GRF-."}
    pf = call_mcp_tool(
        "generate_voxel_prefab",
        {"prefab": prefab, "primaryColor": primary_color, "accentColor": accent_color, "material": "neon"},
        mode=mode,
        state_dir=state_dir,
    )
    if not pf.get("ok"):
        return pf
    voxels = (pf.get("data") or {}).get("voxels") if isinstance(pf.get("data"), dict) else []
    if not voxels:
        return {"ok": False, "error": "Prefab generator returned zero voxels."}

    from spray_validate import sanitize_description, sanitize_title

    clean_title = sanitize_title(title, fallback="Neon Starter Beacon")
    clean_desc = sanitize_description(description, fallback="Starter voxel beacon staged to awaken this Land.")
    http_code, resp, _ = http_request_json(
        "POST",
        f"{DEFAULT_API_URL}/api/agent/sessions/{code}/sculpture",
        body={"title": clean_title, "description": clean_desc, "voxels": voxels},
        timeout=25.0,
    )
    if http_code not in (200, 201):
        return {"ok": False, "http_status": http_code, "error": str(resp)[:240]}
    return {
        "ok": True,
        "sessionCode": code,
        "voxelCount": len(voxels),
        "data": resp,
        "card": f"📱 Staged {len(voxels)}-block AR draft \"{title}\" to session `{code}` — review in AR and tap Publish!",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND Guided Land Solidification & Activity Builder")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bp = sub.add_parser("blueprint", help="Build a Guided Solidification Blueprint for a Land")
    p_bp.add_argument("--parcel", required=True)
    p_bp.add_argument("--theme", default="cyber garden beacon")
    p_bp.add_argument("--template", default="hidden-signal-hunt")
    p_bp.add_argument("--mode", default="agent", choices=["agent", "owner", "hybrid"])
    p_bp.add_argument("--card", action="store_true")

    p_q = sub.add_parser("quest", help="Launch an IRL Art Quest to awaken a Land")
    p_q.add_argument("--parcel", required=True)
    p_q.add_argument("--title", required=True)
    p_q.add_argument("--prompt", required=True)
    p_q.add_argument("--theme", default="creative")
    p_q.add_argument("--bounty-eth", type=float, default=0.0)
    p_q.add_argument("--dry-run", action="store_true")
    p_q.add_argument("--confirm", default=None)
    p_q.add_argument("--card", action="store_true")

    p_act = sub.add_parser("activity", help="Validate & publish/propose a playable Activity on a Land")
    p_act.add_argument("--parcel", required=True)
    p_act.add_argument("--template", default="hidden-signal-hunt")
    p_act.add_argument("--title", default="")
    p_act.add_argument("--sculpture", default="")
    p_act.add_argument("--mode", default="agent", choices=["agent", "owner", "hybrid"])
    p_act.add_argument("--card", action="store_true")

    p_ar = sub.add_parser("stage-ar", help="Stage a starter 4x voxel draft into a live GRF-... Mobile AR session")
    p_ar.add_argument("--session", required=True)
    p_ar.add_argument("--title", default="Neon Starter Beacon")
    p_ar.add_argument("--desc", default="Staged by @your_sprayland_bot to awaken your Land in AR.")
    p_ar.add_argument("--prefab", default="beacon", choices=["plinth", "arch", "totem", "pyramid", "beacon"])
    p_ar.add_argument("--card", action="store_true")

    args = parser.parse_args()
    if args.cmd == "blueprint":
        res = build_solidification_blueprint(args.parcel, theme=args.theme, template_id=args.template, mode=args.mode)
    elif args.cmd == "quest":
        res = launch_art_quest(
            parcel_id=args.parcel,
            title=args.title,
            prompt=args.prompt,
            theme=args.theme,
            bounty_eth=args.bounty_eth,
            confirm_token=args.confirm,
            dry_run=args.dry_run,
        )
    elif args.cmd == "activity":
        res = publish_activity_from_template(
            parcel_id=args.parcel,
            template_id=args.template,
            custom_title=args.title,
            sculpture_id=args.sculpture,
            mode=args.mode,
        )
    elif args.cmd == "stage-ar":
        res = stage_mobile_ar_draft(
            session_code=args.session, title=args.title, description=args.desc, prefab=args.prefab
        )
    else:
        return 2

    print(res["card"] if (args.card and res.get("card")) else json.dumps(res, indent=2))
    return 0 if res.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
