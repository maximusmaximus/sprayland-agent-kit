#!/usr/bin/env python3
"""
spray_scout.py — Verified Wide-Open Populated Area Land Finder (SF Outward),
Inline 1-Tap Claim & Auto-Claim Queue ("Approve & Keep Going").

Strict Zero-Assumption Rules:
1. NEVER fabricates `https://spray.land/?lat=...&lng=...` URLs — spray.land only opens
   CLAIMED/EXISTING parcels via `https://spray.land/?land=<parcelId>`.
2. For unclaimed open spots, shows Google Maps link + verified open `parcelId` from
   live `scout_lands` (`status == "open"`, `claimableFree == True`).
3. The instant a land is claimed (or already exists as dormant/awakened), ALWAYS gives
   its real verified `https://spray.land/?land=<parcelId>` URL + Google Maps directions.
4. Walks curated populated wide-open plazas, parks & waterfronts starting in San Francisco
   and expanding outward ring-by-ring (SF -> Bay Area -> California -> US -> Global).
5. Supports inline working buttons (`✅ Claim This Spot`, `🚀 Approve & Keep Going`,
   `⏭️ Next Wide Area`, `🧭 View on Maps`, `🔗 Pair Account (GLP)`).
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from spray_confirm import get_state_dir, mint_token, verify_and_consume
from spray_http import (
    call_mcp_tool,
    get_owner_pairing,
    http_request_json,
    maps_url,
    parcel_web_url,
)
from spray_notify import send_telegram

# Populated wide-open walkable plazas, parks & waterfront promenades: SF -> outward
POPULATED_OPEN_PLAZAS: List[Dict[str, Any]] = [
    # Ring 1: San Francisco
    {"ring": "San Francisco", "name": "Embarcadero & Ferry Building Plaza", "city": "San Francisco, CA", "lat": 37.7955, "lng": -122.3937, "note": "Wide open waterfront promenade with heavy daily foot traffic"},
    {"ring": "San Francisco", "name": "Dolores Park Main Meadow", "city": "San Francisco, CA", "lat": 37.7596, "lng": -122.4269, "note": "Expansive open sunny lawn overlooking the SF skyline"},
    {"ring": "San Francisco", "name": "Civic Center Plaza", "city": "San Francisco, CA", "lat": 37.7793, "lng": -122.4165, "note": "Large flat pedestrian plaza in front of City Hall"},
    {"ring": "San Francisco", "name": "Yerba Buena Gardens Esplanade", "city": "San Francisco, CA", "lat": 37.7851, "lng": -122.4024, "note": "Open downtown lawn & arts terrace beside SFMOMA"},
    {"ring": "San Francisco", "name": "Golden Gate Park Music Concourse", "city": "San Francisco, CA", "lat": 37.7706, "lng": -122.4683, "note": "Wide open museum courtyard between de Young & Cal Academy"},
    {"ring": "San Francisco", "name": "Crissy Field East Beach Meadow", "city": "San Francisco, CA", "lat": 37.8044, "lng": -122.4566, "note": "Open bayfront park facing the Golden Gate Bridge"},
    {"ring": "San Francisco", "name": "Union Square Plaza", "city": "San Francisco, CA", "lat": 37.7880, "lng": -122.4075, "note": "High-traffic open central SF plaza"},
    {"ring": "San Francisco", "name": "Thrive City / Chase Center Plaza", "city": "San Francisco, CA", "lat": 37.7680, "lng": -122.3877, "note": "Wide open Mission Bay gathering plaza"},
    # Ring 2: Greater Bay Area (outward from SF)
    {"ring": "Bay Area", "name": "Lake Merritt Pergola & Lawn", "city": "Oakland, CA", "lat": 37.8099, "lng": -122.2546, "note": "Wide open lakeside walkway & lawn"},
    {"ring": "Bay Area", "name": "Sproul & Campanile Esplanade", "city": "Berkeley, CA", "lat": 37.8696, "lng": -122.2591, "note": "Wide open campus plaza with nonstop foot traffic"},
    {"ring": "Bay Area", "name": "Gabrielson Waterfront Park", "city": "Sausalito, CA", "lat": 37.8576, "lng": -122.4793, "note": "Open bayfront park by the ferry landing"},
    {"ring": "Bay Area", "name": "Stanford Main Oval Lawn", "city": "Palo Alto, CA", "lat": 37.4292, "lng": -122.1695, "note": "Huge open green oval framing Main Quad"},
    {"ring": "Bay Area", "name": "Plaza de Cesar Chavez", "city": "San Jose, CA", "lat": 37.3335, "lng": -121.8901, "note": "Wide open downtown park & event plaza"},
    {"ring": "Bay Area", "name": "Main Beach & Boardwalk Plaza", "city": "Santa Cruz, CA", "lat": 36.9641, "lng": -122.0177, "note": "Open beachfront promenade with heavy visitor traffic"},
    # Ring 3: California (outward from Bay Area)
    {"ring": "California", "name": "Capitol Park West Steps Plaza", "city": "Sacramento, CA", "lat": 38.5766, "lng": -121.4944, "note": "Wide open civic promenade & lawn"},
    {"ring": "California", "name": "Congress Avenue Plaza", "city": "Austin, TX", "lat": 39.7285, "lng": -121.8375, "note": "Open central square next to Chico State"},
    {"ring": "California", "name": "Grand Park Civic Lawn", "city": "Los Angeles, CA", "lat": 34.0563, "lng": -118.2468, "note": "Wide open terraced park in Downtown LA"},
    {"ring": "California", "name": "Santa Monica Pier & Palisades Park", "city": "Santa Monica, CA", "lat": 34.0101, "lng": -118.4962, "note": "Open oceanfront bluff & plaza"},
    {"ring": "California", "name": "Balboa Park Plaza de Panama", "city": "San Diego, CA", "lat": 32.7314, "lng": -117.1505, "note": "Expansive pedestrian arts & museum plaza"},
    # Ring 4: West Coast, US & Global
    {"ring": "West Coast", "name": "Pioneer Courthouse Square", "city": "Portland, OR", "lat": 45.5189, "lng": -122.6793, "note": "Open brick living-room plaza in downtown Portland"},
    {"ring": "West Coast", "name": "Olympic Sculpture Park & Waterfront", "city": "Seattle, WA", "lat": 47.6166, "lng": -122.3553, "note": "Wide open waterfront sculpture meadow"},
    {"ring": "US Cities", "name": "Auditorium Shores Meadow", "city": "Austin, TX", "lat": 30.2636, "lng": -97.7528, "note": "Wide open lakeside park facing downtown Austin"},
    {"ring": "US Cities", "name": "Millennium Park Great Lawn", "city": "Chicago, IL", "lat": 41.8826, "lng": -87.6226, "note": "Iconic open downtown plaza & lawn"},
    {"ring": "US Cities", "name": "Washington Square Plaza", "city": "New York, NY", "lat": 40.7308, "lng": -73.9973, "note": "Vibrant wide-open Greenwich Village plaza"},
    {"ring": "Global", "name": "Yoyogi Park Central Meadow", "city": "Tokyo, Japan", "lat": 35.6717, "lng": 139.6949, "note": "Huge open urban lawn beside Harajuku"},
    {"ring": "Global", "name": "Southbank Riverside Walkway", "city": "London, UK", "lat": 51.5064, "lng": -0.1165, "note": "Wide open Thames riverside promenade"},
]


def _zones_file(state_dir: Optional[Path] = None) -> Path:
    return get_state_dir(state_dir) / "pinned_zones.json"


def _watched_file(state_dir: Optional[Path] = None) -> Path:
    return get_state_dir(state_dir) / "watched_lands.json"


def _cursor_file(state_dir: Optional[Path] = None) -> Path:
    return get_state_dir(state_dir) / "scout_cursor.json"


def _candidates_dir(state_dir: Optional[Path] = None) -> Path:
    d = get_state_dir(state_dir) / "scout_candidates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _atomic_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".sc_tmp_{os.getpid()}_{secrets.token_hex(4)}.json"
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_pinned_zones(state_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    p = _zones_file(state_dir)
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, list) and d:
                return d
        except Exception:
            pass
    return [
        {"name": f"{z['city']} — {z['name']}", "lat": z["lat"], "lng": z["lng"], "radius": 1500}
        for z in POPULATED_OPEN_PLAZAS[:6]
    ]


def save_pinned_zones(zones: List[Dict[str, Any]], state_dir: Optional[Path] = None) -> None:
    _atomic_write(_zones_file(state_dir), zones)


def load_scout_cursor(state_dir: Optional[Path] = None) -> int:
    p = _cursor_file(state_dir)
    if p.exists():
        try:
            return int(json.loads(p.read_text(encoding="utf-8")).get("plaza_index", 0))
        except Exception:
            pass
    return 0


def save_scout_cursor(idx: int, state_dir: Optional[Path] = None) -> None:
    _atomic_write(_cursor_file(state_dir), {"plaza_index": int(idx) % len(POPULATED_OPEN_PLAZAS), "updated_at": int(time.time())})


def load_watched_lands(state_dir: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    p = _watched_file(state_dir)
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def save_watched_lands(watched: Dict[str, Dict[str, Any]], state_dir: Optional[Path] = None) -> None:
    _atomic_write(_watched_file(state_dir), watched)


def track_land(
    parcel_id: str,
    *,
    name: str = "",
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    status: str = "dormant",
    lease_expires_at: str = "",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    watched = load_watched_lands(state_dir)
    existing = watched.get(parcel_id, {})
    rec = {
        "parcelId": parcel_id,
        "name": name or existing.get("name") or parcel_id,
        "lat": lat if lat is not None else existing.get("lat"),
        "lng": lng if lng is not None else existing.get("lng"),
        "status": status or existing.get("status") or "dormant",
        "leaseExpiresAt": lease_expires_at or existing.get("leaseExpiresAt") or "",
        "url": parcel_web_url(parcel_id),
        "updatedAt": int(time.time()),
        "alerted18h": bool(existing.get("alerted18h", False)),
        "alerted6h": bool(existing.get("alerted6h", False)),
    }
    watched[parcel_id] = rec
    save_watched_lands(watched, state_dir)
    return rec


def geocode_place(query: str) -> Optional[Dict[str, Any]]:
    q = urllib.parse.quote(query.strip())
    url = f"https://nominatim.openstreetmap.org/search?q={q}&format=json&limit=1"
    code, resp, _ = http_request_json("GET", url, timeout=12.0)
    if code == 200 and isinstance(resp, list) and resp:
        hit = resp[0]
        return {
            "name": str(hit.get("display_name") or query).split(",")[0].strip(),
            "full_name": str(hit.get("display_name") or query),
            "lat": float(hit["lat"]),
            "lng": float(hit["lon"]),
        }
    return None


def hours_until_iso(iso_str: str) -> Optional[float]:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        return round(delta / 3600.0, 1)
    except Exception:
        return None


def enrich_land_item(item: Dict[str, Any]) -> Dict[str, Any]:
    """
    Enrich a parcel record cleanly with ZERO fabricated spray.land URLs:
    - Existing/claimed lands (`dormant`, `awakened`, or `stewardStatus` set): real `https://spray.land/?land=<parcelId>`
    - Unclaimed `open` spots: NO spray.land URL (cannot be visited until claimed!); Google Maps URL ONLY.
    """
    out = dict(item)
    pid = str(out.get("parcelId") or out.get("id") or "").strip()
    status = str(out.get("status") or out.get("stewardStatus") or "").lower()
    lat = out.get("lat") if out.get("lat") is not None else out.get("centerLat")
    lng = out.get("lng") if out.get("lng") is not None else out.get("centerLng")
    if lat is None and isinstance(out.get("bounds"), dict) and isinstance(out["bounds"].get("center"), list):
        lat, lng = out["bounds"]["center"][0], out["bounds"]["center"][1]

    if lat is not None and lng is not None:
        out["lat"] = round(float(lat), 6)
        out["lng"] = round(float(lng), 6)
        out["mapsUrl"] = maps_url(float(lat), float(lng))

    is_claimed_land = bool(pid) and status in ("dormant", "awakened", "claimed", "active")
    if is_claimed_land:
        out["spraylandUrl"] = out.get("shareUrl") or parcel_web_url(pid)
    else:
        out.pop("spraylandUrl", None)

    hrs = hours_until_iso(str(out.get("leaseExpiresAt") or ""))
    if hrs is not None:
        out["hoursRemaining"] = hrs
    return out


def save_candidate(cand: Dict[str, Any], state_dir: Optional[Path] = None) -> Dict[str, Any]:
    cid = cand.get("candidate_id") or f"c_{secrets.token_hex(4)}"
    cand = dict(cand)
    cand["candidate_id"] = cid
    cand["created_at"] = int(time.time())
    _atomic_write(_candidates_dir(state_dir) / f"{cid}.json", cand)
    return cand


def load_candidate(cid: str, state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    safe = "".join(c for c in str(cid) if c.isalnum() or c in ("_", "-"))
    p = _candidates_dir(state_dir) / f"{safe}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def scout_area(
    *,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    place: Optional[str] = None,
    radius_m: int = 1500,
    status_filter: str = "all",
    mode: str = "hybrid",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Scout real open parcels, dormant lands, and awakened lands via live `scout_lands`."""
    zone_label = "San Francisco"
    plaza_note = ""
    ring_label = ""
    plaza_index = load_scout_cursor(state_dir)

    if place:
        geo = geocode_place(place)
        if not geo:
            return {"ok": False, "error": f"Could not geocode '{place}'. Try lat,lng coordinates."}
        lat, lng = geo["lat"], geo["lng"]
        zone_label = geo["name"]
    elif lat is None or lng is None:
        p = POPULATED_OPEN_PLAZAS[plaza_index % len(POPULATED_OPEN_PLAZAS)]
        lat, lng = float(p["lat"]), float(p["lng"])
        zone_label = f"{p['name']} ({p['city']})"
        plaza_note = p["note"]
        ring_label = p["ring"]

    args: Dict[str, Any] = {
        "lat": float(lat),
        "lng": float(lng),
        "radiusMeters": int(radius_m),
        "statusFilter": status_filter,
    }
    res = call_mcp_tool("scout_lands", args, mode=mode, state_dir=state_dir)
    if not res.get("ok"):
        return res

    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    raw_parcels = data.get("parcels") or data.get("lands") or []
    enriched = [enrich_land_item(x) for x in raw_parcels if isinstance(x, dict)]

    open_parcels = [x for x in enriched if str(x.get("status", "")).lower() == "open" and x.get("claimableFree", True)]
    dormant = [x for x in enriched if str(x.get("status") or x.get("stewardStatus") or "").lower() == "dormant"]
    awakened = [x for x in enriched if str(x.get("status") or x.get("stewardStatus") or "").lower() == "awakened"]

    top_candidate: Optional[Dict[str, Any]] = None
    if open_parcels:
        p0 = open_parcels[0]
        top_candidate = save_candidate(
            {
                "parcelId": p0["parcelId"],
                "lat": p0["lat"],
                "lng": p0["lng"],
                "mapsUrl": p0.get("mapsUrl") or maps_url(p0["lat"], p0["lng"]),
                "zone": zone_label,
                "customName": zone_label.split(" (")[0][:72],
                "curationNote": plaza_note or f"Wide open populated spot in {zone_label}",
                "ring": ring_label or "Custom",
                "plazaIndex": plaza_index,
                "nextIndex": (plaza_index + 1) % len(POPULATED_OPEN_PLAZAS),
            },
            state_dir=state_dir,
        )

    return {
        "ok": True,
        "zone": zone_label,
        "ring": ring_label,
        "note": plaza_note,
        "plazaIndex": plaza_index,
        "nextIndex": (plaza_index + 1) % len(POPULATED_OPEN_PLAZAS),
        "center": {"lat": round(float(lat), 6), "lng": round(float(lng), 6)},
        "radiusMeters": int(radius_m),
        "mapsUrl": maps_url(float(lat), float(lng)),
        "topCandidate": top_candidate,
        "openParcels": open_parcels[:5],
        "dormantLands": dormant[:5],
        "awakenedLands": awakened[:5],
        "totalFound": len(enriched),
    }


