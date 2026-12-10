#!/usr/bin/env python3
"""
spray_director.py — Interactive AI 3D Art Director, Concept Improver & Stage-1 Rough Studio Preview.

Solves two core UX problems at once:
1. NEVER blindly drops a random catalog prop onto a Land — ALWAYS asks what to put on the land,
   what theme/vibe, and what description to use (supporting both specific ideas AND general vibes
   where the agent expands and fills in the rest cleanly).
2. Actively improves the 3D model idea & sculptural quality before sending it to the Local GPU
   3D Studio / PyMeshLab quality-polish pipeline, and renders a crisp Stage-1 Rough Studio Preview
   Card first so the user can:
     - 🚀 Build Full 3D (.glb) directly from that exact approved rough concept image,
     - ✨ Improve Idea More (iterate for higher sculptural/material quality),
     - 🔍 Browse 6 Repos Instead (with live Draco + Meshopt Three.js PBR previews), or
     - ❌ Cancel.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import secrets
import sys
import textwrap
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from spray_confirm import get_state_dir
from spray_http import call_mcp_tool, http_request_json, parcel_web_url
from spray_models3d import stage_custom_generated_preview
from spray_notify import _tg_photo_delivered, send_photo, send_telegram
from spray_validate import sanitize_description, sanitize_title
from spray_venice import VENICE_BASE_URL, resolve_venice_key, venice_chat_complete


def find_font_path(font_hint: str = "Open Sans Bold") -> Path:
    repo_root = Path(__file__).resolve().parent.parent
    candidates = [
        repo_root / "assets" / "fonts" / "OpenSans-Bold.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
        Path(r"C:\Windows\Fonts\segoeuib.ttf"),
        Path(r"C:\Windows\Fonts\arialbd.ttf"),
    ]
    for p in candidates:
        if p.exists():
            return p
    raise FileNotFoundError(f"No bold TTF font found for {font_hint}")


def generate_venice_concept_image(
    prompt: str,
    *,
    width: int = 1024,
    height: int = 1024,
    model: str = "z-image-turbo",
) -> Optional[Image.Image]:
    """Generate a fast Stage-1 Rough Studio Concept image via Venice's image API (no 3D mesh deps required)."""
    key = resolve_venice_key()
    if not key:
        return None
    for cand_model in (model, "flux-2-pro", "seedream-v5-5", "venice-sd35"):
        code, resp, _ = http_request_json(
            "POST",
            f"{VENICE_BASE_URL}/image/generate",
            headers={"Authorization": f"Bearer {key}"},
            body={
                "model": cand_model,
                "prompt": prompt,
                "width": width,
                "height": height,
                "safe_mode": False,
                "hide_watermark": True,
                "format": "png",
            },
            timeout=65.0,
        )
        if code == 200 and isinstance(resp, dict):
            imgs = resp.get("images") or []
            if imgs and isinstance(imgs[0], str):
                try:
                    raw = base64.b64decode(imgs[0])
                    return Image.open(io.BytesIO(raw)).convert("RGBA")
                except Exception:
                    continue
    return None

VIBE_PRESETS: Dict[str, Dict[str, str]] = {
    "coastal": {
        "label": "🌊 Coastal Landmark",
        "idea": "sculptural maritime lighthouse beacon monument with copper lantern gallery and fluted stone tower",
        "theme": "Coastal Maritime Architecture — fluted white stone, weathered bronze, warm glowing lantern",
    },
    "cyber": {
        "label": "⚡ Cyberpunk Chrome & Neon",
        "idea": "futuristic chrome and obsidian cyber monolith sculpture with glowing cyan neon rings",
        "theme": "Cyberpunk Chrome & Neon — mirror chrome, matte obsidian, luminous cyan/magenta accents",
    },
    "luxury": {
        "label": "🏆 24k Gold Monument",
        "idea": "museum-grade solid 24k gold and polished chrome sculptural centerpiece trophy on a dark stone pedestal",
        "theme": "24k Gold Luxury Monument — polished gold, brushed steel, smooth bevelled details",
    },
    "nature": {
        "label": "🌿 Botanical / Nature AR",
        "idea": "bioluminescent crystal tree and carved basalt sanctuary fountain sculpture",
        "theme": "Botanical Fantasy AR — sculpted natural wood, carved stone, soft bioluminescent crystal glow",
    },
    "surprise": {
        "label": "🎲 Agent Designs Best Concept",
        "idea": "iconic site-specific AR landmark sculpture inspired by the surrounding neighborhood",
        "theme": "Signature Public Art — bold silhouette, tactile mixed metals & stone, grounded sculptural plinth",
    },
}


def _concepts_dir(state_dir: Optional[Path] = None) -> Path:
    d = get_state_dir(state_dir) / "concepts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save_concept(rec: Dict[str, Any], state_dir: Optional[Path] = None) -> Path:
    p = _concepts_dir(state_dir) / f"{rec['concept_id']}.json"
    p.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    return p


