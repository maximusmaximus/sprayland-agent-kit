#!/usr/bin/env python3
"""
spray_target.py — Target Any City or Part of a City to Claim Maximum Land
in the Highest-Foot-Traffic, Easiest-to-Reach Public Areas.

How it works (zero assumptions, zero fake URLs):
1. Resolves ANY city ("Oakland", "Tokyo") or part of a city ("Mission District, San Francisco",
   "North Beach, SF", "SoHo, NYC", "Downtown Austin") via Photon + Nominatim geocoding.
2. Discovers & ranks the highest-foot-traffic, wide-open, easiest-to-get-to public hotspots
   (transit hubs/stations, plazas, squares, parks, waterfront promenades, markets, pedestrian zones)
   using Venice `fast_scout` strictly bounded to the geocoded area + Photon OSM POI backup.
3. Calls live `scout_lands` across the ranked hotspots to collect a large prioritized queue
   of verified `status == "open"`, `claimableFree == True` parcels (deduplicated, spaced,
   zero fake `spray.land/?lat=` URLs — Maps links before claim, real `https://spray.land/?land=<id>`
   the instant each land is claimed!).
4. Runs durable max-land claiming campaigns (`~/.sprayland/campaigns/<camp_id>.json`):
   - Respects SPRAY.LAND rate limits cleanly (paces requests, pauses cleanly on 429 cooldown
     for automatic watchdog resume instead of triggering strikes).
   - Auto-generates unique <=48-char titles for paired user accounts (retries cleanly if a
     title is already taken).
   - Maximizes slots cleanly: uses your paired user account (`owner`) by default, and offers
     1-tap continuation using autonomous agent slots (`agent`) when user slots fill up!
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import secrets
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from spray_confirm import get_state_dir, sign_resume_record, verify_resume_record
from spray_http import (
    call_mcp_tool,
    get_owner_pairing,
    http_request_json,
    maps_url,
    parcel_web_url,
)
from spray_notify import send_telegram
from spray_scout import enrich_land_item, track_land
from spray_venice import venice_chat_complete

CATEGORY_WEIGHTS = {
    "transit": 94,
    "plaza": 92,
    "square": 91,
    "waterfront": 90,
    "park": 88,
    "pedestrian": 87,
    "market": 86,
    "landmark": 85,
    "campus": 84,
}


def _campaigns_dir(state_dir: Optional[Path] = None) -> Path:
    d = get_state_dir(state_dir) / "campaigns"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _campaign_path(camp_id: str, state_dir: Optional[Path] = None) -> Path:
    safe = "".join(c for c in str(camp_id) if c.isalnum() or c in ("_", "-"))
    return _campaigns_dir(state_dir) / f"{safe}.json"


def _save_campaign(camp: Dict[str, Any], state_dir: Optional[Path] = None) -> Path:
    rec = dict(camp)
    rec["updated_at"] = int(time.time())
    rec["hmac_sig"] = sign_resume_record(rec, state_dir)
    p = _campaign_path(rec["campaign_id"], state_dir)
    tmp = p.parent / f".cmp_tmp_{os.getpid()}_{secrets.token_hex(4)}.json"
    tmp.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p


def load_campaign(camp_id: str, state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    p = _campaign_path(camp_id, state_dir)
    if not p.exists():
        return None
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
        if not verify_resume_record(rec, state_dir):
            return None
        return rec
    except Exception:
        return None


def list_campaigns(state_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for p in sorted(_campaigns_dir(state_dir).glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
            if verify_resume_record(rec, state_dir):
                out.append(rec)
        except Exception:
            continue
    return out


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


# ---------------------------------------------------------------------------
# 1. Accurate City / Part-of-City Geocoder (Photon + Nominatim boundary priority)
# ---------------------------------------------------------------------------

def geocode_target_area(area_query: str) -> Optional[Dict[str, Any]]:
    """Resolve a city or specific neighborhood/part of a city into center + radius."""
    q = (area_query or "").strip()
    if not q:
        return None

    # Allow raw "lat,lng" coordinates too
    coord_m = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$", q)
    if coord_m:
        lat, lng = float(coord_m.group(1)), float(coord_m.group(2))
        return {
            "query": q,
            "display_name": f"Target Area ({lat:.4f}, {lng:.4f})",
            "lat": lat,
            "lng": lng,
            "radius_m": 1800,
            "kind": "coordinates",
        }

    # Try Nominatim with limit=6 preferring boundary/place (city, suburb, quarter, neighbourhood)
    nom_url = f"https://nominatim.openstreetmap.org/search?q={urllib.parse.quote(q)}&format=json&addressdetails=1&limit=6"
    code, nom, _ = http_request_json("GET", nom_url, timeout=12.0)
    nom_best = None
    if code == 200 and isinstance(nom, list) and nom:
        nom_best = next((h for h in nom if h.get("class") in ("boundary", "place")), None)
        if not nom_best and len(q.split()) >= 2:
            # Retry stripping "District" (OSM often indexes "Mission, San Francisco" vs "Mission District")
            alt_q = re.sub(r"\bDistrict\b", "", q, flags=re.IGNORECASE).strip(" ,")
            if alt_q and alt_q.lower() != q.lower():
                c2, nom2, _ = http_request_json(
                    "GET",
                    f"https://nominatim.openstreetmap.org/search?q={urllib.parse.quote(alt_q)}&format=json&addressdetails=1&limit=6",
                    timeout=10.0,
                )
                if c2 == 200 and isinstance(nom2, list) and nom2:
                    nom_best = next((h for h in nom2 if h.get("class") in ("boundary", "place")), None)

    if nom_best:
        lat, lng = float(nom_best["lat"]), float(nom_best["lon"])
        bb = [float(x) for x in (nom_best.get("boundingbox") or [])]
        radius_m = 2200
        if len(bb) == 4:
            diag = haversine_m(bb[0], bb[2], bb[1], bb[3])
            radius_m = int(max(1200, min(6500, diag * 0.45)))
        addr = nom_best.get("address") or {}
        short = ", ".join(
            dict.fromkeys(
                x for x in [
                    addr.get("neighbourhood") or addr.get("suburb") or addr.get("quarter") or nom_best.get("name"),
                    addr.get("city") or addr.get("town") or addr.get("municipality"),
                    addr.get("state"),
                ]
                if x
            )
        )
        return {
            "query": q,
            "display_name": short or str(nom_best.get("display_name", q)).split(",")[0],
            "lat": round(lat, 6),
            "lng": round(lng, 6),
            "radius_m": radius_m,
            "kind": str(nom_best.get("type") or "place"),
        }

    # Fallback: Photon (Komoot) place/boundary lookup
    p_url = f"https://photon.komoot.io/api/?q={urllib.parse.quote(q)}&limit=5"
    p_code, phot, _ = http_request_json("GET", p_url, timeout=10.0)
    if p_code == 200 and isinstance(phot, dict) and phot.get("features"):
        feats = phot["features"]
        best = next((f for f in feats if (f.get("properties") or {}).get("osm_key") in ("place", "boundary")), feats[0])
        props = best.get("properties") or {}
        coords = (best.get("geometry") or {}).get("coordinates") or [0, 0]
        lng, lat = float(coords[0]), float(coords[1])
        label = ", ".join(dict.fromkeys(x for x in [props.get("name"), props.get("city"), props.get("state")] if x))
        return {
            "query": q,
            "display_name": label or q,
            "lat": round(lat, 6),
            "lng": round(lng, 6),
            "radius_m": 2200,
            "kind": str(props.get("osm_value") or "place"),
        }

    # Last fallback: first Nominatim hit if any
    if code == 200 and isinstance(nom, list) and nom:
        h = nom[0]
        return {
            "query": q,
            "display_name": q,
            "lat": round(float(h["lat"]), 6),
            "lng": round(float(h["lon"]), 6),
            "radius_m": 1800,
            "kind": "fallback",
        }
    return None


# ---------------------------------------------------------------------------
# 2. High-Traffic & Easy-to-Reach Hotspot Discovery (Venice + Photon OSM)
# ---------------------------------------------------------------------------

def _extract_json_obj(text: str) -> Optional[Dict[str, Any]]:
    s = (text or "").strip()
    if "```" in s:
        for chunk in s.split("```"):
            c = chunk.strip()
            if c.startswith("json"):
                c = c[4:].strip()
            if c.startswith("{") and c.endswith("}"):
                try:
                    return json.loads(c)
                except Exception:
                    continue
    i, j = s.find("{"), s.rfind("}")
    if i != -1 and j > i:
        try:
            return json.loads(s[i : j + 1])
        except Exception:
            return None
    return None


def discover_high_traffic_hotspots(
    geo: Dict[str, Any],
    *,
    max_hotspots: int = 12,
    use_ai: bool = True,
    state_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """
    Find & rank highest-foot-traffic, wide-open, easy-to-access public outdoor spots
    strictly inside `geo` (within `max(radius_m * 1.4, 2500m)` of center).
    """
    c_lat, c_lng = float(geo["lat"]), float(geo["lng"])
    max_dist_m = max(float(geo.get("radius_m", 2000)) * 1.45, 2800.0)
    raw_spots: List[Dict[str, Any]] = []

    # Layer A: Venice `fast_scout` ($0.165/1M) local urban traffic + transit knowledge
    if use_ai:
        sys_msg = (
            "You are an urban foot-traffic and public-space scout for SPRAY.LAND AR virtual land. "
            "Return ONLY valid JSON with NO extra commentary:\n"
            '{"hotspots":[{"name":"short distinctive public spot name (<=34 chars)",'
            '"category":"transit|plaza|square|waterfront|park|pedestrian|market|landmark|campus",'
            '"lat":0.0,"lng":0.0,"traffic_score":90,"why":"6-word traffic & easy-access note"}]}\n'
            "Rules: Pick 10-12 REAL, highest-foot-traffic, wide-open, easy-to-walk-to outdoor public areas "
            "(transit station plazas, parks, squares, waterfronts, pedestrian streets, markets) strictly inside "
            "the requested city or part of a city. Never pick private homes, highways, or closed indoor venues."
        )
        user_msg = f"Target area: {geo['display_name']} (user query: {geo['query']}, center: {c_lat:.5f}, {c_lng:.5f})"
        vres = venice_chat_complete(
            role="fast_scout",
            system_prompt=sys_msg,
            user_prompt=user_msg,
            max_tokens=1100,
            temperature=0.2,
            state_dir=state_dir,
        )
        if vres.get("ok"):
            parsed = _extract_json_obj(str(vres.get("content", "")))
            for h in (parsed or {}).get("hotspots") or []:
                try:
                    lat, lng = float(h["lat"]), float(h["lng"])
                except Exception:
                    continue
                if haversine_m(c_lat, c_lng, lat, lng) > max_dist_m:
                    continue  # strictly reject hallucinated out-of-area coordinates!
                cat = str(h.get("category") or "plaza").lower()
                score = int(max(50, min(99, int(h.get("traffic_score") or CATEGORY_WEIGHTS.get(cat, 82)))))
                raw_spots.append(
                    {
                        "name": str(h.get("name") or "Public Plaza").strip()[:38],
                        "category": cat,
                        "lat": round(lat, 6),
                        "lng": round(lng, 6),
                        "traffic_score": score,
                        "why": str(h.get("why") or "High-traffic easy-access public area").strip()[:72],
                        "source": "venice_scout",
                    }
                )

    # Layer B: Photon live OSM public POI supplement (stations, parks, plazas, squares)
    for term, cat, base_score in [
        ("station", "transit", 90),
        ("park", "park", 86),
        ("plaza", "plaza", 88),
        ("square", "square", 87),
    ]:
        if len(raw_spots) >= max_hotspots + 4:
            break
        url = f"https://photon.komoot.io/api/?q={urllib.parse.quote(term)}&lat={c_lat}&lon={c_lng}&limit=6"
        p_code, p_resp, _ = http_request_json("GET", url, timeout=8.0)
        if p_code == 200 and isinstance(p_resp, dict):
            for f in p_resp.get("features") or []:
                coords = (f.get("geometry") or {}).get("coordinates") or []
                props = f.get("properties") or {}
                if len(coords) < 2:
                    continue
                lng, lat = float(coords[0]), float(coords[1])
                if haversine_m(c_lat, c_lng, lat, lng) > max_dist_m:
                    continue
                nm = str(props.get("name") or "").strip()
                if not nm:
                    continue
                raw_spots.append(
                    {
                        "name": nm[:38],
                        "category": cat,
                        "lat": round(lat, 6),
                        "lng": round(lng, 6),
                        "traffic_score": base_score,
                        "why": f"Accessible public {cat} in {geo['display_name'].split(',')[0]}",
                        "source": "osm_photon",
                    }
                )

    # Layer C: Guaranteed radial walkable anchors around area center if sparse
    if len(raw_spots) < 4:
        base_nm = geo["display_name"].split(",")[0][:24]
        offsets = [
            (0.0, 0.0, f"{base_nm} Central", 84),
            (0.0022, 0.0018, f"{base_nm} North East", 80),
            (-0.0022, 0.0018, f"{base_nm} South East", 79),
            (0.0022, -0.0018, f"{base_nm} North West", 78),
            (-0.0022, -0.0018, f"{base_nm} South West", 77),
        ]
        for dlat, dlng, nm, sc in offsets:
            raw_spots.append(
                {
                    "name": nm,
                    "category": "plaza",
                    "lat": round(c_lat + dlat, 6),
                    "lng": round(c_lng + dlng, 6),
                    "traffic_score": sc,
                    "why": "Walkable central grid spot",
                    "source": "grid_fallback",
                }
            )

    # Deduplicate hotspots closer than 90m (keep higher traffic_score)
    raw_spots.sort(key=lambda x: (-int(x["traffic_score"]), x["name"]))
    deduped: List[Dict[str, Any]] = []
    for sp in raw_spots:
        if any(haversine_m(sp["lat"], sp["lng"], ex["lat"], ex["lng"]) < 90.0 for ex in deduped):
            continue
        deduped.append(sp)
        if len(deduped) >= max_hotspots:
            break
    return deduped


# ---------------------------------------------------------------------------
# 3. Live `scout_lands` Verification & Ranked Open Parcel Queue Builder
# ---------------------------------------------------------------------------

def _clean_parcel_title(spot_name: str, seq: int, parcel_id: str) -> str:
    base = re.sub(r"[^A-Za-z0-9 '&/\-]", "", spot_name).strip() or "Open Plaza"
    if seq == 1:
        return base[:46]
    suffix = f" #{seq}"
    return (base[: 46 - len(suffix)].rstrip() + suffix)[:48]


def plan_target_campaign(
    area_query: str,
    *,
    max_hotspots: int = 10,
    parcels_per_hotspot: int = 4,
    mode: str = "hybrid",
    use_ai: bool = True,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build a prioritized, live-verified max-land campaign for any city or neighborhood."""
    geo = geocode_target_area(area_query)
    if not geo:
        return {"ok": False, "error": f"Could not locate '{area_query}'. Try adding a city or state (e.g. 'Mission District, San Francisco')."}

    hotspots = discover_high_traffic_hotspots(geo, max_hotspots=max_hotspots, use_ai=use_ai, state_dir=state_dir)

    queue: List[Dict[str, Any]] = []
    seen_pids = set()
    hotspot_summaries: List[Dict[str, Any]] = []

    for hs in hotspots:
        res = call_mcp_tool(
            "scout_lands",
            {"lat": hs["lat"], "lng": hs["lng"], "radiusMeters": 350, "statusFilter": "open"},
            mode=mode,
            state_dir=state_dir,
        )
        if not res.get("ok"):
            continue
        raw_parcels = (res.get("data") or {}).get("parcels") or []
        open_here = []
        for p in raw_parcels:
            if not isinstance(p, dict):
                continue
            ep = enrich_land_item(p)
            pid = str(ep.get("parcelId") or "")
            if not pid or pid in seen_pids:
                continue
            if str(ep.get("status", "")).lower() != "open" or not ep.get("claimableFree", True):
                continue
            seen_pids.add(pid)
            seq = len(open_here) + 1
            entry = {
                "parcelId": pid,
                "lat": ep["lat"],
                "lng": ep["lng"],
                "mapsUrl": ep.get("mapsUrl") or maps_url(ep["lat"], ep["lng"]),
                "hotspotName": hs["name"],
                "category": hs["category"],
                "seq": seq,
                "trafficScore": int(hs["traffic_score"]) - (seq - 1),  # primary spot ranks highest
                "why": hs["why"],
                "customName": _clean_parcel_title(hs["name"], seq, pid),
                "curationNote": f"{hs['why']} ({geo['display_name']})"[:220],
                "status": "queued",
            }
            open_here.append(entry)
            if len(open_here) >= parcels_per_hotspot:
                break

        if open_here:
            hotspot_summaries.append(
                {
                    "name": hs["name"],
                    "category": hs["category"],
                    "trafficScore": hs["traffic_score"],
                    "why": hs["why"],
                    "openCount": len(open_here),
                    "mapsUrl": open_here[0]["mapsUrl"],
                }
            )
            queue.extend(open_here)

    if not queue:
        return {"ok": False, "error": f"No open claimable parcels found right now in '{geo['display_name']}'."}

    # Claim #1 highest-traffic spot from EVERY distinct hotspot first (max coverage), then #2, #3, #4 (max density)
    queue.sort(key=lambda x: (int(x.get("seq", 1)), -int(x["trafficScore"]), x["hotspotName"]))

    camp_id = f"camp_{secrets.token_hex(4)}"
    campaign = {
        "campaign_id": camp_id,
        "area_query": area_query,
        "display_name": geo["display_name"],
        "center": {"lat": geo["lat"], "lng": geo["lng"]},
        "maps_url": maps_url(geo["lat"], geo["lng"]),
        "status": "ready",  # ready | running | paused_cooldown | paused_slots | completed | stopped
        "auto_resume": False,
        "preferred_mode": mode,
        "created_at": int(time.time()),
        "next_retry_at": 0,
        "hotspots": hotspot_summaries,
        "queue": queue,
        "claimed": [],
        "skipped": [],
    }
    _save_campaign(campaign, state_dir)
    return {"ok": True, "campaign": campaign}


