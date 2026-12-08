#!/usr/bin/env python3
"""
spray_project.py — Reusable Guided Multi-Land & Multi-Model Project Planner for Telegram.

Turns complex multi-land / multi-item user prompts (e.g., Times Square 20-land diamond with
a golden obelisk, inner ring crystals, and outer ring tall trees) into a clean, step-by-step
plain-English Telegram button flow where the user picks for the whole project, each group,
or each individual land:
  1. Generate Custom 3D (precision craft or 2-stage Rough Studio Concept -> full 3D model)
  2. Search SPRAY.LAND's 6 Model Libraries (with 1-tap 3-angle preview & pick buttons)
  3. Reuse Models Already Placed on the User's Own Lands (IPFS / library models)

Also lets the user choose variety per group:
  - Same 1 model across all lands in the group
  - Mix of 2 models alternating across the group
  - Unique model per land

Strictly enforces:
  - 100% plain-English user-facing text (no raw IDs, snake_case, code blocks, or tech jargon)
  - Safe >= 11.5s pacing between art publish actions (never trips 10s 429 cooldown)
  - Deduplication against already-pending mobile signatures
  - Clear reminders to confirm transactions on the user's other device
"""

from __future__ import annotations

import argparse
import json
import math
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from spray_confirm import get_state_dir
from spray_http import call_mcp_tool, get_owner_pairing, parcel_web_url
from spray_notify import send_photo, send_telegram
from spray_validate import sanitize_description, sanitize_title, submit_mcp_with_self_heal

# At NYC latitude (~40.758N), adjacent Geohash-8 cells are spaced 28.94m (E-W) x 19.11m (N-S).
# 28m x 18m x 250m (504 m2 footprint, 126,000 m3 volume) is the maximum clean non-overlapping
# packed diamond cell size, easily fitting 90ft (27.43m) tall trees and towering monuments!
DEFAULT_PACKED_VOL = {"widthMeters": 28, "depthMeters": 18, "heightMeters": 250}
ART_PUBLISH_PACE_S = 11.5
PLACED_CACHE_TTL_S = 600
PENDING_QUEUE_SOFT_CAP = 22  # SPRAY.LAND approval dropdown displays up to 25 pending requests at once

_SOURCE_LABELS = {
    "undecided": "Not chosen yet",
    "gen": "Custom 3D (we design & build)",
    "lib": "SPRAY.LAND Model Libraries",
    "own": "Reuse My Placed Models",
}

_VARIETY_LABELS = {
    "one": "Same 1 model on all",
    "two": "Mix of 2 models",
    "unique": "Unique model each land",
}

_REPO_FRIENDLY = {
    "kenney": "Kenney 3D",
    "quaternius": "Quaternius",
    "nasa": "NASA 3D",
    "khronos": "Khronos 3D",
    "pixels": "Pixel Atlas",
    "xeroemoji": "3D Emojis",
}


# ---------------------------------------------------------------------------
# Storage & Pending Search Reply State
# ---------------------------------------------------------------------------

def _projects_dir(state_dir: Optional[Path] = None) -> Path:
    d = get_state_dir(state_dir) / "projects"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _project_path(proj_id: str, state_dir: Optional[Path] = None) -> Path:
    safe = "".join(ch for ch in str(proj_id) if ch.isalnum() or ch in ("_", "-"))[:36]
    return _projects_dir(state_dir) / f"{safe}.json"