def load_concept(concept_id: str, state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    safe = "".join(c for c in concept_id if c.isalnum() or c in ("_", "-"))
    p = _concepts_dir(state_dir) / f"{safe}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def build_land_design_prompt_card(
    parcel_id: str,
    *,
    land_name: str = "",
    mode: str = "hybrid",
    state_dir: Optional[Path] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    """Ask the user what to build on a land, what theme/vibe, and what description to use."""
    name = land_name.strip()
    if not name:
        try:
            lr = call_mcp_tool("get_land", {"parcelId": parcel_id}, mode=mode, state_dir=state_dir, timeout=12.0)
            if lr.get("ok") and isinstance(lr.get("data"), dict):
                pobj = lr["data"].get("parcel") if isinstance(lr["data"].get("parcel"), dict) else lr["data"]
                name = str((pobj or {}).get("customName") or "").strip()
        except Exception:
            pass
    hdr = name if (name and not name.upper().startswith("GLAND-")) else "Your Land"
    url = parcel_web_url(parcel_id)
    text = (
        f"🎨 Design Your Land — {hdr}\n"
        f"🔗 {url}\n\n"
        "Before I build or place anything, tell me what you'd like:\n"
        "1. What to put on it (a specific idea OR a general vibe like \"a coastal lighthouse\", \"neon cyber monument\", or \"cozy garden\")\n"
        "2. Theme or style (optional — I'll elevate the 3D design automatically)\n"
        "3. Title & description (optional — leave it general and I'll write a clean title and description for you)\n\n"
        "Reply with your idea, or tap a quick style below and I'll sketch a rough concept preview first!"
    )
    rows: List[List[Dict[str, str]]] = [
        [
            {"text": "🌊 Coastal Landmark", "callback_data": f"spl:idea:{parcel_id}:coastal"},
            {"text": "⚡ Cyberpunk Neon", "callback_data": f"spl:idea:{parcel_id}:cyber"},
        ],
        [
            {"text": "🏆 24k Gold Monument", "callback_data": f"spl:idea:{parcel_id}:luxury"},
            {"text": "🌿 Botanical AR", "callback_data": f"spl:idea:{parcel_id}:nature"},
        ],
        [
            {"text": "🎲 Surprise Me (AI Designs)", "callback_data": f"spl:idea:{parcel_id}:surprise"},
        ],
        [
            {"text": "🎯 Free IRL Quest", "callback_data": f"spl:quest:{parcel_id}"},
            {"text": "🎮 Add Activity", "callback_data": f"spl:act:{parcel_id}"},
        ],
        [
            {"text": "🔗 Visit Live on SPRAY.LAND", "url": url},
        ],
    ]
    return text, rows


def _trim_phrase(text: str, limit: int = 115) -> str:
    s = " ".join(str(text or "").split()).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit].rsplit(" ", 1)[0].rstrip(",;:- ")
    dangling = {"and", "or", "with", "for", "of", "to", "in", "on", "the", "a", "an", "by"}
    parts = cut.split()
    while len(parts) > 3 and parts[-1].lower().rstrip(",;:") in dangling:
        parts.pop()
    return " ".join(parts).rstrip(",;:- ") + "..."


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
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
    i0, i1 = s.find("{"), s.rfind("}")
    if i0 != -1 and i1 > i0:
        try:
            return json.loads(s[i0 : i1 + 1])
        except Exception:
            return None
    return None