def build_campaign_inline_rows(
    camp: Dict[str, Any],
    *,
    offset: int = 0,
    state_dir: Optional[Path] = None,
) -> List[List[Dict[str, str]]]:
    cid = camp["campaign_id"]
    queued = [q for q in camp.get("queue", []) if q.get("status") == "queued"]
    rows: List[List[Dict[str, str]]] = []
    if queued:
        rows.append([
            {"text": f"🚀 Make Max Land Now ({len(queued)} open)", "callback_data": f"spl:tauto:{cid}"},
            {"text": "✅ Claim #1 Top Spot", "callback_data": f"spl:tone:{cid}"},
        ])
    row2: List[Dict[str, str]] = []
    if len(queued) > offset + 5:
        row2.append({"text": "⏭️ More Hotspots Here", "callback_data": f"spl:tpage:{cid}:{offset + 5}"})
    elif offset > 0:
        row2.append({"text": "⏮️ Top Hotspots", "callback_data": f"spl:tpage:{cid}:0"})
    row2.append({"text": "🧭 Target Area on Maps", "url": camp["maps_url"]})
    rows.append(row2)

    if get_owner_pairing(state_dir) and queued:
        rows.append([
            {"text": "🤖 Claim via Agent Slots Too", "callback_data": f"spl:tagent:{cid}"},
            {"text": "🛑 Stop Target", "callback_data": f"spl:tstop:{cid}"},
        ])
    elif not get_owner_pairing(state_dir):
        rows.append([{"text": "🔗 Pair My Account (GLP Code)", "callback_data": "spl:pair"}])
    return rows