def suggest_next_open_plaza(
    start_index: Optional[int] = None,
    *,
    mode: str = "hybrid",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Walk outward from SF through populated wide-open plazas until finding a verified OPEN claimable spot."""
    idx = load_scout_cursor(state_dir) if start_index is None else int(start_index) % len(POPULATED_OPEN_PLAZAS)
    total = len(POPULATED_OPEN_PLAZAS)

    for step in range(total):
        cur = (idx + step) % total
        plaza = POPULATED_OPEN_PLAZAS[cur]
        res = call_mcp_tool(
            "scout_lands",
            {"lat": plaza["lat"], "lng": plaza["lng"], "radiusMeters": 1200, "statusFilter": "all"},
            mode=mode,
            state_dir=state_dir,
        )
        if not res.get("ok"):
            continue
        raw_parcels = (res.get("data") or {}).get("parcels") or []
        enriched = [enrich_land_item(x) for x in raw_parcels if isinstance(x, dict)]
        open_parcels = [x for x in enriched if str(x.get("status", "")).lower() == "open" and x.get("claimableFree", True)]
        dormant = [x for x in enriched if str(x.get("status") or x.get("stewardStatus") or "").lower() == "dormant"]
        awakened = [x for x in enriched if str(x.get("status") or x.get("stewardStatus") or "").lower() == "awakened"]

        if open_parcels:
            p0 = open_parcels[0]
            next_idx = (cur + 1) % total
            save_scout_cursor(cur, state_dir)
            cand = save_candidate(
                {
                    "parcelId": p0["parcelId"],
                    "lat": p0["lat"],
                    "lng": p0["lng"],
                    "mapsUrl": p0.get("mapsUrl") or maps_url(p0["lat"], p0["lng"]),
                    "zone": f"{plaza['name']} ({plaza['city']})",
                    "customName": f"{plaza['name']}"[:72],
                    "curationNote": plaza["note"],
                    "ring": plaza["ring"],
                    "city": plaza["city"],
                    "plazaIndex": cur,
                    "nextIndex": next_idx,
                },
                state_dir=state_dir,
            )
            return {
                "ok": True,
                "zone": f"{plaza['name']} ({plaza['city']})",
                "ring": plaza["ring"],
                "city": plaza["city"],
                "note": plaza["note"],
                "plazaIndex": cur,
                "nextIndex": next_idx,
                "center": {"lat": p0["lat"], "lng": p0["lng"]},
                "mapsUrl": cand["mapsUrl"],
                "topCandidate": cand,
                "openParcels": open_parcels[:5],
                "dormantLands": dormant[:4],
                "awakenedLands": awakened[:3],
                "totalFound": len(enriched),
            }

    return {"ok": False, "error": "No open plazas found across all rings right now."}


def build_scout_inline_rows(result: Dict[str, Any], state_dir: Optional[Path] = None) -> List[List[Dict[str, str]]]:
    """Build working inline Telegram callback + URL buttons right underneath a scout message."""
    rows: List[List[Dict[str, str]]] = []
    cand = result.get("topCandidate")
    next_idx = int(result.get("nextIndex", 1))
    m_url = str(result.get("mapsUrl") or "")

    if cand and cand.get("candidate_id"):
        cid = cand["candidate_id"]
        rows.append([
            {"text": "✅ Claim This Spot", "callback_data": f"spl:claim:{cid}"},
            {"text": "🚀 Approve & Keep Going", "callback_data": f"spl:auto:{cid}"},
        ])
    row2: List[Dict[str, str]] = [{"text": "⏭️ Next Wide Area", "callback_data": f"spl:next:{next_idx}"}]
    if m_url:
        row2.append({"text": "🧭 View on Maps", "url": m_url})
    rows.append(row2)

    row3: List[Dict[str, str]] = [{"text": "🎯 Target Specific City / Area", "callback_data": "spl:tprompt"}]
    if not get_owner_pairing(state_dir):
        row3.append({"text": "🔗 Pair Account (GLP)", "callback_data": "spl:pair"})
    rows.append(row3)
    return rows


def format_scout_card(result: Dict[str, Any], state_dir: Optional[Path] = None) -> str:
    if not result.get("ok"):
        return f"❌ Couldn't scout lands: {result.get('error', 'Unknown error')}"

    pairing = get_owner_pairing(state_dir)
    acct_tag = f"Account: @{pairing.get('username') or pairing.get('label')}" if pairing else "Account: Autonomous Agent (paste GLP-... anytime to use yours)"
    ring = f" [{result['ring']}]" if result.get("ring") else ""
    lines = [
        f"🗺️ Open Wide Area Found{ring}",
        f"📍 {result['zone']}",
    ]
    if result.get("note"):
        lines.append(f"• Why here: {result['note']}")

    cand = result.get("topCandidate")
    if cand:
        lines.append("• Open Spot Ready: Free to claim · 72-hour awakening window")
        lines.append(f"• Inspect Real Location: {cand['mapsUrl']}")
        lines.append("• Live spray.land link activates the moment you tap ✅ Claim!")
    else:
        lines.append(f"• Maps: {result.get('mapsUrl', '')}")

    dormant = result.get("dormantLands") or []
    if dormant:
        lines.append("")
        lines.append("⏳ Nearby Dormant Lands (Already Live on spray.land):")
        for d in dormant[:2]:
            name = d.get("customName") or d.get("parcelId")
            hrs = d.get("hoursRemaining")
            timer = f" · {hrs:.1f}h left" if isinstance(hrs, (int, float)) else ""
            lines.append(f"• {name}{timer} — {d['spraylandUrl']}")

    awakened = result.get("awakenedLands") or []
    if awakened:
        lines.append("")
        lines.append("✨ Nearby Awakened Lands:")
        for a in awakened[:2]:
            lines.append(f"• {a.get('customName') or a.get('parcelId')} — {a['spraylandUrl']}")

    lines.append("")
    lines.append(f"👤 {acct_tag}")
    return "\n".join(lines)


def _execute_claim_now(
    *,
    parcel_id: Optional[str],
    lat: Optional[float],
    lng: Optional[float],
    custom_name: str = "",
    curation_note: str = "",
    mode: str = "hybrid",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    params: Dict[str, Any] = {}
    if parcel_id:
        params["parcelId"] = parcel_id.strip()
    if lat is not None and lng is not None:
        params["lat"] = round(float(lat), 6)
        params["lng"] = round(float(lng), 6)
    if custom_name:
        params["customName"] = custom_name.strip()[:80]
    if curation_note:
        params["curationNote"] = curation_note.strip()[:280]

    res = call_mcp_tool("claim_land", params, mode=mode, state_dir=state_dir)
    if not res.get("ok"):
        return res

    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    parcel = data.get("parcel") or data.get("land") or data
    pid = str(parcel.get("parcelId") or params.get("parcelId") or "").strip()
    share_url = parcel_web_url(pid) if pid else ""
    if pid:
        sl = call_mcp_tool("get_parcel_share_link", {"parcelId": pid}, mode=mode, state_dir=state_dir)
        if sl.get("ok") and isinstance(sl.get("data"), dict):
            share_url = str(sl["data"].get("shareUrl") or sl["data"].get("url") or share_url)
        track_land(
            pid,
            name=str(parcel.get("customName") or custom_name or pid),
            lat=parcel.get("centerLat") or lat,
            lng=parcel.get("centerLng") or lng,
            status=str(parcel.get("stewardStatus") or "dormant"),
            lease_expires_at=str(parcel.get("leaseExpiresAt") or ""),
            state_dir=state_dir,
        )

    plat = parcel.get("centerLat") if parcel.get("centerLat") is not None else lat
    plng = parcel.get("centerLng") if parcel.get("centerLng") is not None else lng
    m_url = maps_url(float(plat), float(plng)) if (plat is not None and plng is not None) else ""
    return {
        "ok": True,
        "parcelId": pid,
        "customName": str(parcel.get("customName") or custom_name or pid),
        "spraylandUrl": share_url,
        "mapsUrl": m_url,
        "leaseExpiresAt": str(parcel.get("leaseExpiresAt") or ""),
        "data": data,
        "card": (
            f"✅ Land Claimed: {parcel.get('customName') or custom_name or pid}\n"
            f"🔗 Visit Live on SPRAY.LAND: {share_url}\n"
            + (f"🧭 Maps: {m_url}\n" if m_url else "")
            + "⏳ 72h awakening clock started — tap 🏗️ Solidify Land to add 3D models & an IRL Quest!"
        ),
    }


def claim_candidate_by_id(
    candidate_id: str,
    *,
    mode: str = "hybrid",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Claim a staged inline-button candidate spot directly when the user taps ✅ Claim This Spot."""
    cand = load_candidate(candidate_id, state_dir)
    if not cand:
        return {"ok": False, "error": "This spot card expired. Tap ⏭️ Next Wide Area for a fresh spot."}
    if cand.get("claimed"):
        return {
            "ok": True,
            "already_claimed": True,
            "parcelId": cand.get("claimedParcelId") or cand.get("parcelId"),
            "spraylandUrl": cand.get("spraylandUrl") or parcel_web_url(cand.get("parcelId", "")),
            "mapsUrl": cand.get("mapsUrl", ""),
            "nextIndex": cand.get("nextIndex", 1),
            "card": f"✅ Already claimed: {cand.get('customName')}\n🔗 {cand.get('spraylandUrl')}",
        }

    res = _execute_claim_now(
        parcel_id=cand.get("parcelId"),
        lat=cand.get("lat"),
        lng=cand.get("lng"),
        custom_name=cand.get("customName", ""),
        curation_note=cand.get("curationNote", ""),
        mode=mode,
        state_dir=state_dir,
    )
    if res.get("ok"):
        cand["claimed"] = True
        cand["claimedParcelId"] = res["parcelId"]
        cand["spraylandUrl"] = res["spraylandUrl"]
        save_candidate(cand, state_dir)
        save_scout_cursor(int(cand.get("nextIndex", 0)), state_dir)
        res["nextIndex"] = int(cand.get("nextIndex", 0))
    return res


def auto_claim_outward(
    candidate_id: str,
    *,
    max_claims: int = 3,
    mode: str = "hybrid",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    '🚀 Approve & Keep Going' Auto-Claim Loop:
    Claims the current verified open spot and automatically keeps advancing outward
    (SF -> Bay Area -> California -> US -> Global) up to `max_claims` or until claim slots fill.
    """
    claimed_list: List[Dict[str, Any]] = []
    stopped_reason = "completed_batch"

    first = claim_candidate_by_id(candidate_id, mode=mode, state_dir=state_dir)
    if not first.get("ok"):
        return {"ok": False, "claimed": [], "error": first.get("error", "Claim failed")}
    claimed_list.append(first)
    next_idx = int(first.get("nextIndex", load_scout_cursor(state_dir)))

    for _ in range(max(0, int(max_claims) - 1)):
        nxt = suggest_next_open_plaza(next_idx, mode=mode, state_dir=state_dir)
        if not nxt.get("ok") or not nxt.get("topCandidate"):
            stopped_reason = "no_more_open_plazas"
            break
        cand = nxt["topCandidate"]
        cr = claim_candidate_by_id(cand["candidate_id"], mode=mode, state_dir=state_dir)
        if not cr.get("ok"):
            stopped_reason = str(cr.get("error") or "slot_limit_reached")
            break
        claimed_list.append(cr)
        next_idx = int(cr.get("nextIndex", (next_idx + 1) % len(POPULATED_OPEN_PLAZAS)))

    lines = [f"🚀 Auto-Claimed {len(claimed_list)} Wide-Open Land(s)!"]
    for i, c in enumerate(claimed_list, 1):
        lines.append(f"{i}. {c.get('customName') or c['parcelId']}")
        lines.append(f"   🔗 {c['spraylandUrl']}")
    if stopped_reason not in ("completed_batch",):
        lines.append(f"\nℹ️ Stopped auto-claiming: {stopped_reason}")
        lines.append("Solidify & awaken these lands to unlock more claim slots!")
    else:
        lines.append("\nTap 🏗️ Solidify below on any claimed land, or keep scouting outward!")

    return {
        "ok": True,
        "claimed_count": len(claimed_list),
        "claimed": claimed_list,
        "nextIndex": next_idx,
        "stopped_reason": stopped_reason,
        "card": "\n".join(lines),
    }


def claim_spot(
    *,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    parcel_id: Optional[str] = None,
    custom_name: str = "",
    curation_note: str = "",
    confirm_token: Optional[str] = None,
    dry_run: bool = False,
    mode: str = "hybrid",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """CLI claim with --dry-run / --confirm <spl1_...> HMAC gate."""
    params: Dict[str, Any] = {}
    if parcel_id:
        params["parcelId"] = parcel_id.strip()
    if lat is not None and lng is not None:
        params["lat"] = round(float(lat), 6)
        params["lng"] = round(float(lng), 6)
    if custom_name:
        params["customName"] = custom_name.strip()[:80]
    if curation_note:
        params["curationNote"] = curation_note.strip()[:280]

    if not params.get("parcelId") and ("lat" not in params or "lng" not in params):
        return {"ok": False, "error": "Provide --lat & --lng (or --parcel-id) to claim a land."}

    target = params.get("parcelId") or f"{params['lat']},{params['lng']}"
    if dry_run or not confirm_token:
        tok = mint_token("claim_land", target, params, metadata={"params": params}, state_dir=state_dir)
        m_url = maps_url(params["lat"], params["lng"]) if "lat" in params else ""
        return {
            "ok": True,
            "dry_run": True,
            "confirm_token": tok["token"],
            "expires_in_s": tok["ttl_s"],
            "target": target,
            "maps_url": m_url,
            "params": params,
            "card": (
                f"🗺️ Ready to Claim Virtual Land\n"
                f"• Name: {params.get('customName') or 'New SPRAY.LAND Parcel'}\n"
                f"• Open Parcel: `{target}` (0 platform fee · 72h awakening)\n"
                + (f"• Maps: {m_url}\n" if m_url else "")
                + f"• Approval Token: `{tok['token']}`"
            ),
        }

    ok, reason, _meta = verify_and_consume(confirm_token, "claim_land", target, params, state_dir=state_dir)
    if not ok:
        return {"ok": False, "error": reason}

    return _execute_claim_now(
        parcel_id=params.get("parcelId"),
        lat=params.get("lat"),
        lng=params.get("lng"),
        custom_name=params.get("customName", ""),
        curation_note=params.get("curationNote", ""),
        mode=mode,
        state_dir=state_dir,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND Verified Open Plaza Finder (SF Outward) & Auto-Claim")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sc = sub.add_parser("scout", help="Scout verified wide-open plazas starting in SF outward (or a named city)")
    p_sc.add_argument("--lat", type=float, default=None)
    p_sc.add_argument("--lng", type=float, default=None)
    p_sc.add_argument("--place", default=None)
    p_sc.add_argument("--index", type=int, default=None, help="Starting index in SF-outward plaza ring")
    p_sc.add_argument("--radius", type=int, default=1500)
    p_sc.add_argument("--status", default="all", choices=["all", "open", "dormant", "awakened"])
    p_sc.add_argument("--card", action="store_true")
    p_sc.add_argument("--notify", action="store_true", help="Send to Telegram with live inline Claim & Auto-Claim buttons")

    p_zn = sub.add_parser("zones", help="List SF-outward open plazas & pinned zones")
    p_zn.add_argument("--card", action="store_true")

    p_pin = sub.add_parser("pin-zone", help="Pin a favorite city or GPS zone")
    p_pin.add_argument("--name", default="")
    p_pin.add_argument("--place", default=None)
    p_pin.add_argument("--lat", type=float, default=None)
    p_pin.add_argument("--lng", type=float, default=None)
    p_pin.add_argument("--radius", type=int, default=1500)

    p_cl = sub.add_parser("claim", help="Claim an open spot (--candidate OR --lat/--lng/--parcel-id)")
    p_cl.add_argument("--candidate", default=None)
    p_cl.add_argument("--lat", type=float, default=None)
    p_cl.add_argument("--lng", type=float, default=None)
    p_cl.add_argument("--parcel-id", default=None)
    p_cl.add_argument("--name", default="")
    p_cl.add_argument("--note", default="")
    p_cl.add_argument("--dry-run", action="store_true")
    p_cl.add_argument("--confirm", default=None)
    p_cl.add_argument("--card", action="store_true")

    p_ac = sub.add_parser("auto-claim", help="Approve & Keep Going: claim spot and auto-claim outward")
    p_ac.add_argument("--candidate", required=True)
    p_ac.add_argument("--max-claims", type=int, default=3)
    p_ac.add_argument("--card", action="store_true")

    p_wt = sub.add_parser("watched", help="Show tracked dormant lands & 72h timers")
    p_wt.add_argument("--card", action="store_true")

    args = parser.parse_args()

    if args.cmd == "scout":
        if args.place or (args.lat is not None and args.lng is not None):
            res = scout_area(lat=args.lat, lng=args.lng, place=args.place, radius_m=args.radius, status_filter=args.status)
        else:
            res = suggest_next_open_plaza(args.index)
        card = format_scout_card(res)
        if args.notify and res.get("ok"):
            inline_rows = build_scout_inline_rows(res)
            send_telegram(card, inline_rows=inline_rows)
        print(card if args.card else json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2

    if args.cmd == "zones":
        if args.card:
            lines = ["📍 SF-Outward Populated Open Plazas (first 10):"]
            for i, z in enumerate(POPULATED_OPEN_PLAZAS[:10], 1):
                lines.append(f"{i}. [{z['ring']}] {z['name']} — {z['city']}")
            print("\n".join(lines))
        else:
            print(json.dumps({"ok": True, "plazas": POPULATED_OPEN_PLAZAS}, indent=2))
        return 0

    if args.cmd == "pin-zone":
        lat, lng, name = args.lat, args.lng, args.name
        if args.place:
            geo = geocode_place(args.place)
            if not geo:
                print(json.dumps({"ok": False, "error": f"Could not geocode '{args.place}'"}))
                return 2
            lat, lng = geo["lat"], geo["lng"]
            name = name or geo["name"]
        if lat is None or lng is None:
            print(json.dumps({"ok": False, "error": "Provide --place or --lat/--lng"}))
            return 2
        zones = load_pinned_zones()
        zones.insert(0, {"name": name or f"Zone ({lat:.3f}, {lng:.3f})", "lat": round(lat, 6), "lng": round(lng, 6), "radius": args.radius})
        save_pinned_zones(zones[:12])
        print(json.dumps({"ok": True, "pinned": zones[0], "total": len(zones[:12])}, indent=2))
        return 0

    if args.cmd == "claim":
        if args.candidate:
            res = claim_candidate_by_id(args.candidate)
        else:
            res = claim_spot(
                lat=args.lat,
                lng=args.lng,
                parcel_id=args.parcel_id,
                custom_name=args.name,
                curation_note=args.note,
                confirm_token=args.confirm,
                dry_run=args.dry_run,
            )
        print(res["card"] if (args.card and res.get("card")) else json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2

    if args.cmd == "auto-claim":
        res = auto_claim_outward(args.candidate, max_claims=args.max_claims)
        print(res["card"] if (args.card and res.get("card")) else json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2

    if args.cmd == "watched":
        watched = load_watched_lands()
        if args.card:
            if not watched:
                print("⏳ No dormant lands tracked yet. Tap 🗺️ Find Land to scout & claim one!")
            else:
                lines = ["⏳ Tracked Lands & 72h Awakening Watch:"]
                for pid, info in watched.items():
                    hrs = hours_until_iso(str(info.get("leaseExpiresAt") or ""))
                    t_str = f" · {hrs:.1f}h left" if hrs is not None else ""
                    lines.append(f"• {info.get('name', pid)} ({info.get('status', 'dormant')}{t_str})\n  🔗 {info.get('url') or parcel_web_url(pid)}")
                print("\n".join(lines))
        else:
            print(json.dumps({"ok": True, "watched": watched}, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