def refine_3d_idea(
    *,
    idea: str,
    theme: str = "",
    user_description: str = "",
    user_title: str = "",
    parcel_name: str = "",
    iteration: int = 1,
    previous_brief: Optional[Dict[str, Any]] = None,
    offline: bool = False,
) -> Dict[str, Any]:
    """
    Use Venice `architect_3d` (with clean deterministic fallback if offline) to actively
    upgrade any general or specific 3D idea into a high-detail sculptural brief ready for
    Blender-grade 3D generation + SPRAY.LAND compliant Title (3–48) & Description (10–240).
    """
    raw_idea = (idea or "").strip() or "iconic modern AR plaza landmark sculpture"
    raw_theme = (theme or "").strip() or "Architectural Mixed Metals, Stone & Subtle Emissive Accents"

    def _fallback_brief() -> Dict[str, Any]:
        pretty_idea = raw_idea.strip().title() if raw_idea.islower() else raw_idea.strip()
        base_title = sanitize_title(user_title or pretty_idea[:44], fallback="Sculptural Landmark")
        upgraded = (
            f"High-detail museum-grade 3D sculpture of {raw_idea}, theme: {raw_theme}, "
            "bold unmistakable 360-degree silhouette, crisp smooth bevelled architectural edges, "
            "contrasting tactile PBR materials (brushed metal, polished accents, matte carved stone), "
            "solid grounded octagonal pedestal plinth at base, sturdy watertight geometry optimized for AR"
        )
        if iteration > 1:
            upgraded += ", intricate relief engraving, layered ornamental trim, dramatic studio rim highlights"
        theme_short = raw_theme.split("—")[0].strip()
        loc_part = f" for {parcel_name}" if parcel_name else ""
        desc_src = user_description.strip() or f"A sculptural {raw_idea} crafted in {theme_short} style{loc_part}, grounded on a carved stone plinth."
        return {
            "title": base_title,
            "theme": raw_theme[:96],
            "description": sanitize_description(desc_src, fallback="High-detail custom 3D sculpture crafted for AR display."),
            "improved_prompt": upgraded,
            "recommended_height_m": 2.6,
            "quality_upgrades": [
                "Upgraded silhouette & architectural relief detail for crisp 3D sculpting",
                "Balanced reflective metal & matte stone PBR materials for AR daylight/night contrast",
                "Anchored onto a clean grounded pedestal plinth (1 unit = 1m, zero floating parts)",
            ],
            "director_model": "deterministic_director",
        }

    if offline:
        return _fallback_brief()

    sys_msg = (
        "You are an elite 3D Art Director designing outdoor AR monuments for SPRAY.LAND (1 unit = 1 meter, Y-up, grounded at Y=0). "
        "Your job is to take even a short or general user idea and SIGNIFICANTLY IMPROVE its 3D sculptural quality, silhouette, "
        "architectural/surface detail, material richness (PBR metals, carved stone, wood, glowing accents), and AR readability before "
        "it goes into 3D sculpting & Blender-grade mesh polishing.\n"
        "Return ONLY valid JSON with these exact keys:\n"
        '{"title":"3-48 chars single-line clean title, NO URLs",'
        '"theme":"short crisp theme label (<=80 chars)",'
        '"description":"10-220 chars, <=40 words, engaging plain English, NO URLs or links",'
        '"improved_prompt":"detailed 45-85 word sculptural 3D studio prompt specifying form, intricate relief details, PBR materials, grounded base plinth, and balanced watertight geometry (no tiny floating wires)",'
        '"recommended_height_m":2.6,'
        '"quality_upgrades":["complete concise bullet (<=78 chars) on silhouette/geometry upgrade","complete concise bullet (<=78 chars) on PBR material upgrade","complete concise bullet (<=78 chars) on grounded watertight base"]}'
    )
    user_lines = [
        f"User idea: {raw_idea}",
        f"Requested theme/vibe: {raw_theme}",
    ]
    if parcel_name:
        user_lines.append(f"Real-world Land location/name: {parcel_name}")
    if user_title:
        user_lines.append(f"User preferred title (keep/polish <=48 chars): {user_title}")
    if user_description:
        user_lines.append(f"User preferred description (keep intent, ensure 10-220 chars, <=40 words, no URLs): {user_description}")
    if previous_brief and iteration > 1:
        user_lines.append(
            f"Iteration #{iteration} UPGRADE: Elevate this previous draft to even higher sculptural detail, cleaner silhouette, "
            f"and richer material contrast: {previous_brief.get('improved_prompt', '')[:300]}"
        )

    for try_role in ("architect_3d", "fast_scout"):
        res = venice_chat_complete(
            role=try_role,
            system_prompt=sys_msg,
            user_prompt="\n".join(user_lines),
            max_tokens=2000,
            temperature=0.55 if iteration == 1 else 0.72,
        )
        if not res.get("ok"):
            continue
        parsed = _extract_json(str(res.get("content") or ""))
        if isinstance(parsed, dict) and parsed.get("improved_prompt"):
            h_raw = parsed.get("recommended_height_m", 2.6)
            try:
                h_val = max(1.2, min(4.5, float(h_raw)))
            except Exception:
                h_val = 2.6
            ups = [_trim_phrase(str(u), 115) for u in (parsed.get("quality_upgrades") or []) if str(u).strip()][:3]
            if not ups:
                ups = ["Enhanced 3D silhouette, relief detail & PBR material contrast", "Grounded onto an AR-ready plinth"]
            return {
                "title": sanitize_title(user_title or str(parsed.get("title") or raw_idea), fallback="Sculptural Landmark"),
                "theme": _trim_phrase(str(parsed.get("theme") or raw_theme), 90),
                "description": sanitize_description(
                    str(parsed.get("description") or user_description or raw_idea),
                    fallback="High-detail custom 3D sculpture crafted for AR display.",
                ),
                "improved_prompt": str(parsed["improved_prompt"]).strip()[:900],
                "recommended_height_m": round(h_val, 2),
                "quality_upgrades": ups,
                "director_model": str(res.get("model") or try_role),
            }

    return _fallback_brief()