def format_campaign_card(camp: Dict[str, Any], *, offset: int = 0, state_dir: Optional[Path] = None) -> str:
    queued = [q for q in camp.get("queue", []) if q.get("status") == "queued"]
    claimed = camp.get("claimed") or []
    pairing = get_owner_pairing(state_dir)
    acct = f"@{pairing.get('username') or pairing.get('label')} (Paired User)" if pairing else "Autonomous Agent"

    lines = [
        f"🎯 Target Area Locked: {camp['display_name']}",
        f"• Ready Open High-Traffic Parcels: {len(queued)} across {len(camp.get('hotspots') or [])} hotspots"
        + (f" · Claimed so far: {len(claimed)}" if claimed else ""),
        f"• Account: {acct}",
        "",
        f"🔥 Highest-Traffic & Easy-to-Reach Spots (#{offset + 1}–#{min(len(queued), offset + 5)}):",
    ]
    for i, item in enumerate(queued[offset : offset + 5], offset + 1):
        lines.append(
            f"{i}. {item['customName']} ({item['category']} · traffic {item['trafficScore']}/100)\n"
            f"   {item['why']}\n"
            f"   🧭 Maps: {item['mapsUrl']}"
        )
    lines.append("")
    lines.append("Tap 🚀 Make Max Land Now to claim as many open high-traffic spots here as possible!")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 4. Durable Max-Land Claiming Engine (Respects Rate Limits + Dual-Slot Strategy)