def save_project(proj: Dict[str, Any], state_dir: Optional[Path] = None) -> Path:
    proj["updated_at"] = int(time.time())
    p = _project_path(proj["project_id"], state_dir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(proj, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return p


def load_project(proj_id: str, state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    p = _project_path(proj_id, state_dir)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def list_projects(state_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for p in sorted(_projects_dir(state_dir).glob("prj_*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("project_id"):
                out.append(d)
        except Exception:
            continue
    return out


def _pending_search_path(state_dir: Optional[Path] = None) -> Path:
    return _projects_dir(state_dir) / "_pending_search.json"


def set_pending_search(
    chat_id: str,
    proj_id: str,
    group_idx: int,
    *,
    ttl_s: int = 600,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    cid = str(chat_id).strip()
    now = int(time.time())
    entry = {
        "chat_id": cid,
        "project_id": str(proj_id).strip(),
        "group_idx": int(group_idx),
        "expires_at": now + max(60, int(ttl_s)),
    }
    p = _pending_search_path(state_dir)
    data = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[cid] = entry
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return entry


def get_pending_search(chat_id: str, state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    cid = str(chat_id).strip()
    p = _pending_search_path(state_dir)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    entry = data.get(cid)
    if not isinstance(entry, dict):
        return None
    if int(entry.get("expires_at") or 0) <= int(time.time()):
        data.pop(cid, None)
        p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return None
    return entry


def clear_pending_search(chat_id: str, state_dir: Optional[Path] = None) -> bool:
    cid = str(chat_id).strip()
    p = _pending_search_path(state_dir)
    if not p.exists():
        return False
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return False
    if cid in data:
        data.pop(cid, None)
        p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return True
    return False


# ---------------------------------------------------------------------------
# Scan User's Already-Placed 3D Models (for "Reuse My Placed Models")
# ---------------------------------------------------------------------------

def _placed_cache_path(state_dir: Optional[Path] = None) -> Path:
    return get_state_dir(state_dir) / "placed_models_cache.json"


def list_my_placed_models(
    *,
    force_refresh: bool = False,
    mode: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Return deduplicated list of 3D models already placed across the user's owned lands."""
    cp = _placed_cache_path(state_dir)
    if not force_refresh and cp.exists():
        try:
            cached = json.loads(cp.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and (time.time() - float(cached.get("fetched_at") or 0)) < PLACED_CACHE_TTL_S:
                items = cached.get("items") or []
                if isinstance(items, list):
                    return items
        except Exception:
            pass

    use_mode = mode or ("owner" if get_owner_pairing(state_dir) else "agent")
    ml = call_mcp_tool("list_my_lands", {}, mode=use_mode, state_dir=state_dir, timeout=15.0)
    lands = ((ml.get("data") or {}).get("lands") or (ml.get("data") or {}).get("parcels") or []) if ml.get("ok") else []

    seen_urls: set[str] = set()
    items: List[Dict[str, Any]] = []
    for lnd in lands:
        if not isinstance(lnd, dict) or int(lnd.get("sculptureCount") or 0) <= 0:
            continue
        pid = str(lnd.get("parcelId") or "").strip()
        if not pid:
            continue
        lname = str(lnd.get("customName") or "Your Land").strip()
        gl = call_mcp_tool("get_land", {"parcelId": pid}, mode=use_mode, state_dir=state_dir, timeout=12.0)
        if not gl.get("ok") or not isinstance(gl.get("data"), dict):
            continue
        for sc in (gl["data"].get("sculptures") or []):
            if not isinstance(sc, dict):
                continue
            cm = sc.get("customModel") if isinstance(sc.get("customModel"), dict) else {}
            url = str(cm.get("externalUrl") or cm.get("ipfsUri") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            title = str(sc.get("title") or "Placed 3D Model").strip()[:48]
            fmt = str(cm.get("format") or "glb").strip().lower()
            items.append({
                "kind": "placed",
                "title": title,
                "landName": lname if not lname.upper().startswith("GLAND-") else "Your Land",
                "modelUrl": url,
                "modelFormat": fmt,
                "originParcelId": pid,
                "lastScale": float(sc.get("scale") or 1.0),
            })

    try:
        tmp = cp.with_suffix(".tmp")
        tmp.write_text(json.dumps({"fetched_at": int(time.time()), "items": items}, indent=2) + "\n", encoding="utf-8")
        tmp.replace(cp)
    except Exception:
        pass
    return items


# ---------------------------------------------------------------------------
# Generic Project Builder + Times Square 20-Land Diamond Blueprint
# ---------------------------------------------------------------------------

def create_project(
    *,
    title: str,
    location: str,
    summary: str,
    groups: List[Dict[str, Any]],
    volume: Optional[Dict[str, int]] = None,
    project_id: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    pid = project_id or f"prj_{secrets.token_hex(4)}"
    norm_groups: List[Dict[str, Any]] = []
    for i, g in enumerate(groups):
        lands = list(g.get("lands") or [])
        norm_groups.append({
            "key": str(g.get("key") or f"group_{i}"),
            "emoji": str(g.get("emoji") or "🧊"),
            "label": str(g.get("label") or f"Group {i+1}"),
            "size_note": str(g.get("size_note") or ""),
            "default_query": str(g.get("default_query") or g.get("label") or "sculpture"),
            "active_query": str(g.get("active_query") or g.get("default_query") or g.get("label") or "sculpture"),
            "custom_prompt": str(g.get("custom_prompt") or ""),
            "custom_theme": str(g.get("custom_theme") or ""),
            "is_precision_obelisk": bool(g.get("is_precision_obelisk", False)),
            "source_mode": str(g.get("source_mode") or "undecided"),
            "variety_mode": str(g.get("variety_mode") or ("one" if len(lands) == 1 else "unique")),
            "selected_models": list(g.get("selected_models") or []),
            "cached_lib_results": list(g.get("cached_lib_results") or []),
            "lands": lands,
        })
    proj = {
        "project_id": pid,
        "title": title,
        "location": location,
        "summary": summary,
        "target_volume": dict(volume or DEFAULT_PACKED_VOL),
        "created_at": int(time.time()),
        "updated_at": int(time.time()),
        "groups": norm_groups,
    }
    save_project(proj, state_dir)
    return proj


def build_times_square_diamond_spec(live_lands: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """
    Exact 20-land Times Square diamond spec centered on Obelisk (40.75799, -73.985538):
      - 1 Center Land: Obelisk (Golden obelisk with vertical stacked reflective SPRAY LAND AR on all 4 sides)
      - 8 Inner Ring Lands: 5ft x 10ft tall crystals (single-word gem names + fitting descriptions)
      - 11 Outer Ring Lands: Different tall trees up to 90ft (single-word tree species + fitting descriptions)
    Note: preserves all 12 already-claimed Times Square lands without erasing anything unasked!
    """
    c_lat, c_lng = 40.75798988342285, -73.98553848266602
    dlat = 0.000171661376953125
    dlng = 0.00034332275390625

    def _xy(dx: int, dy: int) -> Tuple[float, float]:
        return (round(c_lat + dy * dlat, 6), round(c_lng + dx * dlng, 6))

    by_pid: Dict[str, Dict[str, Any]] = {}
    by_grid: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for lnd in (live_lands or []):
        if not isinstance(lnd, dict):
            continue
        pid = str(lnd.get("parcelId") or "").strip()
        if pid:
            by_pid[pid] = lnd
        vol = lnd.get("volume") if isinstance(lnd.get("volume"), dict) else {}
        plat = lnd.get("centerLat") or vol.get("centerLat") or lnd.get("lat")
        plng = lnd.get("centerLng") or vol.get("centerLng") or lnd.get("lng")
        if isinstance(plat, (int, float)) and isinstance(plng, (int, float)):
            if abs(plat - c_lat) < 0.005 and abs(plng - c_lng) < 0.005:
                gx = round((plng - c_lng) / dlng)
                gy = round((plat - c_lat) / dlat)
                by_grid[(gx, gy)] = lnd

    def _slot(
        dx: int,
        dy: int,
        name: str,
        desc: str,
        height_ft: float,
        width_ft: float = 0.0,
        known_pid: str = "",
    ) -> Dict[str, Any]:
        lat, lng = _xy(dx, dy)
        live = by_pid.get(known_pid) or by_grid.get((dx, dy))
        pid = str((live or {}).get("parcelId") or known_pid or "").strip()
        claimed = bool(live)
        sc_count = int((live or {}).get("sculptureCount") or 0) if live else 0
        vol = (live or {}).get("volume") if isinstance((live or {}).get("volume"), dict) else {}
        cur_w = int(round(float(vol.get("widthMeters") or 0))) if vol else 0
        cur_d = int(round(float(vol.get("depthMeters") or 0))) if vol else 0
        cur_h = int(round(float(vol.get("heightMeters") or 0))) if vol else 0
        cur_desc = str((live or {}).get("description") or (live or {}).get("curationNote") or "").strip()
        cur_name = str((live or {}).get("customName") or "").strip()
        return {
            "dx": dx,
            "dy": dy,
            "lat": lat,
            "lng": lng,
            "parcelId": pid,
            "name": name,
            "description": sanitize_description(desc),
            "targetHeightFt": round(height_ft, 1),
            "targetHeightM": round(height_ft * 0.3048, 2),
            "targetWidthM": round(width_ft * 0.3048, 2) if width_ft > 0 else 0.0,
            "claimed": claimed,
            "sculptureCount": sc_count,
            "hasDescription": bool(cur_desc),
            "nameMatches": (cur_name == name) if claimed else False,
            "volumeMaximized": (cur_w >= 26 and cur_d >= 17 and cur_h >= 240) if claimed else False,
        }

    # 1 Center Land: (0,0)
    center_lands = [
        _slot(
            0, 0,
            "Obelisk",
            "A towering golden obelisk crowning Times Square, inlaid on all four faces with mirror-reflective stacked letters.",
            40.0, 12.0,
        ),
    ]

    # 9 Inner / Crystal Lands
    crystal_lands = [
        _slot(0, -1, "Quartz", "A clear 10-foot quartz crystal catching every neon reflection across Times Square.", 10.0, 5.0),
        _slot(-1, 0, "Amethyst", "A sharp violet amethyst spire rising 10 feet tall with deep luminous facets.", 10.0, 5.0),
        _slot(1, 0, "Prism", "A radiant 10-foot glass-clear prism splitting the surrounding city light into color.", 10.0, 5.0),
        _slot(0, 1, "Beryl", "A sea-green beryl crystal standing 10 feet tall beside the golden centerpiece.", 10.0, 5.0),
        _slot(-1, -1, "Opal", "An iridescent opal crystal glowing with shifting pastel fire in the inner diamond.", 10.0, 5.0),
        _slot(-2, 0, "Fluorite", "A banded teal-to-indigo fluorite crystal spire framing the western diamond point.", 10.0, 5.0),
        _slot(0, -2, "Topaz", "A warm honey-gold topaz crystal standing 10 feet tall along the southern walk.", 10.0, 5.0),
        _slot(2, 0, "Garnet", "A rich crimson garnet crystal anchoring the eastern side of the inner ring.", 10.0, 5.0),
        _slot(-2, -1, "Citrine", "A sunlit golden citrine crystal adding warm amber shimmer near the plaza edge.", 10.0, 5.0),
    ]

    # 10 Outer Ring Tall Tree Lands (20 TOTAL in the diamond pattern)
    tree_lands = [
        _slot(2, -1, "Maple", "A tall broad-leafed maple soaring 62 feet high with vibrant layered canopy shade.", 62.0),
        _slot(-2, 1, "Oak", "A stately 70-foot oak with wide sturdy boughs guarding the northwestern diamond edge.", 70.0),
        _slot(2, 1, "Cypress", "A sleek 76-foot columnar cypress framing the northeastern edge of the diamond.", 76.0),
        _slot(0, 2, "Redwood", "A towering 90-foot coast redwood crowning the northern point of the Times Square diamond.", 90.0),
        _slot(-1, 2, "Sequoia", "A massive 84-foot giant sequoia rising high above the northern plaza border.", 84.0),
        _slot(1, 2, "Cedar", "An aromatic 72-foot western red cedar with sweeping evergreen branches.", 72.0),
        _slot(-1, -2, "Pine", "A tall 68-foot ponderosa pine bringing crisp evergreen silhouette to the southern edge.", 68.0),
        _slot(1, -2, "Spruce", "A graceful 78-foot blue spruce tapering skyward along the southeastern border.", 78.0),
        _slot(1, -1, "Birch", "A slender 54-foot silver birch whose pale bark shimmers beside the inner crystals.", 54.0),
        _slot(-1, 1, "Willow", "A flowing 58-foot weeping willow softening the plaza with cascading green fronds.", 58.0),
    ]

    return {
        "title": "Times Square 20-Land Diamond",
        "location": "Times Square, New York",
        "summary": "Center golden obelisk surrounded by 5ft x 10ft inner crystals and outer tall trees up to 90ft.",
        "groups": [
            {
                "key": "obelisk",
                "emoji": "🏛️",
                "label": "Center Golden Obelisk",
                "size_note": "40ft (12m) tall · vertical stacked reflective text on all 4 sides",
                "default_query": "obelisk",
                "custom_prompt": (
                    "Monumental golden obelisk with text 'SPRAY LAND AR' stacked vertically along each of all 4 sides "
                    "in Open Sans Bold with no spacing, ultra-reflective mirror-gold lettering on a rich satin-gold shaft"
                ),
                "custom_theme": "Rich satin 24k gold shaft with mirror-reflective gold stacked lettering",
                "is_precision_obelisk": True,
                "source_mode": "gen",
                "variety_mode": "one",
                "lands": center_lands,
            },
            {
                "key": "crystals",
                "emoji": "💎",
                "label": "Inner Ring Crystals",
                "size_note": "5ft x 10ft tall (1.5m x 3.0m) · 1 per land",
                "default_query": "crystal",
                "custom_prompt": "sculpted faceted translucent glowing gemstone crystal spire on a dark stone base",
                "custom_theme": "Luminous faceted crystal gemstone catching city lights",
                "source_mode": "undecided",
                "variety_mode": "two",
                "lands": crystal_lands,
            },
            {
                "key": "trees",
                "emoji": "🌲",
                "label": "Outer Ring Tall Trees",
                "size_note": "54ft–90ft tall (varied heights up to 27.4m)",
                "default_query": "tree",
                "custom_prompt": "lush realistic towering mature tree with rich layered foliage canopy and sturdy textured trunk",
                "custom_theme": "Tall organic urban forest canopy in realistic proportions",
                "source_mode": "undecided",
                "variety_mode": "unique",
                "lands": tree_lands,
            },
        ],
    }


def sync_project_with_live_lands(
    proj: Dict[str, Any],
    *,
    mode: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Refresh claimed/volume/description/sculpture status of every slot in a project from live SPRAY.LAND."""
    use_mode = mode or ("owner" if get_owner_pairing(state_dir) else "agent")
    ml = call_mcp_tool("list_my_lands", {}, mode=use_mode, state_dir=state_dir, timeout=15.0)
    if not ml.get("ok") or not isinstance(ml.get("data"), dict):
        return proj
    live_lands = (ml["data"].get("lands") or ml["data"].get("parcels") or [])
    by_pid = {str(l.get("parcelId") or "").strip(): l for l in live_lands if isinstance(l, dict) and l.get("parcelId")}
    for g in proj.get("groups") or []:
        for s in g.get("lands") or []:
            pid = str(s.get("parcelId") or "").strip()
            live = by_pid.get(pid)
            if not live and s.get("lat") and s.get("lng"):
                for l in live_lands:
                    vol = l.get("volume") if isinstance(l.get("volume"), dict) else {}
                    plat = l.get("centerLat") or vol.get("centerLat") or l.get("lat")
                    plng = l.get("centerLng") or vol.get("centerLng") or l.get("lng")
                    if isinstance(plat, (int, float)) and isinstance(plng, (int, float)):
                        if abs(plat - float(s["lat"])) < 0.00009 and abs(plng - float(s["lng"])) < 0.00018:
                            live = l
                            s["parcelId"] = str(l.get("parcelId") or "")
                            break
            if live:
                s["claimed"] = True
                s["sculptureCount"] = int(live.get("sculptureCount") or 0)
                vol = live.get("volume") if isinstance(live.get("volume"), dict) else {}
                w = float(vol.get("widthMeters") or 0)
                d = float(vol.get("depthMeters") or 0)
                h = float(vol.get("heightMeters") or 0)
                s["volumeMaximized"] = (w >= 26 and d >= 17 and h >= 240)
                cur_desc = str(live.get("description") or live.get("curationNote") or "").strip()
                s["hasDescription"] = bool(cur_desc)
                s["nameMatches"] = str(live.get("customName") or "").strip() == str(s.get("name") or "").strip()
    save_project(proj, state_dir)
    return proj


def seed_times_square_project(
    *,
    project_id: str = "prj_ts_diamond",
    offline: bool = False,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    live_lands: List[Dict[str, Any]] = []
    if not offline:
        use_mode = "owner" if get_owner_pairing(state_dir) else "agent"
        ml = call_mcp_tool("list_my_lands", {}, mode=use_mode, state_dir=state_dir, timeout=15.0)
        if ml.get("ok") and isinstance(ml.get("data"), dict):
            live_lands = (ml["data"].get("lands") or ml["data"].get("parcels") or [])
    spec = build_times_square_diamond_spec(live_lands)
    return create_project(
        project_id=project_id,
        title=spec["title"],
        location=spec["location"],
        summary=spec["summary"],
        groups=spec["groups"],
        volume=DEFAULT_PACKED_VOL,
        state_dir=state_dir,
    )


# ---------------------------------------------------------------------------
# Batch Land Fixes (Pending-Signature Deduplicated!)
# ---------------------------------------------------------------------------

def _existing_pending_sig_keys(mode: str, state_dir: Optional[Path] = None) -> set[Tuple[str, str]]:
    """Return {(action, parcelId)} already queued as pending signatures so we never spam duplicates."""
    out: set[Tuple[str, str]] = set()
    ps = call_mcp_tool("list_pending_signatures", {}, mode=mode, state_dir=state_dir, timeout=15.0)
    if ps.get("ok") and isinstance(ps.get("data"), dict):
        for r in (ps["data"].get("requests") or ps["data"].get("pending") or []):
            if not isinstance(r, dict):
                continue
            act = str(r.get("action") or "").strip().lower()
            pid = str(r.get("parcelId") or "").strip()
            if act and pid:
                out.add((act, pid))
    return out


def fix_project_land_metadata(
    proj_id: str,
    *,
    mode: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Queue single-word names & fitting descriptions for all claimed lands missing them."""
    proj = load_project(proj_id, state_dir)
    if not proj:
        return {"ok": False, "error": "Project not found."}
    use_mode = mode or ("owner" if get_owner_pairing(state_dir) else "agent")
    pending = _existing_pending_sig_keys(use_mode, state_dir)

    updated, already_pending, already_done, failed, deferred_cap = 0, 0, 0, 0, 0
    needs_sig = False
    cur_queue_len = len(pending)
    for g in proj.get("groups") or []:
        for s in g.get("lands") or []:
            pid = str(s.get("parcelId") or "").strip()
            if not s.get("claimed") or not pid:
                continue
            if s.get("hasDescription") and s.get("nameMatches"):
                already_done += 1
                continue
            if ("update_parcel", pid) in pending or ("update_land_parcel", pid) in pending:
                already_pending += 1
                needs_sig = True
                continue
            if cur_queue_len >= PENDING_QUEUE_SOFT_CAP:
                deferred_cap += 1
                needs_sig = True
                continue
            r = call_mcp_tool(
                "update_land_parcel",
                {
                    "parcelId": pid,
                    "customName": sanitize_title(s["name"], fallback="Land"),
                    "description": sanitize_description(s["description"]),
                    "curationNote": sanitize_description(s["description"]),
                },
                mode=use_mode,
                state_dir=state_dir,
                timeout=15.0,
            )
            if r.get("ok"):
                updated += 1
                from spray_models3d import is_pending_signature_response

                if is_pending_signature_response(r.get("data")):
                    needs_sig = True
                    cur_queue_len += 1
                else:
                    s["hasDescription"] = True
                    s["nameMatches"] = True
                time.sleep(0.35)
            else:
                failed += 1
    save_project(proj, state_dir)
    parts = [f"🏷️ Names & Descriptions Update — {proj['title']}"]
    if updated:
        parts.append(f"• Queued updates: {updated} land(s)")
    if already_pending:
        parts.append(f"• Already waiting for your signature: {already_pending} land(s)")
    if deferred_cap:
        parts.append(f"• Paused to avoid filling SPRAY.LAND's 25-item approval queue: {deferred_cap} land(s) — tap Approve All on the site, then tap this button again.")
    if already_done:
        parts.append(f"• Already complete: {already_done} land(s)")
    if failed:
        parts.append(f"• Could not update: {failed} land(s)")
    if needs_sig:
        parts.append("\n📲 Open SPRAY.LAND on your phone or browser, tap the Pairing / Approvals menu, and tap Approve All.")
    return {"ok": True, "updated": updated, "already_pending": already_pending, "deferred_cap": deferred_cap, "already_done": already_done, "failed": failed, "needs_sig": needs_sig, "card": "\n".join(parts)}


def maximize_project_land_volumes(
    proj_id: str,
    *,
    mode: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Queue maximum non-overlapping parcel size (28m x 18m x 250m) on all claimed project lands."""
    proj = load_project(proj_id, state_dir)
    if not proj:
        return {"ok": False, "error": "Project not found."}
    use_mode = mode or ("owner" if get_owner_pairing(state_dir) else "agent")
    pending = _existing_pending_sig_keys(use_mode, state_dir)
    tv = proj.get("target_volume") or DEFAULT_PACKED_VOL
    w, d, h = int(tv.get("widthMeters", 28)), int(tv.get("depthMeters", 18)), int(tv.get("heightMeters", 250))

    queued, already_pending, already_done, failed, deferred_cap = 0, 0, 0, 0, 0
    needs_sig = False
    cur_queue_len = len(pending)
    for g in proj.get("groups") or []:
        for s in g.get("lands") or []:
            pid = str(s.get("parcelId") or "").strip()
            if not s.get("claimed") or not pid:
                continue
            if s.get("volumeMaximized"):
                already_done += 1
                continue
            if ("update_land_volume", pid) in pending:
                already_pending += 1
                needs_sig = True
                continue
            if cur_queue_len >= PENDING_QUEUE_SOFT_CAP:
                deferred_cap += 1
                needs_sig = True
                continue
            r = call_mcp_tool(
                "update_land_volume",
                {"parcelId": pid, "widthMeters": w, "depthMeters": d, "heightMeters": h},
                mode=use_mode,
                state_dir=state_dir,
                timeout=15.0,
            )
            if r.get("ok"):
                queued += 1
                from spray_models3d import is_pending_signature_response

                if is_pending_signature_response(r.get("data")):
                    needs_sig = True
                    cur_queue_len += 1
                else:
                    s["volumeMaximized"] = True
                time.sleep(0.35)
            else:
                failed += 1
    save_project(proj, state_dir)
    parts = [f"📏 Maximize Land Sizes ({w}m × {d}m × {h}m / ~820ft tall) — {proj['title']}"]
    if queued:
        parts.append(f"• Queued resize: {queued} land(s)")
    if already_pending:
        parts.append(f"• Already waiting for your signature: {already_pending} land(s)")
    if deferred_cap:
        parts.append(f"• Paused to avoid filling SPRAY.LAND's 25-item approval queue: {deferred_cap} land(s) — tap Approve All on the site, then tap this button again.")
    if already_done:
        parts.append(f"• Already maximized: {already_done} land(s)")
    if failed:
        parts.append(f"• Skipped / couldn't resize: {failed} land(s)")
    if needs_sig:
        parts.append("\n📲 Open SPRAY.LAND on your phone or browser, tap the Pairing / Approvals menu, and tap Approve All.")
    return {"ok": True, "queued": queued, "already_pending": already_pending, "deferred_cap": deferred_cap, "already_done": already_done, "failed": failed, "needs_sig": needs_sig, "card": "\n".join(parts)}


def claim_remaining_project_lands(
    proj_id: str,
    *,
    mode: Optional[str] = None,
    max_claims: int = 12,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Claim remaining unclaimed diamond lands with single-word name, fitting description & max volume."""
    proj = load_project(proj_id, state_dir)
    if not proj:
        return {"ok": False, "error": "Project not found."}
    use_mode = mode or ("owner" if get_owner_pairing(state_dir) else "agent")
    tv = proj.get("target_volume") or DEFAULT_PACKED_VOL

    claimed_names: List[str] = []
    stop_reason = ""
    attempted = 0
    for g in proj.get("groups") or []:
        for s in g.get("lands") or []:
            if s.get("claimed") or attempted >= max_claims:
                continue
            attempted += 1
            args: Dict[str, Any] = {
                "lat": float(s["lat"]),
                "lng": float(s["lng"]),
                "customName": sanitize_title(s["name"], fallback="Land"),
                "description": sanitize_description(s["description"]),
                "curationNote": sanitize_description(s["description"]),
                "volume": {
                    "widthMeters": int(tv.get("widthMeters", 28)),
                    "depthMeters": int(tv.get("depthMeters", 18)),
                    "heightMeters": int(tv.get("heightMeters", 250)),
                },
            }
            if s.get("parcelId"):
                args["parcelId"] = s["parcelId"]
            r = call_mcp_tool("claim_land", args, mode=use_mode, state_dir=state_dir, timeout=20.0)
            if not r.get("ok") and r.get("http_status") == 429:
                low_retry = str(r.get("error") or "").lower()
                if not any(k in low_retry for k in ("starter", "slot", "limit")):
                    import re as _re
                    m_sec = _re.search(r"(\d+)\s*s", low_retry)
                    wait_s = min(35, max(12, int(m_sec.group(1)) + 2)) if m_sec else 14
                    time.sleep(wait_s)
                    r = call_mcp_tool("claim_land", args, mode=use_mode, state_dir=state_dir, timeout=20.0)
            if r.get("ok") and isinstance(r.get("data"), dict):
                rd = r["data"]
                pobj = rd.get("parcel") if isinstance(rd.get("parcel"), dict) else rd
                new_pid = str(pobj.get("parcelId") or rd.get("parcelId") or s.get("parcelId") or "").strip()
                s["parcelId"] = new_pid
                s["claimed"] = True
                s["nameMatches"] = True
                s["hasDescription"] = True
                vol_r = pobj.get("volume") if isinstance(pobj.get("volume"), dict) else {}
                s["volumeMaximized"] = float(vol_r.get("widthMeters") or 0) >= 26 and float(vol_r.get("heightMeters") or 0) >= 240
                claimed_names.append(s["name"])
                time.sleep(11.0)
            else:
                err = str(r.get("error") or "")
                low = err.lower()
                if r.get("http_status") == 429 and ("starter" in low or "slot" in low or "limit" in low):
                    stop_reason = "You reached your current free land slot limit. Place and confirm a 3D model on an empty land to unlock more free slots!"
                    break
                if r.get("http_status") == 429:
                    stop_reason = "SPRAY.LAND asked to pause briefly between claims — tap Claim Remaining again in a moment."
                    break
                if r.get("http_status") == 409:
                    # Already claimed — skip cleanly
                    continue
                stop_reason = "SPRAY.LAND paused this claim — try again shortly."
                break
        if stop_reason:
            break

    save_project(proj, state_dir)
    remaining = sum(1 for g in proj["groups"] for s in g["lands"] if not s.get("claimed"))
    lines = [f"🗺️ Claim Update — {proj['title']}"]
    if claimed_names:
        lines.append(f"• Newly claimed ({len(claimed_names)}): {', '.join(claimed_names)}")
    else:
        lines.append("• No new lands were claimed on this try.")
    lines.append(f"• Still open to claim: {remaining}")
    if stop_reason:
        lines.append(f"• Note: {stop_reason}")
    return {"ok": True, "claimed": claimed_names, "remaining": remaining, "stop_reason": stop_reason, "card": "\n".join(lines)}


# ---------------------------------------------------------------------------
# Plain-English Telegram Cards & Inline Buttons
# ---------------------------------------------------------------------------

def build_project_hub_card(
    proj_id: str,
    *,
    state_dir: Optional[Path] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    proj = load_project(proj_id, state_dir)
    if not proj:
        return ("❌ That project plan is no longer available.", [])

    groups = proj.get("groups") or []
    all_slots = [s for g in groups for s in (g.get("lands") or [])]
    total_lands = len(all_slots)
    claimed_lands = sum(1 for s in all_slots if s.get("claimed"))
    missing_lands = total_lands - claimed_lands
    described = sum(1 for s in all_slots if s.get("claimed") and s.get("hasDescription"))
    maxed = sum(1 for s in all_slots if s.get("claimed") and s.get("volumeMaximized"))

    lines = [
        f"💎 {proj['title']}",
        f"📍 {proj['location']}",
        f"• Lands Claimed: {claimed_lands} of {total_lands}"
        + (f" ({missing_lands} more ready to claim)" if missing_lands else " (complete!)"),
        f"• Descriptions Set: {described} of {claimed_lands} · Max Size: {maxed} of {claimed_lands}",
        "",
        "📦 Item Groups (tap any group to choose models):",
    ]
    for i, g in enumerate(groups, 1):
        g_slots = g.get("lands") or []
        g_claimed = sum(1 for s in g_slots if s.get("claimed"))
        g_placed = sum(1 for s in g_slots if int(s.get("sculptureCount") or 0) > 0)
        src_lbl = _SOURCE_LABELS.get(g.get("source_mode", "undecided"), "Not chosen yet")
        var_lbl = f" · {_VARIETY_LABELS.get(g.get('variety_mode', 'unique'), '')}" if len(g_slots) > 1 else ""
        picks_n = len(g.get("selected_models") or [])
        picks_note = f" · {picks_n} picked" if picks_n else ""
        lines.append(
            f"{i}. {g['emoji']} {g['label']} ({g_claimed}/{len(g_slots)} lands · {g_placed} with 3D)\n"
            f"   Size: {g['size_note']}\n"
            f"   Source: {src_lbl}{var_lbl}{picks_note}"
        )

    lines.append("")
    lines.append(
        "Tap a group below to generate custom 3D models, search SPRAY.LAND's libraries, "
        "or reuse models you've already placed — using 1 model, a mix of 2, or a unique model per land!"
    )

    rows: List[List[Dict[str, str]]] = []
    g_btns = [
        {"text": f"{g['emoji']} {i}. {g['label'][:15]}", "callback_data": f"spl:pjg:{proj_id}:{i-1}"}
        for i, g in enumerate(groups, 1)
    ]
    for k in range(0, len(g_btns), 2):
        rows.append(g_btns[k : k + 2])

    rows.append([
        {"text": "✨ Custom 3D for All", "callback_data": f"spl:pja:{proj_id}:gen"},
        {"text": "📚 Library for All", "callback_data": f"spl:pja:{proj_id}:lib"},
    ])
    rows.append([
        {"text": "♻️ Reuse My Models", "callback_data": f"spl:pja:{proj_id}:own"},
        {"text": "🗺️ Land Links", "callback_data": f"spl:pjmap:{proj_id}"},
    ])
    maint_row: List[Dict[str, str]] = [
        {"text": "🏷️ Names & Descs", "callback_data": f"spl:pjmeta:{proj_id}"},
        {"text": "📏 Maximize Sizes", "callback_data": f"spl:pjvol:{proj_id}"},
    ]
    rows.append(maint_row)
    if missing_lands > 0:
        rows.append([
            {"text": f"➕ Claim Remaining ({missing_lands} open)", "callback_data": f"spl:pjclm:{proj_id}"},
            {"text": "🔄 Refresh Status", "callback_data": f"spl:pjsync:{proj_id}"},
        ])
    else:
        rows.append([
            {"text": "🔄 Refresh Status", "callback_data": f"spl:pjsync:{proj_id}"},
        ])
    return ("\n".join(lines), rows)


def build_group_card(
    proj_id: str,
    group_idx: int,
    *,
    state_dir: Optional[Path] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    proj = load_project(proj_id, state_dir)
    if not proj:
        return ("❌ That project plan is no longer available.", [])
    groups = proj.get("groups") or []
    if group_idx < 0 or group_idx >= len(groups):
        return ("❌ Group not found.", [])

    g = groups[group_idx]
    slots = g.get("lands") or []
    claimed_cnt = sum(1 for s in slots if s.get("claimed"))
    placed_cnt = sum(1 for s in slots if int(s.get("sculptureCount") or 0) > 0)
    src = g.get("source_mode", "undecided")
    var = g.get("variety_mode", "one" if len(slots) == 1 else "unique")
    picks = g.get("selected_models") or []

    names_preview = ", ".join(
        f"{s['name']} ({int(round(s['targetHeightFt']))}ft)" if s.get("targetHeightFt") else s["name"]
        for s in slots[:8]
    )
    if len(slots) > 8:
        names_preview += f" +{len(slots) - 8} more"

    lines = [
        f"{g['emoji']} {g['label']} — {proj['title']}",
        f"• Lands: {claimed_cnt} of {len(slots)} claimed · {placed_cnt} already have a 3D model",
        f"• Target Size: {g['size_note']}",
        f"• Spots: {names_preview}",
        f"• Model Source: {_SOURCE_LABELS.get(src, 'Not chosen yet')}",
    ]
    if len(slots) > 1:
        lines.append(f"• Variety: {_VARIETY_LABELS.get(var, var)}")
    if picks:
        pick_list = ", ".join(str(p.get("title") or "Model")[:28] for p in picks[:6])
        lines.append(f"• Picked ({len(picks)}): {pick_list}")
    if g.get("is_precision_obelisk"):
        lines.append("• Engraved Text: SPRAY LAND AR (stacked vertically, no spacing, mirror-reflective Open Sans Bold on all 4 sides)")
    elif placed_cnt > 0:
        lines.append(
            f"• Note: {placed_cnt} land(s) already have a 3D model — keep them as-is, or pick new model(s) below and tap Replace Existing to swap them out!"
        )

    lines.append("")
    lines.append("1️⃣ Choose where models come from, 2️⃣ choose how many models to mix, then tap the action button below:")

    def _mark(active: bool, txt: str) -> str:
        return f"✓ {txt}" if active else txt

    rows: List[List[Dict[str, str]]] = [
        [
            {"text": _mark(src == "gen", "✨ Custom 3D"), "callback_data": f"spl:pjsrc:{proj_id}:{group_idx}:gen"},
            {"text": _mark(src == "lib", "📚 Libraries"), "callback_data": f"spl:pjsrc:{proj_id}:{group_idx}:lib"},
            {"text": _mark(src == "own", "♻️ My Models"), "callback_data": f"spl:pjsrc:{proj_id}:{group_idx}:own"},
        ]
    ]
    if len(slots) > 1:
        rows.append([
            {"text": _mark(var == "one", "1️⃣ Same 1"), "callback_data": f"spl:pjvar:{proj_id}:{group_idx}:one"},
            {"text": _mark(var == "two", "2️⃣ Mix of 2"), "callback_data": f"spl:pjvar:{proj_id}:{group_idx}:two"},
            {"text": _mark(var == "unique", "🎲 Unique"), "callback_data": f"spl:pjvar:{proj_id}:{group_idx}:unique"},
        ])

    # Smart next-step button based on chosen source
    if g.get("is_precision_obelisk") and src in ("gen", "undecided"):
        rows.append([
            {"text": "🏛️ Preview Golden Obelisk Now", "callback_data": f"spl:pjobl:{proj_id}:{group_idx}"},
        ])
    elif src == "gen":
        rows.append([
            {"text": "🎨 Preview Rough Custom Concept", "callback_data": f"spl:pjgen:{proj_id}:{group_idx}"},
        ])
    elif src == "lib":
        rows.append([
            {"text": "📚 Browse Library Models", "callback_data": f"spl:pjlib:{proj_id}:{group_idx}:0"},
            {"text": "🔍 Search Keyword", "callback_data": f"spl:pjsq:{proj_id}:{group_idx}"},
        ])
    elif src == "own":
        rows.append([
            {"text": "♻️ Browse My Placed Models", "callback_data": f"spl:pjown:{proj_id}:{group_idx}:0"},
        ])

    needed = 1 if (len(slots) == 1 or var == "one") else (2 if var == "two" else 1)
    if picks and len(picks) >= needed and claimed_cnt > 0:
        empty_claimed = sum(1 for s in slots if s.get("claimed") and int(s.get("sculptureCount") or 0) == 0)
        if placed_cnt > 0:
            rows.append([
                {"text": f"🔄 Replace {placed_cnt} Existing", "callback_data": f"spl:pjrpk:{proj_id}:{group_idx}"},
                {
                    "text": f"🚀 Add to {empty_claimed} Empty" if empty_claimed > 0 else "➕ Add Alongside",
                    "callback_data": f"spl:pjgo:{proj_id}:{group_idx}:{'empty' if empty_claimed > 0 else 'all'}",
                },
            ])
            rows.append([
                {"text": "🧹 Clear Picks", "callback_data": f"spl:pjclr:{proj_id}:{group_idx}"},
            ])
        else:
            rows.append([
                {"text": f"🚀 Submit to {empty_claimed} Empty Land(s)", "callback_data": f"spl:pjgo:{proj_id}:{group_idx}:empty"},
                {"text": "🧹 Clear Picks", "callback_data": f"spl:pjclr:{proj_id}:{group_idx}"},
            ])
    elif picks:
        rows.append([
            {"text": f"Pick {needed - len(picks)} more model(s) above", "callback_data": f"spl:pj{'lib' if src == 'lib' else 'own'}:{proj_id}:{group_idx}:0"},
            {"text": "🧹 Clear Picks", "callback_data": f"spl:pjclr:{proj_id}:{group_idx}"},
        ])

    rows.append([
        {"text": "📍 Individual Lands", "callback_data": f"spl:pjls:{proj_id}:{group_idx}:0"},
        {"text": "⬅️ Back to Project", "callback_data": f"spl:pjhub:{proj_id}"},
    ])
    return ("\n".join(lines), rows)


def build_library_picker_card(
    proj_id: str,
    group_idx: int,
    *,
    page: int = 0,
    query: Optional[str] = None,
    force_search: bool = False,
    state_dir: Optional[Path] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    """Search SPRAY.LAND's 6 connected 3D libraries and present 1-tap Preview & Pick buttons."""
    proj = load_project(proj_id, state_dir)
    if not proj:
        return ("❌ Project not found.", [])
    g = proj["groups"][group_idx]
    q = (query or g.get("active_query") or g.get("default_query") or "tree").strip()
    if query:
        g["active_query"] = q
        force_search = True

    results = list(g.get("cached_lib_results") or [])
    if force_search or not results:
        sr = call_mcp_tool("search_3d_catalog", {"query": q, "limit": 24}, mode="agent", state_dir=state_dir, timeout=15.0)
        raw_items = ((sr.get("data") or {}).get("items") or (sr.get("data") or {}).get("results") or []) if sr.get("ok") else []
        results = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            cid = str(it.get("id") or it.get("catalogItemId") or "").strip()
            if not cid:
                continue
            src_key = str(it.get("source") or (cid.split(":", 1)[0] if ":" in cid else "")).lower()
            results.append({
                "kind": "catalog",
                "catalogItemId": cid,
                "title": str(it.get("title") or it.get("name") or "3D Model").strip()[:42],
                "sourceLabel": _REPO_FRIENDLY.get(src_key, str(it.get("sourceName") or "Library").strip()[:18]),
            })
        g["cached_lib_results"] = results
        g["source_mode"] = "lib"
        save_project(proj, state_dir)

    if not results:
        return (
            f"🔍 No library models matched \"{q}\". Tap Search Keyword to try another word, or switch to Custom 3D!",
            [
                [
                    {"text": "🔍 Search Keyword", "callback_data": f"spl:pjsq:{proj_id}:{group_idx}"},
                    {"text": "✨ Custom 3D Instead", "callback_data": f"spl:pjsrc:{proj_id}:{group_idx}:gen"},
                ],
                [{"text": "⬅️ Back to Group", "callback_data": f"spl:pjg:{proj_id}:{group_idx}"}],
            ],
        )

    per_page = 5
    max_page = max(0, (len(results) - 1) // per_page)
    page = max(0, min(page, max_page))
    chunk = results[page * per_page : (page + 1) * per_page]
    picked_ids = {p.get("catalogItemId") for p in (g.get("selected_models") or []) if p.get("catalogItemId")}

    var = g.get("variety_mode", "unique")
    lines = [
        f"📚 SPRAY.LAND Library — \"{q}\" ({g['label']})",
        f"• Showing {page * per_page + 1}–{page * per_page + len(chunk)} of {len(results)} · Picked: {len(g.get('selected_models') or [])} ({_VARIETY_LABELS.get(var, '')})",
        "",
    ]
    rows: List[List[Dict[str, str]]] = []
    for offset_i, item in enumerate(chunk):
        abs_idx = page * per_page + offset_i
        num = abs_idx + 1
        is_picked = item["catalogItemId"] in picked_ids
        mark = " ✅" if is_picked else ""
        lines.append(f"{num}. {item['title']} ({item['sourceLabel']}){mark}")
        short = item["title"][:14]
        rows.append([
            {"text": f"🖼️ Preview #{num}", "callback_data": f"spl:pjlpv:{proj_id}:{group_idx}:{abs_idx}"},
            {"text": f"{'✓ Picked' if is_picked else '✅ Pick'} {short}", "callback_data": f"spl:pjlpk:{proj_id}:{group_idx}:{abs_idx}"},
        ])

    nav: List[Dict[str, str]] = []
    if page > 0:
        nav.append({"text": "⏮️ Prev", "callback_data": f"spl:pjlib:{proj_id}:{group_idx}:{page - 1}"})
    if page < max_page:
        nav.append({"text": "⏭️ More", "callback_data": f"spl:pjlib:{proj_id}:{group_idx}:{page + 1}"})
    nav.append({"text": "🔍 New Word", "callback_data": f"spl:pjsq:{proj_id}:{group_idx}"})
    rows.append(nav)
    rows.append([
        {"text": "✅ Done / Back to Group", "callback_data": f"spl:pjg:{proj_id}:{group_idx}"},
    ])
    return ("\n".join(lines), rows)


def build_placed_picker_card(
    proj_id: str,
    group_idx: int,
    *,
    page: int = 0,
    force_refresh: bool = False,
    state_dir: Optional[Path] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    """List 3D models the user has ALREADY placed on their lands with 1-tap Pick buttons."""
    proj = load_project(proj_id, state_dir)
    if not proj:
        return ("❌ Project not found.", [])
    g = proj["groups"][group_idx]
    g["source_mode"] = "own"
    save_project(proj, state_dir)

    items = list_my_placed_models(force_refresh=force_refresh, state_dir=state_dir)
    if not items:
        return (
            "♻️ You don't have any placed 3D models available to reuse yet. Try Custom 3D or SPRAY.LAND Libraries!",
            [
                [
                    {"text": "✨ Custom 3D", "callback_data": f"spl:pjsrc:{proj_id}:{group_idx}:gen"},
                    {"text": "📚 Libraries", "callback_data": f"spl:pjsrc:{proj_id}:{group_idx}:lib"},
                ],
                [{"text": "⬅️ Back to Group", "callback_data": f"spl:pjg:{proj_id}:{group_idx}"}],
            ],
        )

    per_page = 5
    max_page = max(0, (len(items) - 1) // per_page)
    page = max(0, min(page, max_page))
    chunk = items[page * per_page : (page + 1) * per_page]
    picked_urls = {p.get("modelUrl") for p in (g.get("selected_models") or []) if p.get("modelUrl")}

    lines = [
        f"♻️ Your Already-Placed 3D Models ({g['label']})",
        f"• Showing {page * per_page + 1}–{page * per_page + len(chunk)} of {len(items)} · Picked: {len(g.get('selected_models') or [])}",
        "",
    ]
    rows: List[List[Dict[str, str]]] = []
    for offset_i, item in enumerate(chunk):
        abs_idx = page * per_page + offset_i
        num = abs_idx + 1
        is_picked = item["modelUrl"] in picked_urls
        mark = " ✅" if is_picked else ""
        lines.append(f"{num}. {item['title']} (from {item['landName']}){mark}")
        short = item["title"][:20]
        rows.append([
            {"text": f"{'✓ Picked' if is_picked else '✅ Pick'} #{num} {short}", "callback_data": f"spl:pjopk:{proj_id}:{group_idx}:{abs_idx}"},
        ])

    nav: List[Dict[str, str]] = []
    if page > 0:
        nav.append({"text": "⏮️ Prev", "callback_data": f"spl:pjown:{proj_id}:{group_idx}:{page - 1}"})
    if page < max_page:
        nav.append({"text": "⏭️ More", "callback_data": f"spl:pjown:{proj_id}:{group_idx}:{page + 1}"})
    nav.append({"text": "🔄 Rescan", "callback_data": f"spl:pjownr:{proj_id}:{group_idx}"})
    rows.append(nav)
    rows.append([
        {"text": "✅ Done / Back to Group", "callback_data": f"spl:pjg:{proj_id}:{group_idx}"},
    ])
    return ("\n".join(lines), rows)


def build_group_lands_card(
    proj_id: str,
    group_idx: int,
    *,
    page: int = 0,
    state_dir: Optional[Path] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    """List individual lands in a group so the user can jump straight to any single land."""
    proj = load_project(proj_id, state_dir)
    if not proj:
        return ("❌ Project not found.", [])
    g = proj["groups"][group_idx]
    slots = g.get("lands") or []
    per_page = 6
    max_page = max(0, (len(slots) - 1) // per_page)
    page = max(0, min(page, max_page))
    chunk = slots[page * per_page : (page + 1) * per_page]

    lines = [f"📍 {g['label']} — Individual Lands ({page * per_page + 1}–{page * per_page + len(chunk)} of {len(slots)})", ""]
    rows: List[List[Dict[str, str]]] = []
    for oi, s in enumerate(chunk):
        abs_i = page * per_page + oi
        st = "Claimed" if s.get("claimed") else "Not claimed yet"
        sc_txt = f" · {s['sculptureCount']} 3D" if int(s.get("sculptureCount") or 0) > 0 else " · empty"
        ht_txt = f" · target {int(round(s['targetHeightFt']))}ft" if s.get("targetHeightFt") else ""
        lines.append(f"{abs_i + 1}. {s['name']} ({st}{sc_txt if s.get('claimed') else ''}{ht_txt})\n   {s['description'][:95]}")
        row: List[Dict[str, str]] = []
        if s.get("claimed") and s.get("parcelId"):
            row.append({"text": f"🎨 Design {s['name'][:14]}", "callback_data": f"spl:solidify:{s['parcelId']}"})
            row.append({"text": "🔗 Open Land", "url": parcel_web_url(s["parcelId"])})
        if row:
            rows.append(row)

    nav: List[Dict[str, str]] = []
    if page > 0:
        nav.append({"text": "⏮️ Prev", "callback_data": f"spl:pjls:{proj_id}:{group_idx}:{page - 1}"})
    if page < max_page:
        nav.append({"text": "⏭️ More", "callback_data": f"spl:pjls:{proj_id}:{group_idx}:{page + 1}"})
    if nav:
        rows.append(nav)
    rows.append([{"text": "⬅️ Back to Group", "callback_data": f"spl:pjg:{proj_id}:{group_idx}"}])
    return ("\n".join(lines), rows)


def build_project_links_card(
    proj_id: str,
    *,
    state_dir: Optional[Path] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    proj = load_project(proj_id, state_dir)
    if not proj:
        return ("❌ Project not found.", [])
    lines = [f"🗺️ {proj['title']} — Live Land Links", ""]
    for g in proj.get("groups") or []:
        lines.append(f"{g['emoji']} {g['label']}:")
        for s in g.get("lands") or []:
            if s.get("claimed") and s.get("parcelId"):
                lines.append(f"• {s['name']} — {parcel_web_url(s['parcelId'])}")
            else:
                lines.append(f"• {s['name']} — waiting to be claimed")
        lines.append("")
    return (
        "\n".join(lines).strip(),
        [[{"text": "⬅️ Back to Project", "callback_data": f"spl:pjhub:{proj_id}"}]],
    )


def toggle_library_pick(proj_id: str, group_idx: int, item_idx: int, *, state_dir: Optional[Path] = None) -> Tuple[bool, str]:
    proj = load_project(proj_id, state_dir)
    if not proj:
        return False, "Project not found."
    g = proj["groups"][group_idx]
    res = g.get("cached_lib_results") or []
    if item_idx < 0 or item_idx >= len(res):
        return False, "Item expired — refresh list."
    item = res[item_idx]
    picks = list(g.get("selected_models") or [])
    existing = next((i for i, p in enumerate(picks) if p.get("catalogItemId") == item["catalogItemId"]), None)
    if existing is not None:
        picks.pop(existing)
        msg = f"Removed {item['title']}"
    else:
        var = g.get("variety_mode", "unique")
        if var == "one":
            picks = [item]
        elif var == "two" and len(picks) >= 2:
            picks = picks[1:] + [item]
        else:
            picks.append(item)
        msg = f"Picked {item['title']} ({len(picks)} selected)"
    g["selected_models"] = picks
    save_project(proj, state_dir)
    return True, msg


def toggle_placed_pick(proj_id: str, group_idx: int, item_idx: int, *, state_dir: Optional[Path] = None) -> Tuple[bool, str]:
    proj = load_project(proj_id, state_dir)
    if not proj:
        return False, "Project not found."
    items = list_my_placed_models(state_dir=state_dir)
    if item_idx < 0 or item_idx >= len(items):
        return False, "Model list refreshed — pick again."
    item = items[item_idx]
    g = proj["groups"][group_idx]
    picks = list(g.get("selected_models") or [])
    existing = next((i for i, p in enumerate(picks) if p.get("modelUrl") == item["modelUrl"]), None)
    if existing is not None:
        picks.pop(existing)
        msg = f"Removed {item['title']}"
    else:
        var = g.get("variety_mode", "unique")
        if var == "one":
            picks = [item]
        elif var == "two" and len(picks) >= 2:
            picks = picks[1:] + [item]
        else:
            picks.append(item)
        msg = f"Picked {item['title']} ({len(picks)} selected)"
    g["selected_models"] = picks
    save_project(proj, state_dir)
    return True, msg


# ---------------------------------------------------------------------------
# Precision Obelisk Preview + Safe Paced Batch Placement
# ---------------------------------------------------------------------------

def preview_project_obelisk(
    proj_id: str,
    group_idx: int = 0,
    *,
    send_tg: bool = True,
    offline: bool = False,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Generate & send the precision 4-sided stacked-text Golden Obelisk 3-angle preview!"""
    proj = load_project(proj_id, state_dir)
    if not proj:
        return {"ok": False, "error": "Project not found."}
    g = proj["groups"][group_idx]
    slot = (g.get("lands") or [{}])[0]
    parcel_id = str(slot.get("parcelId") or "").strip()
    if not parcel_id:
        return {"ok": False, "error": "Center land is not claimed yet."}

    from spray_models3d import stage_custom_generated_preview

    return stage_custom_generated_preview(
        prompt=str(g.get("custom_prompt") or "golden obelisk with stacked reflective text"),
        parcel_id=parcel_id,
        title=str(slot.get("name") or "Obelisk"),
        description=str(slot.get("description") or "Monumental golden obelisk with stacked mirror-reflective letters on all four sides."),
        max_height_m=float(slot.get("targetHeightM") or 12.0),
        style_hint=str(g.get("custom_theme") or "24k gold satin shaft with mirror-gold letters"),
        offline=offline,
        send_tg=send_tg,
        state_dir=state_dir,
    )


def submit_group_models(
    proj_id: str,
    group_idx: int,
    *,
    only_empty: bool = True,
    pace_s: float = ART_PUBLISH_PACE_S,
    mode: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Place picked library or reused models across a project group with safe >=11.5s pacing
    (never tripping SPRAY.LAND's 10s publish cooldown), scaling each item to the land's
    target height, and always reminding the user to confirm transactions on their other device!
    """
    proj = load_project(proj_id, state_dir)
    if not proj:
        return {"ok": False, "error": "Project not found."}
    g = proj["groups"][group_idx]
    picks = list(g.get("selected_models") or [])
    if not picks:
        return {"ok": False, "error": "Pick at least one model first."}

    use_mode = mode or ("owner" if get_owner_pairing(state_dir) else "agent")
    slots = [s for s in (g.get("lands") or []) if s.get("claimed") and s.get("parcelId")]
    targets = [s for s in slots if (int(s.get("sculptureCount") or 0) == 0)] if only_empty else slots
    if not targets:
        targets = slots

    # Measure base height of each picked model once so scaling matches requested feet accurately!
    base_heights: Dict[str, float] = {}
    for pk in picks:
        key = str(pk.get("catalogItemId") or pk.get("modelUrl") or "")
        if key in base_heights:
            continue
        vargs: Dict[str, Any] = {"parcelId": targets[0]["parcelId"], "modelScale": 1.0}
        if pk.get("catalogItemId"):
            vargs["catalogItemId"] = pk["catalogItemId"]
        elif pk.get("modelUrl"):
            vargs["modelUrl"] = pk["modelUrl"]
            vargs["modelFormat"] = pk.get("modelFormat") or "glb"
        vr = call_mcp_tool("validate_3d_model_url", vargs, mode=use_mode, state_dir=state_dir, timeout=15.0)
        dims = ((vr.get("data") or {}).get("dimensions") or (vr.get("data") or {}).get("dimensionsMeters")) if vr.get("ok") else None
        if isinstance(dims, list) and len(dims) == 3 and float(dims[1] or 0) > 0.05:
            base_heights[key] = float(dims[1])
        elif isinstance(dims, dict) and float(dims.get("y") or dims.get("height") or 0) > 0.05:
            base_heights[key] = float(dims.get("y") or dims.get("height"))
        else:
            base_heights[key] = 1.0

    submitted: List[str] = []
    failed: List[str] = []
    needs_confirm = False

    for i, s in enumerate(targets):
        pk = picks[i % len(picks)]
        key = str(pk.get("catalogItemId") or pk.get("modelUrl") or "")
        bh = base_heights.get(key, 1.0)
        want_h = float(s.get("targetHeightM") or 3.0)
        scale_val = round(max(0.2, min(40.0, want_h / max(bh, 0.1))), 3)

        margs: Dict[str, Any] = {
            "parcelId": s["parcelId"],
            "title": sanitize_title(s["name"], fallback="Model"),
            "description": sanitize_description(s["description"]),
            "modelScale": scale_val,
            "modelRotationY": round(math.radians((i * 47) % 360), 6),
            "anchorOffset": {"x": 0.0, "y": 0.0, "z": 0.0},
        }
        if pk.get("catalogItemId"):
            margs["catalogItemId"] = pk["catalogItemId"]
        else:
            margs["modelUrl"] = pk["modelUrl"]
            margs["modelFormat"] = pk.get("modelFormat") or "glb"

        if i > 0 and pace_s > 0:
            time.sleep(pace_s)

        r = submit_mcp_with_self_heal("load_3d_model_on_land", margs, mode=use_mode, state_dir=state_dir, timeout=60.0)
        if not r.get("ok") and r.get("http_status") == 429 and "wait" in str(r.get("error") or "").lower():
            time.sleep(max(11.0, pace_s))
            r = submit_mcp_with_self_heal("load_3d_model_on_land", margs, mode=use_mode, state_dir=state_dir, timeout=60.0)

        if r.get("ok"):
            submitted.append(f"{s['name']} ({int(round(s.get('targetHeightFt') or 0))}ft)")
            rd = r.get("data") if isinstance(r.get("data"), dict) else {}
            from spray_models3d import is_pending_signature_response

            if is_pending_signature_response(rd):
                needs_confirm = True
            else:
                s["sculptureCount"] = int(s.get("sculptureCount") or 0) + 1
        else:
            failed.append(s["name"])

    save_project(proj, state_dir)
    lines = [f"📲 {g['label']} — Submitted!" if needs_confirm else f"✅ {g['label']} — Placed Live!"]
    if submitted:
        lines.append(f"• {'Queued for approval' if needs_confirm else 'Placed live'} ({len(submitted)}): {', '.join(submitted)}")
    if failed:
        lines.append(f"• Skipped / try again ({len(failed)}): {', '.join(failed)}")
    lines.append("")
    if needs_confirm:
        lines.append("📲 Important: Open SPRAY.LAND on your other device (phone or signed-in browser), tap the Pairing / Approvals menu at the top, and tap Approve All to put them live on your lands!")
    else:
        lines.append("✅ All models above are already live on SPRAY.LAND — no extra confirmation needed!")
    return {
        "ok": bool(submitted),
        "submitted": submitted,
        "failed": failed,
        "requiresConfirmation": needs_confirm,
        "card": "\n".join(lines),
    }


def build_replace_confirm_card(
    proj_id: str,
    group_idx: int,
    *,
    state_dir: Optional[Path] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    """Build a clear plain-English confirmation screen before replacing existing models in a group."""
    proj = load_project(proj_id, state_dir)
    if not proj:
        return ("❌ That project plan is no longer available.", [])
    groups = proj.get("groups") or []
    if group_idx < 0 or group_idx >= len(groups):
        return ("❌ Group not found.", [])

    g = groups[group_idx]
    picks = list(g.get("selected_models") or [])
    slots = [s for s in (g.get("lands") or []) if s.get("claimed") and s.get("parcelId")]
    with_existing = [s for s in slots if int(s.get("sculptureCount") or 0) > 0]
    if not picks:
        return (
            "Pick at least one replacement model first (via Custom 3D, Libraries, or My Models).",
            [[{"text": "⬅️ Back to Group", "callback_data": f"spl:pjg:{proj_id}:{group_idx}"}]],
        )

    target_list = slots if slots else with_existing
    land_names = ", ".join(s["name"] for s in target_list[:10])
    if len(target_list) > 10:
        land_names += f" +{len(target_list) - 10} more"
    pick_names = ", ".join(str(p.get("title") or "Model")[:30] for p in picks[:6])
    var_lbl = _VARIETY_LABELS.get(g.get("variety_mode", "unique"), "")

    lines = [
        f"🔄 Confirm Replace Existing — {g['label']}",
        f"• Lands to update ({len(target_list)}): {land_names}",
        f"• Existing models to swap out: {len(with_existing)} land(s)",
        f"• New model(s): {pick_names}" + (f" ({var_lbl})" if var_lbl and len(target_list) > 1 else ""),
        f"• Target size: {g['size_note']}",
        "",
        "Each older model will be swapped in-place when possible (or removed and replaced automatically with safe pacing).",
        "📲 You'll confirm the transactions on your other device (phone or browser) before anything changes live.",
    ]
    rows = [
        [
            {"text": f"✅ Yes, Replace All {len(target_list)}", "callback_data": f"spl:pjrep:{proj_id}:{group_idx}"},
            {"text": "↩️ Cancel", "callback_data": f"spl:pjg:{proj_id}:{group_idx}"},
        ],
    ]
    return ("\n".join(lines), rows)


def replace_group_models(
    proj_id: str,
    group_idx: int,
    *,
    pace_s: float = ART_PUBLISH_PACE_S,
    mode: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Swap out existing 3D models on every claimed land in a group with the user's newly picked model(s).
    Prefers single-signature in-place replacement via load_3d_model_on_land(sculptureId=...), and
    automatically falls back to delete_land_sculpture + fresh load_3d_model_on_land if in-place is rejected
    (for example when the earlier model was minted by the autonomous agent wallet).
    """
    proj = load_project(proj_id, state_dir)
    if not proj:
        return {"ok": False, "error": "Project not found."}
    groups = proj.get("groups") or []
    if group_idx < 0 or group_idx >= len(groups):
        return {"ok": False, "error": "Group not found."}
    g = groups[group_idx]
    picks = list(g.get("selected_models") or [])
    if not picks:
        return {"ok": False, "error": "Pick at least one replacement model first."}

    use_mode = mode or ("owner" if get_owner_pairing(state_dir) else "agent")
    targets = [s for s in (g.get("lands") or []) if s.get("claimed") and s.get("parcelId")]
    if not targets:
        return {"ok": False, "error": "No claimed lands in this group yet."}

    # Measure base height of each picked model once for accurate target scaling
    base_heights: Dict[str, float] = {}
    for pk in picks:
        key = str(pk.get("catalogItemId") or pk.get("modelUrl") or "")
        if key in base_heights:
            continue
        vargs: Dict[str, Any] = {"parcelId": targets[0]["parcelId"], "modelScale": 1.0}
        if pk.get("catalogItemId"):
            vargs["catalogItemId"] = pk["catalogItemId"]
        elif pk.get("modelUrl"):
            vargs["modelUrl"] = pk["modelUrl"]
            vargs["modelFormat"] = pk.get("modelFormat") or "glb"
        vr = call_mcp_tool("validate_3d_model_url", vargs, mode=use_mode, state_dir=state_dir, timeout=15.0)
        dims = ((vr.get("data") or {}).get("dimensions") or (vr.get("data") or {}).get("dimensionsMeters")) if vr.get("ok") else None
        if isinstance(dims, list) and len(dims) == 3 and float(dims[1] or 0) > 0.05:
            base_heights[key] = float(dims[1])
        elif isinstance(dims, dict) and float(dims.get("y") or dims.get("height") or 0) > 0.05:
            base_heights[key] = float(dims.get("y") or dims.get("height"))
        else:
            base_heights[key] = 1.0

    replaced_in_place: List[str] = []
    swapped_rebuilt: List[str] = []
    added_new: List[str] = []
    removed_old_count = 0
    failed: List[str] = []
    needs_confirm = False

    def _check_pending(resp: Dict[str, Any]) -> bool:
        from spray_models3d import is_pending_signature_response

        return is_pending_signature_response(resp.get("data"))

    def _call_load(margs: Dict[str, Any]) -> Dict[str, Any]:
        r = submit_mcp_with_self_heal("load_3d_model_on_land", margs, mode=use_mode, state_dir=state_dir, timeout=60.0)
        if not r.get("ok") and r.get("http_status") == 429 and "wait" in str(r.get("error") or "").lower():
            time.sleep(max(11.0, pace_s))
            r = submit_mcp_with_self_heal("load_3d_model_on_land", margs, mode=use_mode, state_dir=state_dir, timeout=60.0)
        return r

    for i, s in enumerate(targets):
        pid = s["parcelId"]
        pk = picks[i % len(picks)]
        key = str(pk.get("catalogItemId") or pk.get("modelUrl") or "")
        bh = base_heights.get(key, 1.0)
        want_h = float(s.get("targetHeightM") or 3.0)
        scale_val = round(max(0.2, min(40.0, want_h / max(bh, 0.1))), 3)

        # Fetch current sculptures on this land so we know exact IDs to replace/remove
        gl = call_mcp_tool("get_land", {"parcelId": pid}, mode=use_mode, state_dir=state_dir, timeout=12.0)
        existing_scs = []
        if gl.get("ok") and isinstance(gl.get("data"), dict):
            existing_scs = [sc for sc in (gl["data"].get("sculptures") or []) if isinstance(sc, dict) and sc.get("id")]

        base_args: Dict[str, Any] = {
            "parcelId": pid,
            "title": sanitize_title(s["name"], fallback="Model"),
            "description": sanitize_description(s["description"]),
            "modelScale": scale_val,
            "modelRotationY": round(math.radians((i * 47) % 360), 6),
            "anchorOffset": {"x": 0.0, "y": 0.0, "z": 0.0},
        }
        if pk.get("catalogItemId"):
            base_args["catalogItemId"] = pk["catalogItemId"]
        else:
            base_args["modelUrl"] = pk["modelUrl"]
            base_args["modelFormat"] = pk.get("modelFormat") or "glb"

        if i > 0 and pace_s > 0:
            time.sleep(pace_s)

        if existing_scs:
            primary_id = str(existing_scs[0]["id"])
            # 1) Try atomic single-signature in-place replacement first
            in_place_args = dict(base_args, sculptureId=primary_id)
            r_in = _call_load(in_place_args)
            if r_in.get("ok"):
                replaced_in_place.append(s["name"])
                if _check_pending(r_in):
                    needs_confirm = True
                # Clean up any extra duplicate sculptures on this land if present
                for extra in existing_scs[1:]:
                    dr = call_mcp_tool("delete_land_sculpture", {"sculptureId": str(extra["id"])}, mode=use_mode, state_dir=state_dir, timeout=15.0)
                    if dr.get("ok"):
                        removed_old_count += 1
                        if _check_pending(dr):
                            needs_confirm = True
                    time.sleep(0.35 if pace_s > 0 else 0.0)
                continue

            # 2) Fallback: delete old sculpture(s) and submit fresh replacement model
            for old_sc in existing_scs:
                dr = call_mcp_tool("delete_land_sculpture", {"sculptureId": str(old_sc["id"])}, mode=use_mode, state_dir=state_dir, timeout=15.0)
                if dr.get("ok"):
                    removed_old_count += 1
                    if _check_pending(dr):
                        needs_confirm = True
                time.sleep(0.4 if pace_s > 0 else 0.0)

            r_new = _call_load(base_args)
            if r_new.get("ok"):
                swapped_rebuilt.append(s["name"])
                if _check_pending(r_new):
                    needs_confirm = True
                else:
                    s["sculptureCount"] = 1
            else:
                failed.append(s["name"])
        else:
            r_add = _call_load(base_args)
            if r_add.get("ok"):
                added_new.append(s["name"])
                if _check_pending(r_add):
                    needs_confirm = True
                else:
                    s["sculptureCount"] = int(s.get("sculptureCount") or 0) + 1
            else:
                failed.append(s["name"])

    save_project(proj, state_dir)
    total_ok = len(replaced_in_place) + len(swapped_rebuilt) + len(added_new)
    lines = [f"🔄 {g['label']} — Replacement Queued!" if needs_confirm else f"🔄 {g['label']} — Replaced!"]
    if replaced_in_place:
        lines.append(f"• Replaced in place ({len(replaced_in_place)}): {', '.join(replaced_in_place)}")
    if swapped_rebuilt:
        lines.append(f"• Removed old & submitted new ({len(swapped_rebuilt)}): {', '.join(swapped_rebuilt)}")
    if added_new:
        lines.append(f"• Added to empty lands ({len(added_new)}): {', '.join(added_new)}")
    if removed_old_count and not swapped_rebuilt:
        lines.append(f"• Extra older models queued for removal: {removed_old_count}")
    if failed:
        lines.append(f"• Skipped / try again ({len(failed)}): {', '.join(failed)}")
    lines.append("")
    lines.append("📲 Important: Open SPRAY.LAND on your other device (phone or signed-in browser) and confirm each transaction so the new models replace the old ones live!")
    return {
        "ok": total_ok > 0,
        "replaced_in_place": replaced_in_place,
        "swapped_rebuilt": swapped_rebuilt,
        "added_new": added_new,
        "removed_old_count": removed_old_count,
        "failed": failed,
        "requiresConfirmation": needs_confirm,
        "card": "\n".join(lines),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND Guided Multi-Land Project Planner")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ts = sub.add_parser("seed-times-square", help="Create/refresh the Times Square 20-land diamond project")
    p_ts.add_argument("--notify", action="store_true")
    p_ts.add_argument("--offline", action="store_true")

    p_h = sub.add_parser("hub", help="Show or send a project hub card")
    p_h.add_argument("--project", default="prj_ts_diamond")
    p_h.add_argument("--notify", action="store_true")
    p_h.add_argument("--sync", action="store_true")

    p_ob = sub.add_parser("preview-obelisk", help="Generate & send the Times Square Golden Obelisk 3-angle preview")
    p_ob.add_argument("--project", default="prj_ts_diamond")
    p_ob.add_argument("--no-tg", action="store_true")

    p_m = sub.add_parser("fix-metadata", help="Queue single-word names & fitting descriptions")
    p_m.add_argument("--project", default="prj_ts_diamond")

    p_v = sub.add_parser("max-volumes", help="Queue maximum non-overlapping volumes (28x18x250m)")
    p_v.add_argument("--project", default="prj_ts_diamond")

    p_c = sub.add_parser("claim-remaining", help="Claim remaining open diamond lands")
    p_c.add_argument("--project", default="prj_ts_diamond")

    p_own = sub.add_parser("my-models", help="List reusable 3D models already placed on your lands")
    p_own.add_argument("--refresh", action="store_true")

    args = parser.parse_args()
    if args.cmd == "seed-times-square":
        proj = seed_times_square_project(offline=args.offline)
        txt, rows = build_project_hub_card(proj["project_id"])
        if args.notify:
            send_telegram(txt, inline_rows=rows)
        print(txt)
        return 0
    if args.cmd == "hub":
        proj = load_project(args.project)
        if proj and args.sync:
            sync_project_with_live_lands(proj)
        txt, rows = build_project_hub_card(args.project)
        if args.notify:
            send_telegram(txt, inline_rows=rows)
        print(txt)
        return 0
    if args.cmd == "preview-obelisk":
        res = preview_project_obelisk(args.project, send_tg=not args.no_tg)
        print(json.dumps({k: v for k, v in res.items() if k != "draft"}, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "fix-metadata":
        res = fix_project_land_metadata(args.project)
        print(res.get("card") or json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "max-volumes":
        res = maximize_project_land_volumes(args.project)
        print(res.get("card") or json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "claim-remaining":
        res = claim_remaining_project_lands(args.project)
        print(res.get("card") or json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "my-models":
        items = list_my_placed_models(force_refresh=args.refresh)
        print(json.dumps({"count": len(items), "items": items}, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