def _load_ttf(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.truetype(str(find_font_path("Open Sans Bold")), size)
    except Exception:
        return ImageFont.load_default()


def render_rough_concept_sheet(
    concept_img: Image.Image,
    out_path: Path,
    *,
    title: str,
    theme: str,
    description: str,
    upgrades: List[str],
    parcel_id: str = "",
    iteration: int = 1,
    height_m: float = 2.6,
) -> Path:
    """Render a crisp 1120x700 Stage-1 Rough Studio Concept Preview card for Telegram mobile."""
    W, H = 1120, 700
    canvas = Image.new("RGB", (W, H), (10, 15, 24))
    draw = ImageDraw.Draw(canvas)

    f_hdr = _load_ttf(20)
    f_sub = _load_ttf(14)
    f_lbl = _load_ttf(13)
    f_val = _load_ttf(15)
    f_body = _load_ttf(14)
    f_pill = _load_ttf(13)

    # Top header bar
    draw.rectangle([0, 0, W, 62], fill=(15, 23, 38))
    draw.line([(0, 62), (W, 62)], fill=(38, 62, 92), width=2)
    draw.text((22, 12), f"SPRAY.LAND DESIGN STUDIO  |  {title[:42]}", fill=(0, 245, 212), font=f_hdr)
    land_lbl = parcel_id if (parcel_id and not parcel_id.upper().startswith("GLAND-")) else ""
    sub = f"Rough Concept Preview (v{iteration})  ·  Target Height: {height_m:g}m" + (f"  ·  {land_lbl}" if land_lbl else "")
    draw.text((22, 38), sub, fill=(160, 188, 220), font=f_sub)

    # Pill badge top-right
    draw.rounded_rectangle([W - 252, 16, W - 20, 46], radius=8, fill=(58, 38, 12), outline=(255, 209, 102), width=1)
    draw.text((W - 234, 23), "ROUGH CONCEPT PREVIEW", fill=(255, 218, 122), font=f_pill)

    # Left panel: Studio Rough Concept Visual (560x560)
    lx, ly, ls = 20, 78, 560
    draw.rounded_rectangle([lx - 2, ly - 2, lx + ls + 2, ly + ls + 2], radius=12, fill=(18, 26, 40), outline=(44, 64, 92), width=2)
    art = concept_img.convert("RGB").resize((ls, ls), Image.Resampling.LANCZOS)
    canvas.paste(art, (lx, ly))
    draw.rounded_rectangle([lx + 10, ly + 10, lx + 216, ly + 36], radius=6, fill=(10, 15, 24), outline=(58, 86, 120), width=1)
    draw.text((lx + 18, ly + 16), "CONCEPT SKETCH PREVIEW", fill=(199, 226, 255), font=f_lbl)

    # Right panel: Improved 3D Brief, Title, Theme, Description & Quality Upgrades
    rx, ry, rw, rh = 600, 78, 500, 560
    draw.rounded_rectangle([rx, ry, rx + rw, ry + rh], radius=12, fill=(15, 23, 38), outline=(44, 64, 92), width=2)
    cy = ry + 18

    def draw_section(lbl: str, body: str, color=(232, 241, 255), wrap_w: int = 44) -> None:
        nonlocal cy
        draw.text((rx + 18, cy), lbl, fill=(0, 245, 212), font=f_lbl)
        cy += 20
        for ln in textwrap.wrap(body, width=wrap_w)[:5]:
            draw.text((rx + 18, cy), ln, fill=color, font=f_body)
            cy += 20
        cy += 12

    draw_section("TITLE", title, color=(255, 255, 255), wrap_w=42)
    draw_section("THEME & STYLE", theme, color=(255, 218, 122), wrap_w=44)
    draw_section("DESCRIPTION", description, color=(212, 228, 248), wrap_w=46)

    draw.text((rx + 18, cy), "HOW WE UPGRADED THIS 3D DESIGN", fill=(0, 245, 212), font=f_lbl)
    cy += 22
    max_y = ry + rh - 22
    for u in upgrades[:3]:
        wrapped = textwrap.wrap(f"• {u}", width=46)[:3]
        for ln in wrapped:
            if cy + 20 > max_y:
                break
            draw.text((rx + 18, cy), ln, fill=(155, 238, 198), font=f_body)
            cy += 20
        cy += 6

    # Footer bar
    draw.rectangle([0, H - 48, W, H], fill=(15, 23, 38))
    draw.line([(0, H - 48), (W, H - 48)], fill=(38, 62, 92), width=2)
    draw.text((22, H - 33), "Next: Build & Polish Full 3D Model + 3-Angle Preview", fill=(210, 226, 245), font=f_sub)
    draw.text((W - 432, H - 33), "Tap Build 3D, Edit Title/Desc, Improve, or Cancel", fill=(0, 245, 212), font=f_sub)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG", optimize=True)
    return out_path


def build_concept_inline_rows(concept_id: str, parcel_id: str) -> List[List[Dict[str, str]]]:
    return [
        [
            {"text": "🚀 Build Full 3D Model", "callback_data": f"spl:buildc:{concept_id}"},
            {"text": "✨ Improve Idea More", "callback_data": f"spl:imprc:{concept_id}"},
        ],
        [
            {"text": "✏️ Edit Title / Desc", "callback_data": f"spl:editc:{concept_id}"},
            {"text": "🔗 Open Land", "url": parcel_web_url(parcel_id)},
        ],
        [
            {"text": "❌ Cancel", "callback_data": f"spl:cancelc:{concept_id}"},
        ],
    ]


def build_concept_caption(rec: Dict[str, Any]) -> str:
    brief = rec.get("brief") or {}
    parcel_id = str(rec.get("parcel_id") or "")
    parcel_name = str(rec.get("parcel_name") or "").strip()
    land_lbl = parcel_name if (parcel_name and not parcel_name.upper().startswith("GLAND-")) else "Your Land"
    iteration = int(rec.get("iteration") or 1)
    upgrades_txt = "\n".join(f"  + {u}" for u in (brief.get("quality_upgrades") or [])[:3])
    caption = (
        f"🎨 Rough Concept Preview (v{iteration}) — {brief.get('title', '')}\n"
        f"• Theme: {brief.get('theme', '')}\n"
        f"• Description: {brief.get('description', '')}\n"
        f"• Design Upgrades:\n{upgrades_txt}\n"
        f"• Land: {land_lbl}\n"
        "Tap 🚀 Build Full 3D Model, ✏️ Edit Title / Desc, or ✨ Improve Idea More!"
    )
    if len(caption) > 1000:
        caption = caption[:995] + "..."
    return caption


def _pending_edit_path(state_dir: Optional[Path] = None) -> Path:
    return _concepts_dir(state_dir) / "_pending_edit.json"


def _load_all_pending_edits(state_dir: Optional[Path] = None) -> Dict[str, Any]:
    p = _pending_edit_path(state_dir)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_all_pending_edits(data: Dict[str, Any], state_dir: Optional[Path] = None) -> None:
    p = _pending_edit_path(state_dir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


def set_pending_edit(
    chat_id: str,
    concept_id: str,
    field: str = "both",
    *,
    ttl_s: int = 900,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Arm an active Telegram reply edit session (title, description, or both) for a chat."""
    cid = str(chat_id).strip()
    fld = field if field in ("title", "description", "both") else "both"
    now = int(time.time())
    entry = {
        "chat_id": cid,
        "concept_id": str(concept_id).strip(),
        "field": fld,
        "created_at": now,
        "expires_at": now + max(60, int(ttl_s)),
    }
    data = _load_all_pending_edits(state_dir)
    data[cid] = entry
    _save_all_pending_edits(data, state_dir)
    return entry


def get_pending_edit(chat_id: str, state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Return active non-expired pending edit for chat_id, auto-clearing stale entries."""
    cid = str(chat_id).strip()
    data = _load_all_pending_edits(state_dir)
    entry = data.get(cid)
    if not isinstance(entry, dict):
        return None
    if int(entry.get("expires_at") or 0) <= int(time.time()):
        data.pop(cid, None)
        _save_all_pending_edits(data, state_dir)
        return None
    return entry


def clear_pending_edit(chat_id: str, state_dir: Optional[Path] = None) -> bool:
    cid = str(chat_id).strip()
    data = _load_all_pending_edits(state_dir)
    if cid in data:
        data.pop(cid, None)
        _save_all_pending_edits(data, state_dir)
        return True
    return False


def build_edit_menu_card(
    concept_id: str,
    state_dir: Optional[Path] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    """Build the 1-tap inline menu for editing a rough concept's Title and/or Description."""
    rec = load_concept(concept_id, state_dir)
    if not rec:
        return ("❌ That concept preview is no longer available.", [])
    brief = rec.get("brief") or {}
    title = str(brief.get("title") or "")
    desc = str(brief.get("description") or "")
    words = len(desc.split())
    text = (
        f"✏️ Edit Title or Description — {title}\n"
        f"• Current Title ({len(title)}/48 chars):\n  {title}\n"
        f"• Current Description ({len(desc)}/240 chars · {words}/45 words):\n  {desc}\n\n"
        "Tap what you'd like to update below — I'll refresh your preview right away without changing the artwork:"
    )
    rows = [
        [
            {"text": "🏷️ Edit Title", "callback_data": f"spl:editt:{concept_id}"},
            {"text": "📝 Edit Description", "callback_data": f"spl:editd:{concept_id}"},
        ],
        [
            {"text": "✏️ Edit Both (Title | Desc)", "callback_data": f"spl:editb:{concept_id}"},
        ],
        [
            {"text": "↩️ Cancel Edit", "callback_data": f"spl:editx:{concept_id}"},
        ],
    ]
    return (text, rows)


def parse_both_edit_text(raw_text: str) -> Tuple[Optional[str], Optional[str]]:
    """Parse user reply for 'Edit Both': supports 'Title | Desc', two lines, or labeled Title:/Description:."""
    s = (raw_text or "").strip()
    if not s:
        return (None, None)
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    lbl_title: Optional[str] = None
    lbl_desc_parts: List[str] = []
    saw_label = False
    for ln in lines:
        low = ln.lower()
        if low.startswith("title:"):
            lbl_title = ln.split(":", 1)[1].strip()
            saw_label = True
        elif low.startswith("description:") or low.startswith("desc:"):
            lbl_desc_parts.append(ln.split(":", 1)[1].strip())
            saw_label = True
        elif saw_label:
            lbl_desc_parts.append(ln)
    if saw_label:
        return (lbl_title or None, " ".join(lbl_desc_parts).strip() or None)
    if "|" in s:
        left, right = s.split("|", 1)
        return (left.strip() or None, right.strip() or None)
    if len(lines) >= 2:
        return (lines[0], " ".join(lines[1:]).strip() or None)
    # Single plain line with no separator: treat as new title if short (<=48 chars), else description
    if len(s) <= 48:
        return (s, None)
    return (None, s)


def update_concept_metadata(
    concept_id: str,
    *,
    new_title: Optional[str] = None,
    new_description: Optional[str] = None,
    send_tg: bool = True,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Update a rough concept's Title and/or Description, re-render its PNG sheet instantly, and push to Telegram."""
    rec = load_concept(concept_id, state_dir)
    if not rec:
        return {"ok": False, "error": f"Concept '{concept_id}' not found."}
    if rec.get("status") == "cancelled":
        return {"ok": False, "error": f"Concept '{concept_id}' was already cancelled."}

    brief = dict(rec.get("brief") or {})
    notes: List[str] = []

    if new_title is not None and new_title.strip():
        raw_t = " ".join(new_title.split()).strip()
        clean_t = sanitize_title(raw_t, fallback=str(brief.get("title") or "Sculptural Landmark"))
        if clean_t != raw_t:
            notes.append(f"Title adjusted to fit SPRAY.LAND limits ({len(clean_t)}/48 chars)")
        brief["title"] = clean_t
        rec["custom_title"] = True

    if new_description is not None and new_description.strip():
        raw_d = " ".join(new_description.split()).strip()
        clean_d = sanitize_description(raw_d, fallback=str(brief.get("description") or "Custom 3D sculpture crafted for AR display."))
        if clean_d != raw_d:
            notes.append(f"Description trimmed to fit SPRAY.LAND limits ({len(clean_d)}/240 chars)")
        brief["description"] = clean_d
        rec["custom_description"] = True

    rec["brief"] = brief
    rec["updated_at"] = int(time.time())

    # Re-render sheet immediately using the exact saved raw concept artwork (zero extra image gen cost!)
    raw_p = Path(rec.get("raw_image_path") or "")
    sheet_p = Path(rec.get("sheet_image_path") or (_concepts_dir(state_dir) / f"{concept_id}_sheet.png"))
    if raw_p.exists():
        concept_img = Image.open(raw_p).convert("RGB")
    else:
        concept_img = _fallback_rough_placeholder_art(str(brief.get("title") or ""), str(brief.get("theme") or ""))

    render_rough_concept_sheet(
        concept_img,
        sheet_p,
        title=str(brief.get("title") or ""),
        theme=str(brief.get("theme") or ""),
        description=str(brief.get("description") or ""),
        upgrades=list(brief.get("quality_upgrades") or []),
        parcel_id=str(rec.get("parcel_name") or ""),
        iteration=int(rec.get("iteration") or 1),
        height_m=float(brief.get("recommended_height_m") or 2.6),
    )
    rec["sheet_image_path"] = str(sheet_p)
    _save_concept(rec, state_dir)

    caption = build_concept_caption(rec)
    inline_rows = build_concept_inline_rows(concept_id, str(rec.get("parcel_id") or ""))
    delivered = False
    msg_id = None
    tg_err = None if send_tg else "suppressed (--no-tg)"
    if send_tg:
        tg_res = send_photo(sheet_p, caption=caption, inline_rows=inline_rows)
        delivered, msg_id = _tg_photo_delivered(tg_res)
        if not delivered:
            tg_err = str((tg_res.get("error") if isinstance(tg_res, dict) else None) or "Telegram sendPhoto failed")
    rec["preview_delivered"] = delivered
    rec["preview_tg_message_id"] = msg_id
    rec["preview_sent_at"] = int(time.time()) if delivered else None
    rec["preview_tg_error"] = tg_err
    _save_concept(rec, state_dir)

    out_u: Dict[str, Any] = {
        "ok": True if (not send_tg or delivered) else False,
        "concept": rec,
        "caption": caption,
        "inline_rows": inline_rows,
        "notes": notes,
        "telegram_sent": delivered,
        "preview_delivered": delivered,
        "preview_tg_message_id": msg_id,
    }
    if send_tg and not delivered:
        out_u["error"] = f"Concept preview rendered locally, but Telegram photo delivery failed ({tg_err}). Do NOT reference a preview above."
    return out_u


def _fallback_rough_placeholder_art(title: str, theme: str) -> Image.Image:
    im = Image.new("RGB", (512, 512), (242, 245, 250))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([56, 56, 456, 456], radius=24, fill=(228, 234, 244), outline=(140, 160, 190), width=4)
    d.text((90, 210), title[:30], fill=(24, 34, 52), font=_load_ttf(20))
    d.text((90, 250), theme[:34], fill=(70, 90, 120), font=_load_ttf(14))
    return im


def create_concept_preview(
    *,
    parcel_id: str,
    idea: str = "",
    theme: str = "",
    user_title: str = "",
    user_description: str = "",
    vibe_key: str = "",
    iteration: int = 1,
    previous_brief: Optional[Dict[str, Any]] = None,
    send_tg: bool = True,
    offline: bool = False,
    mode: str = "hybrid",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Improve a user's general or specific 3D idea, fill in SPRAY.LAND-ready title/theme/description,
    render a Stage-1 Rough Studio Concept Preview PNG, and send it to Telegram with 1-tap buttons.
    """
    if vibe_key and vibe_key in VIBE_PRESETS:
        vp = VIBE_PRESETS[vibe_key]
        if not idea:
            idea = vp["idea"]
        if not theme:
            theme = vp["theme"]

    parcel_name = ""
    if not offline and parcel_id:
        try:
            lr = call_mcp_tool("get_land", {"parcelId": parcel_id}, mode=mode, state_dir=state_dir, timeout=10.0)
            if lr.get("ok") and isinstance(lr.get("data"), dict):
                pobj = lr["data"].get("parcel") if isinstance(lr["data"].get("parcel"), dict) else lr["data"]
                parcel_name = str((pobj or {}).get("customName") or "").strip()
        except Exception:
            pass

    brief = refine_3d_idea(
        idea=idea,
        theme=theme,
        user_description=user_description,
        user_title=user_title,
        parcel_name=parcel_name,
        iteration=iteration,
        previous_brief=previous_brief,
        offline=offline,
    )

    concept_id = f"cnc_{secrets.token_hex(5)}"
    cdir = _concepts_dir(state_dir)
    raw_png = cdir / f"{concept_id}_raw.png"
    sheet_png = cdir / f"{concept_id}_sheet.png"

    concept_img: Optional[Image.Image] = None
    if not offline:
        studio_art_prompt = (
            f"Single isolated 3D sculpture of {brief['improved_prompt']}, "
            "centered front-facing 3/4 studio product render, clean studio lighting, "
            "pure seamless light-neutral studio background, full object with base completely visible, zero cropping, no text overlay"
        )
        # Fast studio concept via z-image-turbo (~3s) or flux-3-image fallback!
        concept_img = generate_venice_concept_image(studio_art_prompt, width=1024, height=1024, model="z-image-turbo")

    if concept_img is None:
        if not offline:
            return {"ok": False, "error": "Could not generate rough concept preview image from Venice right now."}
        concept_img = _fallback_rough_placeholder_art(brief["title"], brief["theme"])

    concept_img.convert("RGB").save(raw_png, format="PNG")
    render_rough_concept_sheet(
        concept_img,
        sheet_png,
        title=brief["title"],
        theme=brief["theme"],
        description=brief["description"],
        upgrades=brief["quality_upgrades"],
        parcel_id=parcel_name,
        iteration=iteration,
        height_m=brief["recommended_height_m"],
    )

    rec = {
        "concept_id": concept_id,
        "status": "awaiting_build",
        "created_at": int(time.time()),
        "parcel_id": parcel_id,
        "parcel_name": parcel_name,
        "original_idea": idea,
        "iteration": iteration,
        "custom_title": bool(user_title.strip()),
        "custom_description": bool(user_description.strip()),
        "brief": brief,
        "raw_image_path": str(raw_png),
        "sheet_image_path": str(sheet_png),
    }
    _save_concept(rec, state_dir)

    caption = build_concept_caption(rec)
    inline_rows = build_concept_inline_rows(concept_id, parcel_id)

    delivered = False
    msg_id = None
    tg_err = None if send_tg else "suppressed (--no-tg)"
    if send_tg:
        tg_res = send_photo(sheet_png, caption=caption, inline_rows=inline_rows)
        delivered, msg_id = _tg_photo_delivered(tg_res)
        if not delivered:
            tg_err = str((tg_res.get("error") if isinstance(tg_res, dict) else None) or "Telegram sendPhoto failed")
    rec["preview_delivered"] = delivered
    rec["preview_tg_message_id"] = msg_id
    rec["preview_sent_at"] = int(time.time()) if delivered else None
    rec["preview_tg_error"] = tg_err
    _save_concept(rec, state_dir)

    out_c: Dict[str, Any] = {
        "ok": True if (not send_tg or delivered) else False,
        "concept": rec,
        "caption": caption,
        "inline_rows": inline_rows,
        "telegram_sent": delivered,
        "preview_delivered": delivered,
        "preview_tg_message_id": msg_id,
    }
    if send_tg and not delivered:
        out_c["error"] = f"Concept preview rendered locally, but Telegram photo delivery failed ({tg_err}). Do NOT reference a preview above."
    return out_c


def iterate_concept(
    concept_id: str,
    *,
    feedback: str = "",
    send_tg: bool = True,
    offline: bool = False,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    prev = load_concept(concept_id, state_dir)
    if not prev:
        return {"ok": False, "error": f"Concept '{concept_id}' not found."}
    pb = prev.get("brief") or {}
    new_idea = (prev.get("original_idea") or pb.get("title") or "") + (f" — {feedback}" if feedback else "")
    return create_concept_preview(
        parcel_id=str(prev.get("parcel_id") or ""),
        idea=new_idea.strip(),
        theme=str(pb.get("theme") or ""),
        user_title=str(pb.get("title") or "") if prev.get("custom_title") else "",
        user_description=str(pb.get("description") or "") if prev.get("custom_description") else "",
        iteration=int(prev.get("iteration") or 1) + 1,
        previous_brief=pb,
        send_tg=send_tg,
        offline=offline,
        state_dir=state_dir,
    )


def build_3d_from_concept(
    concept_id: str,
    *,
    scale: float = 1.0,
    rotation_y: float = 0.0,
    send_tg: bool = True,
    offline: bool = False,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Sculpt & polish the exact approved Stage-1 rough concept into a final Three.js PBR .glb draft."""
    rec = load_concept(concept_id, state_dir)
    if not rec:
        return {"ok": False, "error": f"Concept '{concept_id}' not found."}
    brief = rec.get("brief") or {}
    raw_p = Path(rec.get("raw_image_path") or "")
    raw_bytes = raw_p.read_bytes() if raw_p.exists() else None

    res = stage_custom_generated_preview(
        prompt=str(brief.get("improved_prompt") or rec.get("original_idea") or brief.get("title") or ""),
        parcel_id=str(rec.get("parcel_id") or ""),
        title=str(brief.get("title") or ""),
        description=str(brief.get("description") or ""),
        max_height_m=float(brief.get("recommended_height_m") or 2.6),
        style_hint=str(brief.get("theme") or ""),
        scale=scale,
        rotation_y=rotation_y,
        concept_img_bytes=raw_bytes,
        offline=offline,
        send_tg=send_tg,
        state_dir=state_dir,
    )
    if res.get("ok"):
        rec["status"] = "built_3d"
        rec["draft_id"] = (res.get("draft") or {}).get("draft_id")
        _save_concept(rec, state_dir)
    return res


def cancel_concept(concept_id: str, state_dir: Optional[Path] = None) -> Dict[str, Any]:
    rec = load_concept(concept_id, state_dir)
    if not rec:
        return {"ok": False, "error": "That concept preview is no longer available."}
    rec["status"] = "cancelled"
    _save_concept(rec, state_dir)
    return {"ok": True, "concept_id": concept_id, "card": "🗑️ Discarded this rough concept — nothing was built or placed."}


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND AI 3D Art Director & Stage-1 Rough Concept Preview")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ask = sub.add_parser("ask", help="Send the interactive Land Design prompt asking for idea, theme & description")
    p_ask.add_argument("--parcel", required=True)
    p_ask.add_argument("--land-name", default="")
    p_ask.add_argument("--notify", action="store_true")

    p_c = sub.add_parser("concept", help="Improve a general/specific 3D idea and render a Stage-1 rough studio preview")
    p_c.add_argument("--parcel", required=True)
    p_c.add_argument("--idea", default="")
    p_c.add_argument("--theme", default="")
    p_c.add_argument("--title", default="")
    p_c.add_argument("--desc", default="")
    p_c.add_argument("--vibe", default="", choices=["", "coastal", "cyber", "luxury", "nature", "surprise"])
    p_c.add_argument("--offline", action="store_true")
    p_c.add_argument("--no-tg", action="store_true")

    p_i = sub.add_parser("improve", help="Iterate a rough concept for higher sculptural/material quality")
    p_i.add_argument("--concept", required=True)
    p_i.add_argument("--feedback", default="")
    p_i.add_argument("--offline", action="store_true")
    p_i.add_argument("--no-tg", action="store_true")

    p_e = sub.add_parser("edit", help="Edit a rough concept's Title and/or Description and refresh its preview")
    p_e.add_argument("--concept", required=True)
    p_e.add_argument("--title", default=None)
    p_e.add_argument("--desc", default=None)
    p_e.add_argument("--no-tg", action="store_true")

    p_b = sub.add_parser("build", help="Sculpt & polish an approved rough concept into a final 3D .glb PBR preview")
    p_b.add_argument("--concept", required=True)
    p_b.add_argument("--scale", type=float, default=1.0)
    p_b.add_argument("--rot-y", type=float, default=0.0)
    p_b.add_argument("--offline", action="store_true")
    p_b.add_argument("--no-tg", action="store_true")

    args = parser.parse_args()
    if args.cmd == "ask":
        txt, rows = build_land_design_prompt_card(args.parcel, land_name=args.land_name)
        if args.notify:
            send_telegram(txt, inline_rows=rows)
        print(txt)
        return 0
    if args.cmd == "concept":
        res = create_concept_preview(
            parcel_id=args.parcel,
            idea=args.idea,
            theme=args.theme,
            user_title=args.title,
            user_description=args.desc,
            vibe_key=args.vibe,
            send_tg=not args.no_tg,
            offline=args.offline,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2
    if args.cmd == "improve":
        res = iterate_concept(
            args.concept,
            feedback=args.feedback,
            send_tg=not args.no_tg,
            offline=args.offline,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2
    if args.cmd == "edit":
        res = update_concept_metadata(
            args.concept,
            new_title=args.title,
            new_description=args.desc,
            send_tg=not args.no_tg,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "build":
        res = build_3d_from_concept(
            args.concept,
            scale=args.scale,
            rotation_y=args.rot_y,
            send_tg=not args.no_tg,
            offline=args.offline,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