# ---------------------------------------------------------------------------

def _is_slot_limit_error(err: str, data: Any) -> bool:
    low = (err or "").lower()
    if any(k in low for k in ("slot limit", "starter_free_land_limit", "free starter desktop lands", "dormant claim slot")):
        return True
    if isinstance(data, dict) and data.get("code") == "STARTER_FREE_LAND_LIMIT_REACHED":
        return True
    return False


def _is_cooldown_error(err: str, http_code: int) -> Tuple[bool, int]:
    low = (err or "").lower()
    if http_code == 429 and any(k in low for k in ("slow down", "cooldown", "wait", "rate limit", "too many")):
        m = re.search(r"(\d+)\s*s", low)
        wait_s = int(m.group(1)) if m else 30
        m_min = re.search(r"(\d+)\s*m", low)
        if m_min and not m:
            wait_s = int(m_min.group(1)) * 60
        return True, max(10, min(300, wait_s))
    return False, 0


def run_campaign_claims(
    camp_id: str,
    *,
    max_claims: int = 20,
    mode: Optional[str] = None,
    pace_sec: float = 1.1,
    auto_resume: bool = True,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Claim as many ranked high-traffic open parcels in the targeted city/area as allowed."""
    camp = load_campaign(camp_id, state_dir)
    if not camp:
        return {"ok": False, "error": f"Target campaign '{camp_id}' not found."}
    if camp.get("status") == "stopped":
        return {"ok": False, "error": "This target campaign was stopped. Start a fresh target anytime."}

    use_mode = mode or camp.get("preferred_mode") or ("owner" if get_owner_pairing(state_dir) else "agent")
    camp["status"] = "running"
    camp["auto_resume"] = bool(auto_resume)
    camp["preferred_mode"] = use_mode
    _save_campaign(camp, state_dir)

    newly_claimed: List[Dict[str, Any]] = []
    stop_reason = "batch_complete"
    stop_detail = ""
    retry_after_s = 0

    for item in camp["queue"]:
        if len(newly_claimed) >= int(max_claims):
            break
        if item.get("status") != "queued":
            continue

        title = item["customName"]
        res = None
        for attempt in range(2):
            params = {
                "parcelId": item["parcelId"],
                "lat": item["lat"],
                "lng": item["lng"],
                "customName": title[:48],
                "curationNote": item["curationNote"][:220],
            }
            res = call_mcp_tool("claim_land", params, mode=use_mode, state_dir=state_dir)
            if res.get("ok"):
                break
            err_s = str(res.get("error") or "")
            # Retry once with unique geohash suffix if title collision (400 LAND_TITLE_REQUIRED)
            if attempt == 0 and (res.get("http_status") == 400 or "title" in err_s.lower() or "already used" in err_s.lower()):
                tag = item["parcelId"][-4:]
                title = f"{item['hotspotName'][:38].rstrip()} {tag}"
                continue
            break

        assert res is not None
        if res.get("ok"):
            data = res.get("data") if isinstance(res.get("data"), dict) else {}
            parcel = data.get("parcel") or data.get("land") or data
            pid = str(parcel.get("parcelId") or item["parcelId"])
            share_url = parcel_web_url(pid)
            sl = call_mcp_tool("get_parcel_share_link", {"parcelId": pid}, mode=use_mode, state_dir=state_dir)
            if sl.get("ok") and isinstance(sl.get("data"), dict):
                share_url = str(sl["data"].get("shareUrl") or sl["data"].get("url") or share_url)

            item["status"] = "claimed"
            item["claimedTitle"] = title
            item["spraylandUrl"] = share_url
            item["claimedMode"] = use_mode
            item["claimedAt"] = int(time.time())

            claimed_rec = {
                "parcelId": pid,
                "customName": title,
                "hotspotName": item["hotspotName"],
                "trafficScore": item["trafficScore"],
                "spraylandUrl": share_url,
                "mapsUrl": item["mapsUrl"],
                "mode": use_mode,
                "leaseExpiresAt": str(parcel.get("leaseExpiresAt") or ""),
            }
            camp.setdefault("claimed", []).append(claimed_rec)
            newly_claimed.append(claimed_rec)
            track_land(
                pid,
                name=title,
                lat=item["lat"],
                lng=item["lng"],
                status=str(parcel.get("stewardStatus") or "dormant"),
                lease_expires_at=str(parcel.get("leaseExpiresAt") or ""),
                state_dir=state_dir,
            )
            _save_campaign(camp, state_dir)
            if pace_sec > 0 and len(newly_claimed) < int(max_claims):
                time.sleep(pace_sec)
            continue

        # Handle non-ok claim responses cleanly
        err_msg = str(res.get("error") or "Claim failed")
        http_code = int(res.get("http_status") or 0)

        if http_code == 409 or "already claimed" in err_msg.lower() or "overlap" in err_msg.lower():
            item["status"] = "skipped"
            item["skipReason"] = err_msg[:120]
            camp.setdefault("skipped", []).append(item["parcelId"])
            _save_campaign(camp, state_dir)
            continue

        if _is_slot_limit_error(err_msg, res.get("data")):
            stop_reason = "paused_slots"
            stop_detail = err_msg
            camp["status"] = "paused_slots"
            camp["last_error"] = err_msg[:220]
            _save_campaign(camp, state_dir)
            break

        is_cd, wait_s = _is_cooldown_error(err_msg, http_code)
        if is_cd:
            stop_reason = "paused_cooldown"
            stop_detail = err_msg
            retry_after_s = wait_s
            camp["status"] = "paused_cooldown"
            camp["next_retry_at"] = int(time.time()) + wait_s + 5
            camp["last_error"] = err_msg[:220]
            _save_campaign(camp, state_dir)
            break

        # Other unexpected error -> stop safely without burning retries
        stop_reason = "error"
        stop_detail = err_msg
        camp["status"] = "ready"
        camp["last_error"] = err_msg[:220]
        _save_campaign(camp, state_dir)
        break

    remaining = [q for q in camp["queue"] if q.get("status") == "queued"]
    if camp["status"] == "running":
        camp["status"] = "completed" if not remaining else "ready"
        _save_campaign(camp, state_dir)

    lines = [f"🎯 Target Campaign: {camp['display_name']}"]
    if newly_claimed:
        lines.append(f"✅ Claimed {len(newly_claimed)} new high-traffic land(s) [{use_mode}]:")
        for i, c in enumerate(newly_claimed, 1):
            lines.append(f"{i}. {c['customName']} (score {c['trafficScore']})")
            lines.append(f"   🔗 {c['spraylandUrl']}")
    else:
        lines.append("ℹ️ No new lands claimed on this pass.")

    if stop_reason == "paused_slots":
        lines.append(f"\n⏳ Reached current claim slot cap ({use_mode}): {stop_detail[:180]}")
        if use_mode in ("owner", "hybrid") and get_owner_pairing(state_dir):
            lines.append("💡 Tap 🤖 Claim via Agent Slots Too below to keep claiming here with your autonomous agent slots, OR tap 🏗️ Solidify on a land to free/unlock more slots!")
        else:
            lines.append("💡 Solidify & awaken these lands to unlock more slots — campaign saved and ready to resume!")
    elif stop_reason == "paused_cooldown":
        lines.append(f"\n⏱️ Paused cleanly for SPRAY.LAND rate-limit cooldown (~{retry_after_s}s). I'll automatically resume claiming in {camp['display_name']} once it clears!")
    elif stop_reason == "error" and stop_detail:
        lines.append(f"\n⚠️ Stopped cleanly: {stop_detail[:180]}")
    elif remaining:
        lines.append(f"\n📍 {len(remaining)} more verified high-traffic open parcels still queued in {camp['display_name']}!")
    else:
        lines.append(f"\n🏁 Claimed all queued high-traffic open spots in {camp['display_name']}!")

    return {
        "ok": True,
        "campaign_id": camp_id,
        "display_name": camp["display_name"],
        "mode": use_mode,
        "claimed_count": len(newly_claimed),
        "claimed": newly_claimed,
        "remaining_count": len(remaining),
        "stop_reason": stop_reason,
        "retry_after_s": retry_after_s,
        "card": "\n".join(lines),
    }


def build_claim_result_inline_rows(res: Dict[str, Any], state_dir: Optional[Path] = None) -> List[List[Dict[str, str]]]:
    cid = res["campaign_id"]
    rows: List[List[Dict[str, str]]] = []
    for c in (res.get("claimed") or [])[:4]:
        short = str(c.get("customName") or c["parcelId"])[:16]
        rows.append([
            {"text": f"🔗 {short}", "url": c["spraylandUrl"]},
            {"text": f"🏗️ Solidify {short}", "callback_data": f"spl:solidify:{c['parcelId']}"},
        ])

    rem = int(res.get("remaining_count", 0))
    if rem > 0:
        if res.get("stop_reason") == "paused_slots" and res.get("mode") in ("owner", "hybrid"):
            rows.append([
                {"text": "🤖 Keep Claiming (Agent Slots)", "callback_data": f"spl:tagent:{cid}"},
                {"text": "🛑 Stop Target", "callback_data": f"spl:tstop:{cid}"},
            ])
        else:
            rows.append([
                {"text": f"🚀 Claim More Here ({rem} left)", "callback_data": f"spl:tauto:{cid}"},
                {"text": "🛑 Stop Target", "callback_data": f"spl:tstop:{cid}"},
            ])
    return rows


def stop_campaign(camp_id: str, state_dir: Optional[Path] = None) -> Dict[str, Any]:
    camp = load_campaign(camp_id, state_dir)
    if not camp:
        return {"ok": False, "error": f"Campaign '{camp_id}' not found."}
    camp["status"] = "stopped"
    camp["auto_resume"] = False
    _save_campaign(camp, state_dir)
    return {
        "ok": True,
        "campaign_id": camp_id,
        "card": f"🛑 Stopped target campaign in {camp['display_name']} ({len(camp.get('claimed') or [])} land(s) claimed).",
    }


def resume_due_campaigns(*, notify: bool = False, state_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Called by watchdog / boot recovery to resume cooldown-paused auto-claim campaigns."""
    now = int(time.time())
    results: List[Dict[str, Any]] = []
    for camp in list_campaigns(state_dir):
        if not camp.get("auto_resume"):
            continue
        st = camp.get("status")
        if st == "paused_cooldown" and now >= int(camp.get("next_retry_at", 0)):
            r = run_campaign_claims(camp["campaign_id"], max_claims=10, mode=camp.get("preferred_mode"), auto_resume=True, state_dir=state_dir)
            results.append(r)
            if notify and r.get("claimed_count", 0) > 0:
                send_telegram(r["card"], inline_rows=build_claim_result_inline_rows(r, state_dir))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND Target City / Neighborhood Max-Land Engine")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pl = sub.add_parser("plan", help="Discover high-traffic easy-access open spots in any city or part of a city")
    p_pl.add_argument("--area", required=True, help="City or neighborhood e.g. 'Mission District, San Francisco'")
    p_pl.add_argument("--max-hotspots", type=int, default=10)
    p_pl.add_argument("--per-hotspot", type=int, default=4)
    p_pl.add_argument("--offline-ai", action="store_true", help="Skip Venice LLM hotspot enrichment (OSM only)")
    p_pl.add_argument("--notify", action="store_true", help="Send ranked target card + inline buttons to Telegram")
    p_pl.add_argument("--card", action="store_true")

    p_rn = sub.add_parser("run", help="Execute max-land claiming on a planned target campaign")
    p_rn.add_argument("--campaign", required=True)
    p_rn.add_argument("--max-claims", type=int, default=20)
    p_rn.add_argument("--mode", default=None, choices=["owner", "agent", "hybrid"])
    p_rn.add_argument("--notify", action="store_true")
    p_rn.add_argument("--card", action="store_true")

    p_ls = sub.add_parser("list", help="List saved target campaigns")
    p_ls.add_argument("--card", action="store_true")

    p_st = sub.add_parser("stop", help="Stop an active target campaign")
    p_st.add_argument("--campaign", required=True)

    args = parser.parse_args()
    if args.cmd == "plan":
        res = plan_target_campaign(
            args.area,
            max_hotspots=args.max_hotspots,
            parcels_per_hotspot=args.per_hotspot,
            use_ai=not args.offline_ai,
        )
        if not res.get("ok"):
            print(json.dumps(res, indent=2))
            return 2
        camp = res["campaign"]
        card = format_campaign_card(camp)
        if args.notify:
            send_telegram(card, inline_rows=build_campaign_inline_rows(camp))
        print(card if args.card else json.dumps(res, indent=2))
        return 0

    if args.cmd == "run":
        res = run_campaign_claims(args.campaign, max_claims=args.max_claims, mode=args.mode)
        if args.notify and res.get("ok"):
            send_telegram(res["card"], inline_rows=build_claim_result_inline_rows(res))
        print(res["card"] if (args.card and res.get("card")) else json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2

    if args.cmd == "list":
        camps = list_campaigns()
        if args.card:
            if not camps:
                print("🎯 No target city/area campaigns yet. Type `/target Mission District, San Francisco` or any city/neighborhood!")
            else:
                lines = [f"🎯 Target Area Campaigns ({len(camps)}):"]
                for c in camps[:6]:
                    rem = sum(1 for q in c.get("queue", []) if q.get("status") == "queued")
                    lines.append(
                        f"• `{c['campaign_id']}` — {c['display_name']} ({c['status']} · "
                        f"{len(c.get('claimed') or [])} claimed · {rem} queued)"
                    )
                print("\n".join(lines))
        else:
            print(json.dumps({"ok": True, "campaigns": camps}, indent=2))
        return 0

    if args.cmd == "stop":
        res = stop_campaign(args.campaign)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
