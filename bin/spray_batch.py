#!/usr/bin/env python3
"""
spray_batch.py — Mandatory Multi-Model Visual Review Gate for Telegram (@your_sprayland_bot).

Whenever multiple custom 3D models are built for a Land (e.g., 21 upright rockets in a ring),
NOTHING is published to SPRAY.LAND until the user reviews previews via inline Telegram buttons
and explicitly picks either:
  • 🔍 Review Each (1 by 1) — inspects full-size 3-angle 3D preview of each model with
    Approve & Next / Reject & Next / Skip / Back / Approve All Remaining / Summary & Publish
  • ✅ Approve All (Sign) — queues all approved items paced cleanly (12s apart, respects the
    25-item pending approvals soft cap so none vanish hidden) with confirm-on-other-device notice
  • ⚡ Approve All Instantly — publishes via agent wallet with no mobile signatures required
  • ❌ Reject All — discards the entire batch cleanly without touching SPRAY.LAND

Every `.glb` in the batch is audited with `inspect_glb_orientation` (catching inverted/mirrored
UVs AND disconnected floating Z-up parts) and rendered from the actual exported `.glb` bytes!
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import secrets
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from spray_confirm import PREVIEW_TOKEN_TTL_S, get_state_dir, mint_token
from spray_http import call_mcp_tool, parcel_web_url
from spray_models3d import (
    PENDING_QUEUE_SOFT_CAP,
    _previews_dir,
    _save_draft,
    approve_and_place_draft,
    call_studio_render_preview,
    is_human_inline_authorized,
    is_telegram_preview_gated,
    load_draft,
)
from spray_notify import _tg_photo_delivered, send_photo, send_telegram
from spray_preview import parse_glb_triangles, render_preview_png
from spray_validate import format_user_error, inspect_glb_orientation, sanitize_description, sanitize_title

logger = logging.getLogger(__name__)

BATCH_PUBLISH_PACE_S = 12.0
MULTI_LAND_AGENT_PACE_S = 5.0
SHEET_COLS = 4
SHEET_ROWS = 2
SHEET_MAX_PER_PAGE = SHEET_COLS * SHEET_ROWS  # 8 zoomed hero tiles per contact sheet


def _is_valid_parcel_id(pid: str) -> bool:
    s = str(pid or "").strip().upper()
    return s.startswith("GLAND-") and len(s) >= 10


def _normalize_claim_spec(
    raw_claim: Any,
    item_pid: str,
    item_land: str,
) -> Optional[Dict[str, Any]]:
    """Normalize an optional per-item `claim_land` spec for sequential auto-claim inside a batch."""
    if not isinstance(raw_claim, dict) or not raw_claim:
        return None
    spec: Dict[str, Any] = {}
    cpid = str(raw_claim.get("parcelId") or raw_claim.get("parcel_id") or item_pid or "").strip().upper()
    if _is_valid_parcel_id(cpid):
        spec["parcelId"] = cpid
    if raw_claim.get("lat") is not None:
        spec["lat"] = float(raw_claim["lat"])
    if raw_claim.get("lng") is not None:
        spec["lng"] = float(raw_claim["lng"])
    cname = str(raw_claim.get("customName") or raw_claim.get("custom_name") or item_land or "").strip()
    if cname and not _is_valid_parcel_id(cname):
        spec["customName"] = sanitize_title(cname, fallback="New Land")
    cdesc = str(raw_claim.get("description") or "").strip()
    if cdesc:
        spec["description"] = sanitize_description(cdesc, fallback="Custom AR showcase parcel.")
    if raw_claim.get("curationNote"):
        spec["curationNote"] = str(raw_claim["curationNote"]).strip()[:240]
    if isinstance(raw_claim.get("volume"), dict) and raw_claim["volume"]:
        spec["volume"] = dict(raw_claim["volume"])
    if raw_claim.get("mode") in ("agent", "owner", "hybrid"):
        spec["_claim_mode"] = str(raw_claim["mode"])
    # Must have at least a parcelId or lat+lng to be claimable
    if not spec.get("parcelId") and not ("lat" in spec and "lng" in spec):
        return None
    return spec


def _batch_land_summary(batch: Dict[str, Any]) -> Tuple[int, int, str]:
    """Return (unique_land_count, claim_count, friendly_label) for single- or multi-land batches."""
    items = batch.get("items") or []
    base_pid = str(batch.get("parcel_id") or "").strip().upper()
    pids = {str(it.get("parcel_id") or base_pid).strip().upper() for it in items if (it.get("parcel_id") or base_pid)}
    unique_lands = max(1, len(pids)) if items else 1
    claim_count = sum(1 for it in items if isinstance(it.get("claim"), dict) and it.get("claim"))
    if unique_lands > 1:
        if claim_count:
            return unique_lands, claim_count, f"{unique_lands} lands ({claim_count} auto-claimed sequentially)"
        return unique_lands, claim_count, f"{unique_lands} lands"
    land = str(batch.get("land_name") or "your land")
    if claim_count:
        return 1, claim_count, f"{land} (auto-claimed before placing)"
    return 1, 0, land


def _batches_dir(state_dir: Optional[Path] = None) -> Path:
    d = get_state_dir(state_dir) / "batches"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _batch_path(batch_id: str, state_dir: Optional[Path] = None) -> Path:
    safe = "".join(c for c in str(batch_id) if c.isalnum() or c in ("_", "-"))[:40]
    return _batches_dir(state_dir) / f"{safe}.json"


def save_batch(batch: Dict[str, Any], state_dir: Optional[Path] = None) -> Path:
    p = _batch_path(batch["batch_id"], state_dir)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(batch, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return p


def load_batch(batch_id: str, state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    p = _batch_path(batch_id, state_dir)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _load_label_font(size: int) -> Any:
    repo_root = Path(__file__).resolve().parent.parent
    cands = [
        repo_root / "assets" / "fonts" / "OpenSans-Bold.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path(r"C:\Windows\Fonts\segoeuib.ttf"),
    ]
    for cp in cands:
        if cp.exists():
            try:
                return ImageFont.truetype(str(cp), size)
            except Exception:
                continue
    return ImageFont.load_default()


def _extract_hero_crop(preview_png: Path) -> Image.Image:
    """
    Crop the large 3/4 front hero viewport from a 1200x760 Three.js PBR preview card
    (so contact sheet tiles show each 3D model big, close-up, and legible on mobile).
    """
    im = Image.open(preview_png).convert("RGB")
    w, h = im.size
    if w >= 1100 and h >= 700:
        # Three.js studio layout: crop cleanly below the top-left viewport label pill
        hero = im.crop((24, 118, 774, 700))
        return hero
    return im


def build_contact_sheets(
    items: List[Dict[str, Any]],
    *,
    batch_id: str,
    batch_title: str,
    land_name: str,
    out_dir: Path,
) -> List[str]:
    """Build crisp high-resolution zoomed 4x2 contact sheets (up to 8 models per photo)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    total = len(items)
    if total == 0:
        return []
    pages = int(math.ceil(total / float(SHEET_MAX_PER_PAGE)))
    sheet_paths: List[str] = []

    tile_w, tile_h = 370, 310
    lbl_h = 46
    pad = 16
    hdr_h = 62
    ftr_h = 40

    f_hdr = _load_label_font(22)
    f_sub = _load_label_font(14)
    f_ttl = _load_label_font(15)
    f_meta = _load_label_font(12)

    unique_pids = {str(it.get("parcel_id") or "").strip().upper() for it in items if it.get("parcel_id")}
    multi_land = len(unique_pids) > 1
    claim_n = sum(1 for it in items if isinstance(it.get("claim"), dict) and it.get("claim"))
    sheet_land_lbl = (
        f"{len(unique_pids)} lands ({claim_n} auto-claim)"
        if multi_land and claim_n
        else (f"{len(unique_pids)} lands" if multi_land else land_name)
    )

    for pi in range(pages):
        chunk = items[pi * SHEET_MAX_PER_PAGE : (pi + 1) * SHEET_MAX_PER_PAGE]
        rows = 1 if len(chunk) <= SHEET_COLS else SHEET_ROWS
        cols = min(SHEET_COLS, len(chunk)) if rows == 1 else SHEET_COLS
        cw = pad + cols * (tile_w + pad)
        ch = hdr_h + pad + rows * (tile_h + lbl_h + pad) + ftr_h

        canvas = Image.new("RGB", (cw, ch), (10, 15, 24))
        draw = ImageDraw.Draw(canvas)

        # Header bar
        draw.rectangle([0, 0, cw, hdr_h], fill=(15, 23, 38))
        draw.line([0, hdr_h, cw, hdr_h], fill=(38, 62, 92), width=2)
        start_n = pi * SHEET_MAX_PER_PAGE + 1
        end_n = start_n + len(chunk) - 1
        title_txt = f"{batch_title[:42]}  ·  Preview Sheet {pi + 1} of {pages} (#{start_n}–#{end_n})"
        draw.text((20, 11), title_txt, font=f_hdr, fill=(0, 245, 212))
        sub_txt = f"Land: {sheet_land_lbl}  ·  Awaiting Your Review (0 published yet)"
        draw.text((20, 39), sub_txt, font=f_sub, fill=(157, 182, 212))

        for ti, it in enumerate(chunk):
            r = ti // cols
            c = ti % cols
            x0 = pad + c * (tile_w + pad)
            y0 = hdr_h + pad + r * (tile_h + lbl_h + pad)
            draw.rounded_rectangle(
                [x0 - 2, y0 - 2, x0 + tile_w + 2, y0 + tile_h + lbl_h + 2],
                radius=10,
                fill=(18, 28, 44),
                outline=(45, 72, 104),
                width=2,
            )
            pp = Path(str(it.get("preview_path") or ""))
            if pp.exists():
                try:
                    hero = _extract_hero_crop(pp)
                    hero.thumbnail((tile_w, tile_h), Image.Resampling.LANCZOS)
                    ox = x0 + (tile_w - hero.width) // 2
                    oy = y0 + (tile_h - hero.height) // 2
                    canvas.paste(hero, (ox, oy))
                except Exception:
                    pass

            # Label bar under tile
            ly = y0 + tile_h
            draw.rectangle([x0, ly, x0 + tile_w, ly + lbl_h], fill=(14, 21, 34))
            idx_num = pi * SHEET_MAX_PER_PAGE + ti + 1
            nm = str(it.get("title") or f"Model {idx_num}")[:24]
            dims = it.get("dimensions_m") or [0, 0, 0]
            h_m = float(dims[1]) if len(dims) >= 2 else 0.0
            h_ft = h_m * 3.28084
            draw.text((x0 + 10, ly + 6), f"#{idx_num}  {nm}", font=f_ttl, fill=(235, 244, 255))
            if multi_land and it.get("land_name"):
                sub_tile = f"{str(it['land_name'])[:20]}  ·  {h_m:.2f}m ({h_ft:.1f} ft)"
            else:
                sub_tile = f"Height: {h_m:.2f}m ({h_ft:.1f} ft)  ·  3D Check OK"
            draw.text((x0 + 10, ly + 26), sub_tile, font=f_meta, fill=(116, 224, 198))

        # Footer
        fy = ch - ftr_h
        draw.rectangle([0, fy, cw, ch], fill=(15, 23, 38))
        draw.line([0, fy, cw, fy], fill=(38, 62, 92), width=2)
        draw.text(
            (20, fy + 12),
            "Tap Approve & Place All to auto-place the whole batch in 1 tap, or Review Each (1 by 1).",
            font=f_sub,
            fill=(255, 218, 122),
        )

        out_p = out_dir / f"{batch_id}_sheet{pi + 1}.png"
        canvas.save(out_p, format="PNG", optimize=True)
        sheet_paths.append(str(out_p))

    return sheet_paths


def create_review_batch(
    *,
    parcel_id: str,
    land_name: str,
    batch_title: str,
    items: List[Dict[str, Any]],
    summary_note: str = "",
    render_pbr: bool = True,
    send_tg: bool = True,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Audit and stage a multi-model build for mandatory human button review BEFORE publishing.

    Each entry in `items` must provide:
      - `glb_path`: path to exported binary .glb
      - `title`: model title (3..48 chars)
      - `description`: plain-English description (10..240 chars)
      - optional `preview_path`: existing real 3D preview PNG (otherwise rendered now!)
      - optional `preview_engine`: `"threejs_pbr_webgl"` or `"software_specular"`
      - optional `scale`: float (default 1.0)
      - optional `yaw_deg`: float degrees for `anchorOffset.yaw` (default 0.0)
      - optional `offset`: [x, y, z] meters (default [0.0, 0.0, 0.0] — grounded at y=0!)
      - optional `engine`: source label
    """
    if not items:
        return {"ok": False, "error": "No 3D models provided for review batch."}

    batch_id = f"bat_{secrets.token_hex(4)}"
    prev_dir = _previews_dir(state_dir)
    staged_items: List[Dict[str, Any]] = []
    rejected_invalid: List[Dict[str, Any]] = []

    for idx, raw in enumerate(items):
        src_glb = Path(str(raw.get("glb_path") or ""))
        if not src_glb.exists():
            rejected_invalid.append({"index": idx, "title": raw.get("title"), "error": "Missing 3D file"})
            continue
        glb_bytes = src_glb.read_bytes()
        if len(glb_bytes) < 20 or glb_bytes[:4] != b"glTF":
            rejected_invalid.append({"index": idx, "title": raw.get("title"), "error": "Invalid 3D file format"})
            continue
        if len(glb_bytes) > 4 * 1024 * 1024:
            rejected_invalid.append({"index": idx, "title": raw.get("title"), "error": "Exceeds 4 MB cap"})
            continue

        audit = inspect_glb_orientation(glb_bytes)
        if not audit.get("ok", True):
            rejected_invalid.append({
                "index": idx,
                "title": raw.get("title"),
                "error": "; ".join(audit.get("issues") or ["Failed 3D orientation/integrity check"]),
                "audit": audit,
            })
            continue

        raw_claim = raw.get("claim") or raw.get("claim_land")
        claim_pid = str((raw_claim or {}).get("parcelId") or (raw_claim or {}).get("parcel_id") or "").strip().upper() if isinstance(raw_claim, dict) else ""
        item_pid = str(raw.get("parcel_id") or raw.get("parcelId") or claim_pid or parcel_id or f"PENDING-{idx + 1}").strip().upper()
        claim_cname = str((raw_claim or {}).get("customName") or (raw_claim or {}).get("custom_name") or "").strip() if isinstance(raw_claim, dict) else ""
        item_land = str(
            raw.get("land_name")
            or raw.get("landName")
            or claim_cname
            or (land_name if item_pid == str(parcel_id or "").strip().upper() else item_pid)
        ).strip()
        claim_spec = _normalize_claim_spec(raw_claim, item_pid, item_land)
        title = sanitize_title(str(raw.get("title") or f"Model {idx + 1}"), fallback=f"Model {idx + 1}")
        desc = sanitize_description(
            str(raw.get("description") or f"Custom 3D model {title} crafted for {item_land or 'this land'}."),
            fallback="Custom 3D model crafted for AR display.",
        )
        scale = max(0.05, float(raw.get("scale", 1.0)))
        yaw_deg = float(raw.get("yaw_deg", 0.0))
        off = raw.get("offset") or [0.0, 0.0, 0.0]
        ox = round(float(off[0]), 3) if len(off) > 0 else 0.0
        oy = round(float(off[1]), 3) if len(off) > 1 else 0.0
        oz = round(float(off[2]), 3) if len(off) > 2 else 0.0
        engine_lbl = str(raw.get("engine") or "custom_3d_craft")

        draft_id = f"drf_{secrets.token_hex(5)}"
        dst_glb = prev_dir / f"{draft_id}.glb"
        dst_png = prev_dir / f"{draft_id}.png"
        dst_glb.write_bytes(glb_bytes)

        dims = list(audit.get("dimensions_m") or [1.0, 1.0, 1.0])
        tri_count = int(raw.get("triangle_count") or 0)
        preview_engine = ""

        existing_png = Path(str(raw.get("preview_path") or "")) if raw.get("preview_path") else None
        existing_pe = str(raw.get("preview_engine") or "").strip().lower()
        if existing_png and existing_png.exists() and existing_pe in ("threejs_pbr_webgl", "software_specular"):
            dst_png.write_bytes(existing_png.read_bytes())
            preview_engine = existing_pe
        else:
            if render_pbr:
                pbr = call_studio_render_preview(
                    glb_bytes,
                    title=title,
                    source=engine_lbl,
                    parcel_id=item_land or item_pid,
                    scale=1.0,
                )
                if pbr and pbr.get("ok") and pbr.get("preview_png_bytes"):
                    dst_png.write_bytes(pbr["preview_png_bytes"])
                    preview_engine = "threejs_pbr_webgl"
                    if isinstance(pbr.get("dimensions_m"), list) and len(pbr["dimensions_m"]) == 3:
                        dims = [float(v) for v in pbr["dimensions_m"]]
                    tri_count = int(pbr.get("triangle_count") or tri_count)

            if not preview_engine:
                mesh = parse_glb_triangles(glb_bytes, scale=1.0, rotation_y_deg=0.0)
                rinfo = render_preview_png(
                    mesh,
                    dst_png,
                    title=title,
                    source_badge=f"Custom 3D ({engine_lbl})",
                    parcel_id=item_land or item_pid,
                    scale=scale,
                )
                preview_engine = "software_specular"
                if isinstance(rinfo.get("dimensions_m"), list) and len(rinfo["dimensions_m"]) == 3:
                    dims = [float(v) for v in rinfo["dimensions_m"]]
                tris = mesh.get("triangles") if isinstance(mesh, dict) else None
                if tris is not None:
                    tri_count = int(len(tris))

        anchor_obj: Dict[str, Any] = {
            "dx": ox,
            "dy": oy,
            "dz": oz,
            "yaw": round(yaw_deg, 2),
            "pitch": 0.0,
            "roll": 0.0,
            "scale": scale,
        }
        place_params = {
            "parcelId": item_pid,
            "title": title,
            "description": desc,
            "modelFormat": "glb",
            "modelScale": scale,
            "modelRotationY": 0.0,  # Keep 0 rad; yaw sits in anchorOffset.yaw (degrees) for tight bounds!
            "anchorOffset": anchor_obj,
            "localGlbSha256": hashlib.sha256(glb_bytes).hexdigest(),
        }
        tok = mint_token(
            "place_3d_model",
            item_pid,
            place_params,
            ttl_s=max(PREVIEW_TOKEN_TTL_S, 6 * 3600),
            metadata={"draft_id": draft_id, "batch_id": batch_id},
            state_dir=state_dir,
        )
        draft = {
            "draft_id": draft_id,
            "batch_id": batch_id,
            "kind": "custom_glb",
            "status": "awaiting_approval",
            "created_at": int(time.time()),
            "parcel_id": item_pid,
            "land_name": item_land,
            "preview_delivered": False,
            "preview_tg_message_id": None,
            "preview_sent_at": None,
            "prompt": f"{batch_title}: {title}",
            "style_hint": engine_lbl,
            "engine": engine_lbl,
            "preview_engine": preview_engine,
            "orientation_audit": audit,
            "glb_path": str(dst_glb),
            "preview_path": str(dst_png),
            "dimensions_m": dims,
            "triangle_count": tri_count,
            "size_bytes": len(glb_bytes),
            "place_params": place_params,
            "confirm_token": tok["token"],
        }
        _save_draft(draft, state_dir)

        staged_items.append({
            "index": len(staged_items),
            "draft_id": draft_id,
            "parcel_id": item_pid,
            "land_name": item_land,
            "claim": claim_spec,
            "claimed_ok": False,
            "title": title,
            "description": desc,
            "glb_path": str(dst_glb),
            "preview_path": str(dst_png),
            "preview_engine": preview_engine,
            "dimensions_m": dims,
            "triangle_count": tri_count,
            "size_bytes": len(glb_bytes),
            "offset": [ox, oy, oz],
            "yaw_deg": round(yaw_deg, 2),
            "decision": "pending",  # pending | approved | rejected | skipped | submitted | placed | failed
            "error": "",
        })

    if rejected_invalid:
        return {
            "ok": False,
            "orientation_error": True,
            "error": (
                f"Blocked {len(rejected_invalid)} broken model(s) before review: "
                + "; ".join(f"{r.get('title')}: {r.get('error')}" for r in rejected_invalid[:3])
            ),
            "invalid_items": rejected_invalid,
        }

    base_pid = str(parcel_id or (staged_items[0].get("parcel_id") if staged_items else "")).strip().upper()
    nice_land = (land_name or (staged_items[0].get("land_name") if staged_items else "") or base_pid).strip()
    sheets = build_contact_sheets(
        staged_items,
        batch_id=batch_id,
        batch_title=batch_title,
        land_name=nice_land,
        out_dir=prev_dir,
    )

    batch: Dict[str, Any] = {
        "batch_id": batch_id,
        "title": batch_title.strip()[:80],
        "parcel_id": base_pid,
        "land_name": nice_land,
        "summary_note": summary_note.strip()[:400],
        "created_at": int(time.time()),
        "status": "awaiting_review",  # awaiting_review | publishing | paused | completed | cancelled
        "stop_requested": False,
        "publish_mode": "hybrid",
        "contact_sheets": sheets,
        "preview_delivered": False,
        "sheet_message_ids": [],
        "preview_sent_at": None,
        "preview_tg_error": None if send_tg else "suppressed (--no-tg)",
        "items": staged_items,
    }
    save_batch(batch, state_dir)

    tg_sent = False
    sheet_mids: List[Optional[int]] = []
    if send_tg:
        for si, sp in enumerate(sheets):
            cap = f"🖼️ {batch['title']} — Preview Sheet {si + 1} of {len(sheets)} ({nice_land})"
            pr = send_photo(sp, caption=cap)
            delivered, mid = _tg_photo_delivered(pr)
            if not delivered:
                err = str((pr.get("error") if isinstance(pr, dict) else None) or "Telegram sendPhoto failed")
                batch["preview_delivered"] = False
                batch["sheet_message_ids"] = sheet_mids
                batch["preview_tg_error"] = err
                save_batch(batch, state_dir)
                # NEVER post approval buttons referencing preview sheets that failed to arrive!
                return {
                    "ok": False,
                    "batch_id": batch_id,
                    "count": len(staged_items),
                    "contact_sheets": sheets,
                    "sheets_sent": len(sheet_mids),
                    "sheets_total": len(sheets),
                    "preview_delivered": False,
                    "telegram_sent": False,
                    "error": (
                        f"Preview sheet {si + 1} of {len(sheets)} failed to upload to Telegram ({err}). "
                        "Approval buttons were NOT sent — retry before asking the user to approve."
                    ),
                    "batch": batch,
                }
            sheet_mids.append(mid)

        sent_ts = int(time.time())
        batch["preview_delivered"] = True
        batch["sheet_message_ids"] = sheet_mids
        batch["preview_sent_at"] = sent_ts
        batch["preview_tg_error"] = None
        save_batch(batch, state_dir)
        # Stamp verified delivery receipt on every staged child draft before posting buttons.
        for it in staged_items:
            d_obj = load_draft(it["draft_id"], state_dir)
            if d_obj:
                d_obj["preview_delivered"] = True
                d_obj["preview_tg_message_id"] = sheet_mids[0] if sheet_mids else None
                d_obj["preview_sent_at"] = sent_ts
                d_obj["preview_tg_error"] = None
                _save_draft(d_obj, state_dir)

        hub_txt, hub_rows = format_batch_hub_card(batch)
        res_tg = send_telegram(hub_txt, inline_rows=hub_rows, disable_preview=True)
        tg_sent = bool(res_tg and res_tg.get("ok"))

    return {
        "ok": True if (not send_tg or tg_sent) else False,
        "batch_id": batch_id,
        "count": len(staged_items),
        "contact_sheets": sheets,
        "sheets_sent": len(sheet_mids),
        "sheets_total": len(sheets),
        "preview_delivered": bool(batch.get("preview_delivered")),
        "sheet_message_ids": sheet_mids,
        "telegram_sent": tg_sent,
        "next_step": (
            "Preview sheet photo(s) delivered to Telegram FIRST, followed by Review Each / Approve All buttons. "
            "STOP here — wait for the user to inspect the image(s) and tap a button."
            if tg_sent
            else "Preview sheets were NOT sent to Telegram. Do NOT ask the user to approve or claim previews are above."
        ),
        "batch": batch,
    }


def batch_counts(batch: Dict[str, Any]) -> Dict[str, int]:
    counts = {
        "total": 0,
        "pending": 0,
        "approved": 0,
        "rejected": 0,
        "skipped": 0,
        "submitted": 0,
        "placed": 0,
        "failed": 0,
    }
    for it in batch.get("items") or []:
        counts["total"] += 1
        st = str(it.get("decision") or "pending")
        counts[st] = counts.get(st, 0) + 1
    return counts


def format_batch_hub_card(batch: Dict[str, Any]) -> Tuple[str, List[List[Dict[str, str]]]]:
    bid = batch["batch_id"]
    pid = str(batch.get("parcel_id") or "").strip().upper()
    items = batch.get("items") or []
    c = batch_counts(batch)
    unique_lands, claim_count, land_summary = _batch_land_summary(batch)

    heights = [float((it.get("dimensions_m") or [0, 0, 0])[1]) for it in items if len(it.get("dimensions_m") or []) >= 2]
    h_txt = ""
    if heights:
        lo_m, hi_m = min(heights), max(heights)
        h_txt = f"• Heights: {lo_m:.2f}m – {hi_m:.2f}m ({lo_m * 3.28084:.1f} – {hi_m * 3.28084:.1f} ft)\n"

    note_txt = f"• {batch['summary_note']}\n" if batch.get("summary_note") else ""
    done_n = c["submitted"] + c["placed"]
    unreviewed = c["pending"] + c["skipped"]
    ready_to_send = c["approved"]

    status_parts = []
    if c["pending"]:
        status_parts.append(f"{c['pending']} waiting")
    if c["approved"]:
        status_parts.append(f"{c['approved']} approved")
    if c["rejected"]:
        status_parts.append(f"{c['rejected']} rejected")
    if c["skipped"]:
        status_parts.append(f"{c['skipped']} skipped")
    if done_n:
        status_parts.append(f"{done_n} sent")
    if c["failed"]:
        status_parts.append(f"{c['failed']} failed")
    status_line = " · ".join(status_parts) or "0 items"

    land_key = "Lands" if unique_lands > 1 else "Land"
    self_sign_note = (
        f"• One-tap self-sign: Tap ⚡ Approve & Place All once to "
        + ("claim each land & " if claim_count else "")
        + f"place all {c['total']} models automatically — no per-model approval prompts.\n"
    )

    text = (
        f"🚀 Batch Ready for Your Review — {batch['title']} ({c['total']} Models)\n"
        f"• {land_key}: {land_summary}\n"
        + h_txt
        + note_txt
        + f"• Quality check: All {c['total']} solid, grounded, and upright\n"
        + self_sign_note
        + f"• Status: {status_line}\n\n"
    )

    rows: List[List[Dict[str, str]]] = []
    has_valid_url = _is_valid_parcel_id(pid)
    if batch.get("status") == "cancelled":
        text += "🗑️ This review batch was discarded — nothing was published."
        if has_valid_url:
            rows.append([{"text": "🔗 View Land on SPRAY.LAND", "url": parcel_web_url(pid)}])
        return text, rows

    if done_n == c["total"] and c["total"] > 0:
        text += "✅ All models in this batch have been published!"
        if has_valid_url:
            rows.append([{"text": "✍️ Confirm on SPRAY.LAND" if c["submitted"] else "🔗 View Live on SPRAY.LAND", "url": parcel_web_url(pid)}])
        return text, rows

    if ready_to_send > 0:
        text += f"Tap below to publish your {ready_to_send} approved model(s), or continue reviewing:"
        rows.append([
            {"text": f"⚡ Place {ready_to_send} All Now", "callback_data": f"spl:btgo:{bid}:a"},
            {"text": f"🚀 Publish {ready_to_send} (Sign)", "callback_data": f"spl:btgo:{bid}:h"},
        ])
    else:
        text += "Nothing has been placed yet. Approve the whole batch in 1 tap or inspect individually:"

    if unreviewed > 0:
        rows.append([
            {"text": f"⚡ Approve & Place All ({unreviewed})", "callback_data": f"spl:btgo:{bid}:a:all"},
        ])
        first_idx = next_unreviewed_index(batch, 0)
        lbl = f"🔍 Review Each ({unreviewed} left)" if done_n or ready_to_send or c["rejected"] else "🔍 Review Each (1 by 1)"
        rows.append([
            {"text": lbl, "callback_data": f"spl:btrv:{bid}:{first_idx}"},
            {"text": "✅ Approve All (Sign)", "callback_data": f"spl:btaa:{bid}:h"},
        ])

    bottom: List[Dict[str, str]] = []
    if unreviewed > 0 or ready_to_send > 0:
        bottom.append({"text": "❌ Reject All", "callback_data": f"spl:btrj:{bid}"})
    if has_valid_url:
        bottom.append({"text": "🔗 View Land", "url": parcel_web_url(pid)})
    if bottom:
        rows.append(bottom)
    return text, rows


def next_unreviewed_index(batch: Dict[str, Any], start: int = 0) -> int:
    items = batch.get("items") or []
    n = len(items)
    if n == 0:
        return 0
    for off in range(n):
        i = (start + off) % n
        if items[i].get("decision") == "pending":
            return i
    for off in range(n):
        i = (start + off) % n
        if items[i].get("decision") == "skipped":
            return i
    return max(0, min(n - 1, start))


def format_item_review_card(batch: Dict[str, Any], idx: int) -> Tuple[Optional[str], str, List[List[Dict[str, str]]]]:
    bid = batch["batch_id"]
    items = batch.get("items") or []
    n = len(items)
    if n == 0:
        return None, "This review batch is empty.", []
    idx = max(0, min(n - 1, int(idx)))
    it = items[idx]
    dims = it.get("dimensions_m") or [0, 0, 0]
    w_m = float(dims[0]) if len(dims) > 0 else 0.0
    h_m = float(dims[1]) if len(dims) > 1 else 0.0
    d_m = float(dims[2]) if len(dims) > 2 else 0.0
    h_ft = h_m * 3.28084

    dec_map = {
        "pending": "⏳ Waiting for review",
        "approved": "✅ Approved (ready to publish)",
        "rejected": "❌ Rejected",
        "skipped": "⏭️ Skipped for now",
        "submitted": "📲 Sent (confirm on other device)",
        "placed": "✅ Live on land",
        "failed": "⚠️ Failed — retry available",
    }
    dec_lbl = dec_map.get(str(it.get("decision") or "pending"), "⏳ Waiting")
    rem_left = sum(1 for x in items[idx:] if x.get("decision") in ("pending", "skipped"))
    c = batch_counts(batch)

    item_land_lbl = str(it.get("land_name") or batch.get("land_name") or "your land")
    claim_tag = " (will auto-claim)" if isinstance(it.get("claim"), dict) and it.get("claim") and not it.get("claimed_ok") else ""
    err_line = f"• Issue: {it['error']}\n" if it.get("decision") == "failed" and it.get("error") else ""
    caption = (
        f"🔍 Model {idx + 1} of {n} — {it['title']}\n"
        f"• Land: {item_land_lbl}{claim_tag}\n"
        f"• Size: {w_m:.2f} × {h_m:.2f} × {d_m:.2f}m ({h_ft:.1f} ft tall)\n"
        f"• {it.get('description') or ''}\n"
        + err_line
        + f"• Status: {dec_lbl}  ({c['approved']} approved · {c['rejected']} rejected)"
    )

    prev_idx = (idx - 1) % n
    rows: List[List[Dict[str, str]]] = [
        [
            {"text": "✅ Approve & Next", "callback_data": f"spl:btok:{bid}:{idx}"},
            {"text": "❌ Reject & Next", "callback_data": f"spl:btno:{bid}:{idx}"},
        ],
        [
            {"text": "⬅️ Previous", "callback_data": f"spl:btrv:{bid}:{prev_idx}"},
            {"text": "⏭️ Skip", "callback_data": f"spl:btsk:{bid}:{idx}"},
        ],
    ]
    row3: List[Dict[str, str]] = []
    if rem_left > 1:
        row3.append({"text": f"✅ Approve Rest ({rem_left})", "callback_data": f"spl:btal:{bid}:{idx}"})
    row3.append({"text": "📋 Summary / Publish", "callback_data": f"spl:btsm:{bid}"})
    rows.append(row3)
    return str(it.get("preview_path") or ""), caption, rows


def record_item_decision(
    batch_id: str,
    idx: int,
    decision: str,
    *,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    batch = load_batch(batch_id, state_dir)
    if not batch:
        return {"ok": False, "error": "That review batch expired."}
    items = batch.get("items") or []
    if idx < 0 or idx >= len(items):
        return {"ok": False, "error": "Invalid model index."}
    if items[idx].get("decision") not in ("submitted", "placed"):
        items[idx]["decision"] = decision
    save_batch(batch, state_dir)

    has_more = any(it.get("decision") == "pending" for it in items)
    nxt = None
    if has_more:
        for off in range(1, len(items) + 1):
            cand = (idx + off) % len(items)
            if items[cand].get("decision") == "pending":
                nxt = cand
                break
    return {"ok": True, "batch": batch, "next_index": nxt, "all_reviewed": nxt is None}


def approve_remaining_items(
    batch_id: str,
    from_idx: int = 0,
    *,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    batch = load_batch(batch_id, state_dir)
    if not batch:
        return {"ok": False, "error": "That review batch expired."}
    marked = 0
    for i, it in enumerate(batch.get("items") or []):
        if i >= from_idx and it.get("decision") in ("pending", "skipped"):
            it["decision"] = "approved"
            marked += 1
    save_batch(batch, state_dir)
    return {"ok": True, "marked": marked, "batch": batch}


def reject_all_batch(batch_id: str, *, state_dir: Optional[Path] = None) -> Dict[str, Any]:
    batch = load_batch(batch_id, state_dir)
    if not batch:
        return {"ok": False, "error": "That review batch expired."}
    batch["status"] = "cancelled"
    batch["stop_requested"] = True
    for it in batch.get("items") or []:
        if it.get("decision") in ("pending", "skipped", "approved"):
            it["decision"] = "rejected"
    save_batch(batch, state_dir)
    return {"ok": True, "batch": batch}


def request_stop_batch(batch_id: str, *, state_dir: Optional[Path] = None) -> Dict[str, Any]:
    batch = load_batch(batch_id, state_dir)
    if not batch:
        return {"ok": False, "error": "That review batch expired."}
    batch["stop_requested"] = True
    save_batch(batch, state_dir)
    return {"ok": True, "batch": batch}


def skip_failed_items(batch_id: str, *, state_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Mark failed items as skipped so the remaining approved items in the batch can publish immediately."""
    batch = load_batch(batch_id, state_dir)
    if not batch:
        return {"ok": False, "error": "That review batch expired."}
    skipped = 0
    for it in batch.get("items") or []:
        if it.get("decision") == "failed":
            it["decision"] = "skipped"
            skipped += 1
    if batch.get("status") == "publishing":
        batch["status"] = "paused"
    save_batch(batch, state_dir)
    remaining = sum(1 for it in (batch.get("items") or []) if it.get("decision") == "approved")
    return {"ok": True, "skipped": skipped, "remaining": remaining, "batch": batch}


def first_failed_index(batch: Dict[str, Any]) -> Optional[int]:
    for i, it in enumerate(batch.get("items") or []):
        if it.get("decision") == "failed":
            return i
    return None


def format_progress_bar(done: int, total: int, width: int = 10) -> str:
    tot = max(1, int(total))
    dn = max(0, min(tot, int(done)))
    filled = int(round((dn / float(tot)) * width))
    pct = int(round((dn / float(tot)) * 100.0))
    return f"{'█' * filled}{'░' * (width - filled)} {dn}/{tot} ({pct}%)"


def format_live_pill_text(
    batch: Dict[str, Any],
    *,
    phase: str = "placing",
    item_title: str = "",
    item_num: int = 1,
    next_in_s: int = 0,
    eta_min: int = 0,
    done_total: Optional[int] = None,
    remaining: Optional[int] = None,
    failed: Optional[int] = None,
    resumed_from: int = 0,
) -> str:
    """Compact live status string for Telegram's floating sendMessageDraft pop-up pill."""
    title = str(batch.get("title") or "Batch")[:36]
    c = batch_counts(batch)
    total = max(1, c["total"])
    done_n = c["placed"] + c["submitted"] if done_total is None else int(done_total)
    rem_n = (c["approved"] + c["failed"]) if remaining is None else int(remaining)
    fail_n = c["failed"] if failed is None else int(failed)
    bar = format_progress_bar(done_n, total, width=10)

    if phase == "starting":
        if resumed_from > 0:
            line2 = f"🔄 Resuming from #{item_num} of {total}: {item_title or 'next model'}"
        else:
            line2 = f"▶ Starting #{item_num} of {total}: {item_title or 'first model'}"
    elif phase == "claiming":
        line2 = f"🗺️ Claiming land for #{item_num} of {total}: {item_title}"
    elif phase == "waiting":
        wait_s = max(1, int(next_in_s))
        line2 = f"⏳ Next up #{item_num} of {total}: {item_title} (in {wait_s}s)"
    elif phase == "retrying":
        wait_s = max(1, int(next_in_s))
        line2 = f"🔁 Rate-limit pause · retrying #{item_num} ({item_title}) in {wait_s}s"
    elif phase == "done_item":
        line2 = f"✅ Placed #{item_num}: {item_title}"
    elif phase == "failed_item":
        line2 = f"⚠️ Issue on #{item_num} ({item_title}) — moving on"
    else:
        line2 = f"▶ Placing #{item_num} of {total}: {item_title}"

    eta_part = f" · ~{eta_min}m left" if eta_min > 0 and rem_n > 0 else ""
    fail_part = f" · ⚠️ {fail_n}" if fail_n > 0 else ""
    icon = "⏳" if phase in ("waiting", "retrying") else ("🔄" if phase == "starting" and resumed_from > 0 else "🚀")
    return (
        f"{icon} {title} · {bar}\n"
        f"{line2}\n"
        f"✅ {done_n} placed · ⏳ {rem_n} left{fail_part}{eta_part}"
    )


def format_live_toast_text(batch: Dict[str, Any]) -> str:
    """Short <=185-char status line for Telegram's native callback toast pop-up pill."""
    c = batch_counts(batch)
    total = max(1, c["total"])
    done_n = c["placed"] + c["submitted"]
    rem_n = c["approved"] + c["failed"]
    ls = batch.get("live_state") if isinstance(batch.get("live_state"), dict) else {}
    cur_t = str(ls.get("current_title") or "")[:28]
    phase = str(ls.get("phase") or batch.get("status") or "")
    eta_m = int(ls.get("eta_min") or 0)
    next_s = int(ls.get("next_in_s") or 0)
    eta_txt = f", ~{eta_m}m" if eta_m > 0 else ""
    if phase == "waiting" and cur_t and next_s > 0:
        msg = f"⏳ {done_n}/{total} placed · Next: {cur_t} in {next_s}s ({rem_n} left{eta_txt})"
    elif cur_t and batch.get("status") == "publishing":
        msg = f"🚀 {done_n}/{total} placed · Now: {cur_t} ({rem_n} left{eta_txt})"
    elif batch.get("status") == "completed":
        msg = f"✅ Done! {done_n}/{total} models placed."
    elif batch.get("status") == "paused":
        msg = f"⏸️ Paused at {done_n}/{total} placed · {rem_n} ready to resume."
    else:
        msg = f"📋 {done_n}/{total} placed · {rem_n} left."
    return msg[:185]


def list_resumable_batches(
    state_dir: Optional[Path] = None,
    *,
    max_age_s: int = 48 * 3600,
) -> List[Dict[str, Any]]:
    """Return active/interrupted/paused batches that still have approved or failed items waiting to place."""
    now = time.time()
    out: List[Dict[str, Any]] = []
    bdir = _batches_dir(state_dir)
    for p in sorted(bdir.glob("bat_*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            b = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        st = str(b.get("status") or "")
        if st in ("completed", "cancelled"):
            continue
        created = float(b.get("created_at") or 0)
        if created and (now - created) > max_age_s:
            continue
        c = batch_counts(b)
        rem = c["approved"] + c["failed"]
        if rem <= 0:
            continue
        items = b.get("items") or []
        next_idx = 0
        next_title = ""
        for idx, it in enumerate(items):
            if it.get("decision") in ("approved", "failed"):
                next_idx = idx
                next_title = str(it.get("title") or f"Model {idx + 1}")
                break
        out.append({
            "batch_id": b["batch_id"],
            "title": b.get("title") or "Batch",
            "status": st,
            "was_interrupted": (st == "publishing") or bool(b.get("auto_resume")),
            "publish_mode": str(b.get("publish_mode") or "agent"),
            "chat_id": str(b.get("chat_id") or ""),
            "total": c["total"],
            "done": c["placed"] + c["submitted"],
            "approved": c["approved"],
            "failed": c["failed"],
            "remaining": rem,
            "next_index": next_idx,
            "next_num": next_idx + 1,
            "next_title": next_title,
            "resume_notified_at": b.get("resume_notified_at"),
            "batch": b,
        })
    return out


def format_batch_resume_card(batch: Dict[str, Any]) -> Tuple[str, List[List[Dict[str, str]]]]:
    """Plain-English resume card showing exact finished count, next item, and 1-tap Resume buttons."""
    bid = batch["batch_id"]
    c = batch_counts(batch)
    done_n = c["placed"] + c["submitted"]
    rem_n = c["approved"] + c["failed"]
    unique_lands, _cn, land_summary = _batch_land_summary(batch)
    items = batch.get("items") or []
    next_idx = 0
    next_title = "next model"
    for i, it in enumerate(items):
        if it.get("decision") in ("approved", "failed"):
            next_idx = i
            next_title = str(it.get("title") or f"Model {i + 1}")
            break

    bar = format_progress_bar(done_n, max(1, c["total"]))
    text = (
        f"🔄 Ready to Resume — {batch['title']}\n"
        f"• {'Lands' if unique_lands > 1 else 'Land'}: {land_summary}\n"
        f"• Progress: {bar}\n"
        f"• Already finished: {done_n} (skipped automatically)\n"
        f"• Next up: #{next_idx + 1} of {c['total']} ({next_title}) · {rem_n} left\n\n"
        "Tap below to pick up right where it left off:"
    )
    rows: List[List[Dict[str, str]]] = [
        [{"text": f"⚡ Resume Instantly ({rem_n} left)", "callback_data": f"spl:btgo:{bid}:a"}],
        [
            {"text": f"▶️ Resume as Me ({rem_n})", "callback_data": f"spl:btgo:{bid}:h"},
            {"text": "🔍 Review Remaining", "callback_data": f"spl:btrv:{bid}:{next_idx}"},
        ],
        [
            {"text": "📋 Summary", "callback_data": f"spl:btsm:{bid}"},
            {"text": "❌ Cancel Remaining", "callback_data": f"spl:btrj:{bid}"},
        ],
    ]
    pid = str(batch.get("parcel_id") or "").strip().upper()
    if _is_valid_parcel_id(pid):
        rows.append([{"text": "🔗 Open Land on SPRAY.LAND", "url": parcel_web_url(pid)}])
    return text, rows


def build_batch_error_recovery_card(
    batch: Optional[Dict[str, Any]],
    err_or_exc: Any,
    *,
    batch_id: str = "",
    mode: str = "agent",
    item_name: str = "",
) -> Tuple[str, List[List[Dict[str, str]]]]:
    """Build a clear plain-English error report with actionable recovery buttons (never a dead end)."""
    bid = (batch or {}).get("batch_id") or batch_id
    title = (batch or {}).get("title") or "Your Batch"
    info = format_user_error(err_or_exc, item_name=item_name, context=title)
    mode_code = "a" if mode == "agent" else "h"
    alt_code = "h" if mode_code == "a" else "a"
    alt_lbl = "✅ Try Sign as Me" if alt_code == "h" else "⚡ Try Instant (Agent)"

    lines = [f"⚠️ Publishing Paused — {title}"]
    rows: List[List[Dict[str, str]]] = []
    if batch:
        c = batch_counts(batch)
        unique_lands, _cn, land_summary = _batch_land_summary(batch)
        done_n = c["placed"] + c["submitted"]
        approved_left = c["approved"]
        failed_n = c["failed"]
        rem = approved_left + failed_n
        lines.append(f"• {'Lands' if unique_lands > 1 else 'Land'}: {land_summary}")
        lines.append(f"• Progress saved: {done_n} placed · {rem} remaining" + (f" ({failed_n} had an issue)" if failed_n else ""))
        lines.append(f"• What happened: {info['summary']}")
        lines.append(f"\n💡 Options: {info['hint']}")

        if rem > 0 and bid:
            row1: List[Dict[str, str]] = [
                {"text": f"▶️ Retry & Continue ({rem})", "callback_data": f"spl:btgo:{bid}:{mode_code}"},
            ]
            if failed_n > 0 and approved_left > 0:
                row1.append({"text": f"⏭️ Skip Failed ({approved_left})", "callback_data": f"spl:btsf:{bid}:{mode_code}"})
            else:
                row1.append({"text": alt_lbl, "callback_data": f"spl:btgo:{bid}:{alt_code}"})
            rows.append(row1)
            row2: List[Dict[str, str]] = []
            if failed_n > 0 and approved_left > 0:
                row2.append({"text": alt_lbl, "callback_data": f"spl:btgo:{bid}:{alt_code}"})
            if failed_n > 0:
                row2.append({"text": "🔍 Inspect Failed", "callback_data": f"spl:btfl:{bid}"})
            row2.append({"text": "📋 Batch Summary", "callback_data": f"spl:btsm:{bid}"})
            rows.append(row2[:3])
        elif bid:
            rows.append([{"text": "📋 Batch Summary", "callback_data": f"spl:btsm:{bid}"}])

        pid = str(batch.get("parcel_id") or "").strip().upper()
        if _is_valid_parcel_id(pid):
            rows.append([{"text": "🔗 Open Land on SPRAY.LAND", "url": parcel_web_url(pid)}])
    else:
        lines.append(f"• What happened: {info['summary']}")
        lines.append(f"\n💡 Options: {info['hint']}")
        if bid:
            rows.append([
                {"text": "▶️ Retry Publishing", "callback_data": f"spl:btgo:{bid}:{mode_code}"},
                {"text": "📋 Batch Summary", "callback_data": f"spl:btsm:{bid}"},
            ])
        rows.append([{"text": "🔗 Open SPRAY.LAND", "url": "https://spray.land"}])

    return "\n".join(lines), rows


def format_approve_all_confirm_card(
    batch: Dict[str, Any],
    mode_code: str,
    *,
    live_pending_count: Optional[int] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    bid = batch["batch_id"]
    c = batch_counts(batch)
    to_send = c["pending"] + c["skipped"] + c["approved"]
    is_instant = mode_code == "a"
    unique_lands, claim_count, land_summary = _batch_land_summary(batch)
    land_key = "Lands" if unique_lands > 1 else "Land"
    mode_lbl = (
        "Agent Self-Sign (claims & places all automatically — zero per-model prompts)"
        if is_instant
        else "Place as Me (confirm queued requests on your other device)"
    )
    eff_pace = MULTI_LAND_AGENT_PACE_S if (is_instant and unique_lands > 1) else BATCH_PUBLISH_PACE_S
    est_min = max(1, int(round((to_send * eff_pace) / 60.0)))

    cap_note = ""
    if not is_instant and isinstance(live_pending_count, int) and live_pending_count > 0:
        room = max(0, PENDING_QUEUE_SOFT_CAP - live_pending_count)
        if to_send > room:
            if room == 0:
                cap_note = (
                    f"\n⚠️ You already have {live_pending_count} pending approvals on SPRAY.LAND. "
                    "Please approve or cancel older ones first so nothing gets hidden past the 25-item limit.\n"
                )
            else:
                cap_note = (
                    f"\nℹ️ You currently have {live_pending_count} pending approval(s) on SPRAY.LAND. "
                    f"I'll queue the first {room} now so none get hidden past the 25-item limit, then pause with a 1-tap Continue button.\n"
                )

    text = (
        f"✅ Confirm Approve All — {batch['title']}\n"
        f"• {land_key}: {land_summary}\n"
        f"• Models to publish: {to_send} (paced safely ~{est_min} min)\n"
        f"• Mode: {mode_lbl}\n"
        + cap_note
        + "\nTap Confirm & Publish to begin, or Review Each to inspect individually first."
    )
    rows = [
        [{"text": f"🚀 Confirm & Publish ({to_send})", "callback_data": f"spl:btgo:{bid}:{mode_code}:all"}],
        [
            {"text": "🔍 Review Each Instead", "callback_data": f"spl:btrv:{bid}:0"},
            {"text": "↩️ Back", "callback_data": f"spl:btsm:{bid}"},
        ],
    ]
    return text, rows


def count_live_pending_signatures(state_dir: Optional[Path] = None) -> int:
    try:
        res = call_mcp_tool("list_pending_signatures", {}, mode="owner", state_dir=state_dir, timeout=10.0)
        if res.get("ok") and isinstance(res.get("data"), dict):
            reqs = res["data"].get("requests") or res["data"].get("pending") or []
            return sum(1 for r in reqs if isinstance(r, dict) and str(r.get("status") or "pending").lower() == "pending")
    except Exception:
        pass
    return 0


def _sleep_respecting_stop(
    batch_id: str,
    seconds: float,
    state_dir: Optional[Path],
    tick_cb: Optional[Callable[[int], None]] = None,
) -> bool:
    """Sleep up to `seconds` in 1s slices, optionally emitting countdown ticks and returning True if stop_requested fired."""
    if seconds <= 0:
        return False
    slept = 0.0
    last_tick = -1
    while slept < seconds:
        rem_s = max(1, int(math.ceil(seconds - slept)))
        if tick_cb and (last_tick < 0 or (last_tick - rem_s) >= 3):
            last_tick = rem_s
            try:
                tick_cb(rem_s)
            except Exception:
                pass
        step = min(1.0, seconds - slept)
        time.sleep(step)
        slept += step
        fresh = load_batch(batch_id, state_dir)
        if fresh and fresh.get("stop_requested"):
            return True
    return False


def _claim_item_land_if_needed(
    batch_id: str,
    it: Dict[str, Any],
    *,
    mode: str,
    pace_s: float,
    state_dir: Optional[Path],
) -> Tuple[bool, str, bool]:
    """
    Claim the item's target land immediately before placing its approved model (supporting sequential
    starter-slot unlocks across a multi-land batch without asking the user on every land).
    Returns (ok, error_or_note, token_needs_refresh).
    """
    claim_spec = it.get("claim")
    if not isinstance(claim_spec, dict) or not claim_spec or it.get("claimed_ok"):
        return True, "", False

    claim_args = {k: v for k, v in claim_spec.items() if not str(k).startswith("_")}
    if _is_valid_parcel_id(str(it.get("parcel_id") or "")) and not claim_args.get("parcelId"):
        claim_args["parcelId"] = str(it["parcel_id"]).strip().upper()
    claim_mode = str(claim_spec.get("_claim_mode") or "hybrid")

    last_err = "Land claim failed"
    res: Dict[str, Any] = {}
    for attempt in range(3):
        res = call_mcp_tool("claim_land", claim_args, mode=claim_mode, state_dir=state_dir, timeout=45.0)
        if res.get("ok"):
            break
        err_l = str(res.get("error") or "").lower()
        code = int(res.get("http_status") or 0)
        if code == 409 or "already claimed" in err_l or "already exists" in err_l or "already owned" in err_l:
            it["claimed_ok"] = True
            return True, "already_claimed", False
        if code in (401, 403) and claim_mode != "agent" and mode == "agent":
            claim_mode = "agent"
            continue
        if code == 429 and attempt < 2:
            # Starter slot unlock from previous sculpture or brief rate limit -> wait briefly and retry
            wait_s = (5.0 if attempt == 0 else 10.0) if pace_s > 0 else 0.0
            if _sleep_respecting_stop(batch_id, wait_s, state_dir):
                return False, "Stopped by user while waiting for slot unlock", False
            continue
        last_err = str(res.get("error") or f"claim_land HTTP {code or 'error'}")[:180]
        return False, last_err, False

    if not res.get("ok"):
        return False, last_err, False

    it["claimed_ok"] = True
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    new_pid = str(
        data.get("parcelId")
        or (data.get("parcel") or {}).get("parcelId")
        or (data.get("land") or {}).get("parcelId")
        or claim_args.get("parcelId")
        or it.get("parcel_id")
        or ""
    ).strip().upper()
    token_needs_refresh = False
    if _is_valid_parcel_id(new_pid) and new_pid != str(it.get("parcel_id") or "").strip().upper():
        it["parcel_id"] = new_pid
        d_obj = load_draft(it["draft_id"], state_dir)
        if d_obj:
            d_obj["parcel_id"] = new_pid
            pp = dict(d_obj.get("place_params") or {})
            pp["parcelId"] = new_pid
            d_obj["place_params"] = pp
            _save_draft(d_obj, state_dir)
            token_needs_refresh = True
    return True, "", token_needs_refresh


def publish_approved_batch(
    batch_id: str,
    *,
    mode: str = "hybrid",
    approve_all_first: bool = False,
    pace_s: float = BATCH_PUBLISH_PACE_S,
    progress_cb: Optional[Callable[[str, List[List[Dict[str, str]]]], None]] = None,
    pill_cb: Optional[Callable[[str], None]] = None,
    chat_id: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Publish user-approved models in a batch one by one with safe pacing, optional sequential
    per-item `claim_land`, live pop-up pill status updates, and pending-queue cap protection.
    Automatically skips already placed/submitted items so interrupted or paused batches
    always resume cleanly right where they finished!
    STRICTLY requires live human Telegram inline button authorization — once the user taps
    Approve All / Publish Approved once, all items run to completion with zero per-item prompts!
    """
    if not is_human_inline_authorized():
        return {
            "ok": False,
            "error": (
                "Blocked: batch publishing requires a human tap on an inline Telegram button "
                "(Approve All or Publish Approved). Never auto-publish from scripts."
            ),
        }

    batch = load_batch(batch_id, state_dir)
    if not batch:
        return {"ok": False, "error": "That review batch expired."}

    if is_telegram_preview_gated(state_dir) and batch.get("preview_delivered") is False:
        return {
            "ok": False,
            "error": (
                "Blocked: preview contact sheet photo(s) were not delivered to Telegram for this batch. "
                "Re-stage and send previews without --no-tg so the user can review images before publishing."
            ),
        }

    if approve_all_first:
        for it in batch.get("items") or []:
            if it.get("decision") in ("pending", "skipped"):
                it["decision"] = "approved"

    batch["status"] = "publishing"
    batch["stop_requested"] = False
    batch["publish_mode"] = mode
    batch["auto_resume"] = False
    if chat_id:
        batch["chat_id"] = str(chat_id)
    save_batch(batch, state_dir)

    pid = str(batch.get("parcel_id") or "").strip().upper()
    unique_lands, _claim_n, land_summary = _batch_land_summary(batch)
    link = parcel_web_url(pid) if _is_valid_parcel_id(pid) else "https://spray.land"
    live_rows = [[
        {"text": "📊 Live Status", "callback_data": f"spl:btinfo:{batch_id}"},
        {"text": "🛑 Stop Publishing", "callback_data": f"spl:btst:{batch_id}"},
    ]]

    all_items = batch.get("items") or []
    total_items = max(1, len(all_items))
    already_done_before = sum(1 for x in all_items if x.get("decision") in ("placed", "submitted"))
    to_run = [it for it in all_items if it.get("decision") in ("approved", "failed")]
    if not to_run:
        batch["status"] = "completed" if already_done_before > 0 else "awaiting_review"
        save_batch(batch, state_dir)
        return {
            "ok": True,
            "sent": 0,
            "live": 0,
            "already_done": already_done_before,
            "remaining": 0,
            "card": (
                f"✅ All {already_done_before} model(s) in {batch['title']} are already placed!"
                if already_done_before > 0
                else "ℹ️ No approved models left to publish in this batch."
            ),
            "inline_rows": [[{"text": "🔗 View Land", "url": link}]],
        }

    live_pending = count_live_pending_signatures(state_dir) if mode != "agent" else 0
    claimed_count = 0
    sent_count = 0
    live_count = 0
    dup_count = 0
    fail_count = 0
    consecutive_failures = 0
    paused_for_cap = False
    paused_for_errors = False
    stopped_by_user = False
    prev_pid = ""
    placed_lands: List[Tuple[str, str]] = []
    failed_items: List[Tuple[str, str]] = []
    last_hint = ""

    def _emit_live(
        phase: str,
        *,
        item_title: str,
        item_num: int,
        next_in_s: int = 0,
        update_card: bool = True,
    ) -> None:
        done_now = already_done_before + live_count + sent_count + dup_count
        rem_now = sum(1 for x in (batch.get("items") or []) if x.get("decision") in ("approved", "failed"))
        step_pace = (
            MULTI_LAND_AGENT_PACE_S
            if (pace_s == BATCH_PUBLISH_PACE_S and mode == "agent" and unique_lands > 1)
            else (pace_s if pace_s > 0 else 4.0)
        )
        eta_min = max(1, int(round((rem_now * (step_pace + 2.5)) / 60.0))) if rem_now > 0 else 0
        pill = format_live_pill_text(
            batch,
            phase=phase,
            item_title=item_title,
            item_num=item_num,
            next_in_s=next_in_s,
            eta_min=eta_min,
            done_total=done_now,
            remaining=rem_now,
            failed=fail_count,
            resumed_from=already_done_before,
        )
        batch["live_state"] = {
            "phase": phase,
            "current_num": item_num,
            "total": total_items,
            "current_title": item_title,
            "done_total": done_now,
            "remaining": rem_now,
            "failed": fail_count,
            "next_in_s": int(next_in_s),
            "eta_min": eta_min,
            "pill_text": pill,
            "updated_at": int(time.time()),
        }
        save_batch(batch, state_dir)
        if pill_cb:
            try:
                pill_cb(pill)
            except Exception:
                pass
        if update_card and progress_cb:
            bar = format_progress_bar(done_now, total_items)
            resume_line = f"• Resumed after {already_done_before} already placed\n" if already_done_before > 0 else ""
            if phase == "waiting":
                step_line = f"• Next up: #{item_num} of {total_items} ({item_title}) in {max(1, int(next_in_s))}s"
            elif phase == "claiming":
                step_line = f"• Claiming land for #{item_num} of {total_items} ({item_title})..."
            elif phase == "retrying":
                step_line = f"• Rate-limit pause — retrying #{item_num} ({item_title}) in {max(1, int(next_in_s))}s..."
            elif phase == "done_item":
                step_line = f"• Just placed: #{item_num} of {total_items} ({item_title})"
            elif phase == "failed_item":
                step_line = f"• Issue on #{item_num} ({item_title}) — continuing with next model"
            else:
                step_line = f"• Now placing: #{item_num} of {total_items} ({item_title})..."
            prog = (
                f"{'🔄 Resuming' if already_done_before > 0 else '🚀 Publishing'} {batch['title']} ({land_summary})\n"
                f"• Progress: {bar}\n"
                + resume_line
                + step_line + "\n"
                + (f"• Claimed: {claimed_count} · " if claimed_count else "• ")
                + f"Placed live: {already_done_before + live_count}"
                + (f" · Queued for sign: {sent_count}" if sent_count else "")
                + (f" · Issues: {fail_count}" if fail_count else "")
                + (f" · ~{eta_min}m left" if eta_min > 0 else "")
            )
            try:
                progress_cb(prog, live_rows)
            except Exception:
                pass

    first_it = to_run[0]
    first_num = int(first_it.get("index", 0)) + 1
    _emit_live("starting", item_title=str(first_it.get("title") or f"Model {first_num}"), item_num=first_num, update_card=True)

    try:
        for pos, it in enumerate(to_run):
            # Reload to observe Stop button press
            fresh = load_batch(batch_id, state_dir)
            if fresh and fresh.get("stop_requested"):
                stopped_by_user = True
                break

            if mode != "agent" and live_pending >= PENDING_QUEUE_SOFT_CAP:
                paused_for_cap = True
                break

            item_pid = str(it.get("parcel_id") or pid).strip().upper()
            item_title = str(it.get("title") or f"Model {pos + 1}")
            item_num = int(it.get("index", pos)) + 1
            if pos > 0 and pace_s > 0:
                eff_pace = (
                    MULTI_LAND_AGENT_PACE_S
                    if (pace_s == BATCH_PUBLISH_PACE_S and mode == "agent" and item_pid != prev_pid)
                    else pace_s
                )
                if _sleep_respecting_stop(
                    batch_id,
                    eff_pace,
                    state_dir,
                    tick_cb=lambda rem_s, _t=item_title, _n=item_num: _emit_live(
                        "waiting", item_title=_t, item_num=_n, next_in_s=rem_s, update_card=False
                    ),
                ):
                    stopped_by_user = True
                    break

            try:
                had_claim = isinstance(it.get("claim"), dict) and bool(it.get("claim")) and not it.get("claimed_ok")
                if had_claim:
                    _emit_live("claiming", item_title=str(it.get("land_name") or item_title), item_num=item_num, update_card=True)
                claim_ok, claim_err, need_tok_refresh = _claim_item_land_if_needed(
                    batch_id,
                    it,
                    mode=mode,
                    pace_s=pace_s,
                    state_dir=state_dir,
                )
                if not claim_ok:
                    if "stopped by user" in claim_err.lower():
                        stopped_by_user = True
                        break
                    info = format_user_error(claim_err, item_name=str(it.get("land_name") or item_title))
                    it["decision"] = "failed"
                    it["error"] = info["summary"]
                    failed_items.append((item_title, info["summary"]))
                    last_hint = info["hint"]
                    fail_count += 1
                    consecutive_failures += 1
                    _emit_live("failed_item", item_title=item_title, item_num=item_num, update_card=True)
                    if consecutive_failures >= 3 and (pos + 1) < len(to_run):
                        paused_for_errors = True
                        break
                    continue
                if had_claim and claim_err != "already_claimed":
                    claimed_count += 1
                item_pid = str(it.get("parcel_id") or pid).strip().upper()

                _emit_live("placing", item_title=item_title, item_num=item_num, update_card=True)
                d_tok = "" if need_tok_refresh else str((load_draft(it["draft_id"], state_dir) or {}).get("confirm_token") or "")
                res = approve_and_place_draft(
                    draft_id=it["draft_id"],
                    confirm_token=d_tok,
                    mode=mode,
                    allow_inline_refresh=True,
                    force_resubmit=False,
                    state_dir=state_dir,
                )
                if not res.get("ok") and res.get("http_status") == 429 and pace_s > 0:
                    retry_s = max(14.0, pace_s)
                    if _sleep_respecting_stop(
                        batch_id,
                        retry_s,
                        state_dir,
                        tick_cb=lambda rem_s, _t=item_title, _n=item_num: _emit_live(
                            "retrying", item_title=_t, item_num=_n, next_in_s=rem_s, update_card=False
                        ),
                    ):
                        stopped_by_user = True
                        break
                    d_tok = str((load_draft(it["draft_id"], state_dir) or {}).get("confirm_token") or "")
                    res = approve_and_place_draft(
                        draft_id=it["draft_id"],
                        confirm_token=d_tok,
                        mode=mode,
                        allow_inline_refresh=True,
                        force_resubmit=False,
                        state_dir=state_dir,
                    )
            except Exception as item_exc:
                logger.warning(
                    "[spray_batch] unexpected error placing item %s (%s) in batch %s",
                    pos,
                    item_title,
                    batch_id,
                    exc_info=True,
                )
                info = format_user_error(item_exc, item_name=item_title)
                it["decision"] = "failed"
                it["error"] = info["summary"]
                failed_items.append((item_title, info["summary"]))
                last_hint = info["hint"]
                fail_count += 1
                consecutive_failures += 1
                _emit_live("failed_item", item_title=item_title, item_num=item_num, update_card=True)
                if consecutive_failures >= 3 and (pos + 1) < len(to_run):
                    paused_for_errors = True
                    break
                continue

            if res.get("ok"):
                consecutive_failures = 0
                if res.get("requiresConfirmation"):
                    it["decision"] = "submitted"
                    sent_count += 1
                    live_pending += 1
                else:
                    it["decision"] = "placed"
                    live_count += 1
                it["error"] = ""
                final_pid = str(res.get("parcelId") or item_pid).strip().upper()
                if _is_valid_parcel_id(final_pid):
                    it["parcel_id"] = final_pid
                    lbl = str(it.get("land_name") or it.get("title") or final_pid)
                    placed_lands.append((lbl, final_pid))
                    prev_pid = final_pid
                _emit_live("done_item", item_title=item_title, item_num=item_num, update_card=True)
            elif res.get("duplicate_pending"):
                consecutive_failures = 0
                it["decision"] = "submitted"
                it["error"] = "Already waiting in your SPRAY.LAND approvals queue"
                dup_count += 1
                _emit_live("done_item", item_title=item_title, item_num=item_num, update_card=True)
            else:
                info = format_user_error(res.get("error") or "Upload failed", item_name=item_title)
                it["decision"] = "failed"
                it["error"] = info["summary"]
                failed_items.append((item_title, info["summary"]))
                last_hint = info["hint"]
                fail_count += 1
                consecutive_failures += 1
                _emit_live("failed_item", item_title=item_title, item_num=item_num, update_card=True)

            if consecutive_failures >= 3 and (pos + 1) < len(to_run):
                paused_for_errors = True
                break
    finally:
        rem = sum(1 for x in (batch.get("items") or []) if x.get("decision") in ("approved", "failed"))
        if stopped_by_user or paused_for_cap or paused_for_errors or fail_count > 0:
            batch["status"] = "paused" if rem > 0 else "completed"
        elif rem == 0:
            batch["status"] = "completed"
        else:
            batch["status"] = "awaiting_review"
        save_batch(batch, state_dir)

    approved_left = sum(1 for x in (batch.get("items") or []) if x.get("decision") == "approved")
    failed_left = sum(1 for x in (batch.get("items") or []) if x.get("decision") == "failed")
    rem = approved_left + failed_left
    total_done_now = sum(1 for x in (batch.get("items") or []) if x.get("decision") in ("placed", "submitted"))
    mode_code = "a" if mode == "agent" else "h"
    alt_code = "h" if mode_code == "a" else "a"
    alt_lbl = "✅ Try Sign as Me" if alt_code == "h" else "⚡ Try Instant (Agent)"
    first_live_pid = placed_lands[0][1] if placed_lands else (pid if _is_valid_parcel_id(pid) else "")
    final_link = parcel_web_url(first_live_pid) if first_live_pid else "https://spray.land"

    lines = []
    if stopped_by_user:
        lines.append(f"🛑 Publishing Paused — {batch['title']}")
    elif paused_for_cap:
        lines.append(f"⏸️ Paused Safely to Protect Your Queue — {batch['title']}")
    elif paused_for_errors:
        lines.append(f"⚠️ Publishing Paused After Repeated Issues — {batch['title']}")
    elif fail_count > 0 and (live_count + sent_count) > 0:
        lines.append(f"⚠️ Batch Partially Placed — {batch['title']}")
    elif fail_count > 0:
        lines.append(f"⚠️ Could Not Place Batch Yet — {batch['title']}")
    else:
        lines.append(f"📲 Batch Submitted — {batch['title']}" if sent_count else f"✅ Batch Finished — {batch['title']}")

    lines.append(f"• {'Lands' if unique_lands > 1 else 'Land'}: {land_summary}")
    lines.append(f"• Overall progress: {format_progress_bar(total_done_now, total_items)}")
    if already_done_before:
        lines.append(f"• Resumed cleanly after {already_done_before} already placed")
    if claimed_count:
        lines.append(f"• Lands claimed automatically: {claimed_count}")
    if sent_count:
        lines.append(f"• Queued for signature: {sent_count}")
    if live_count:
        lines.append(f"• Placed live this run (self-signed): {live_count}")
    if dup_count:
        lines.append(f"• Already waiting in queue (skipped duplicates): {dup_count}")
    if fail_count:
        lines.append(f"• Could not place: {fail_count}")
    if rem:
        lines.append(f"• Remaining: {rem}")

    if failed_items:
        lines.append("\nWhat went wrong:")
        for nm, reason in failed_items[:4]:
            lines.append(f"• {nm}: {reason}")
        if len(failed_items) > 4:
            lines.append(f"• ...and {len(failed_items) - 4} more item(s)")
        if last_hint:
            lines.append(f"\n💡 Options: {last_hint}")

    if unique_lands > 1 and placed_lands:
        lines.append("")
        seen_l: set[str] = set()
        for lbl, lpid in placed_lands:
            if lpid in seen_l:
                continue
            seen_l.add(lpid)
            lines.append(f"• {lbl} — {parcel_web_url(lpid)}")
            if len(seen_l) >= 20:
                break

    if sent_count or dup_count:
        lines.append(
            "\n📲 Action Needed: Open SPRAY.LAND on your phone or other device, tap the Approvals menu, "
            "and confirm the queued transaction(s) (or tap Approve All)."
        )
    if paused_for_cap:
        lines.append("After approving or clearing older requests, tap Continue Remaining below.")

    final_rows: List[List[Dict[str, str]]] = []
    if rem > 0:
        row1: List[Dict[str, str]] = [
            {
                "text": f"▶️ Retry Failed ({rem})" if (failed_left and approved_left == 0) else f"▶️ Retry & Continue ({rem})",
                "callback_data": f"spl:btgo:{batch_id}:{mode_code}",
            },
        ]
        if failed_left > 0 and approved_left > 0:
            row1.append({"text": f"⏭️ Skip Failed ({approved_left})", "callback_data": f"spl:btsf:{batch_id}:{mode_code}"})
        else:
            row1.append({"text": alt_lbl, "callback_data": f"spl:btgo:{batch_id}:{alt_code}"})
        final_rows.append(row1)

        row2: List[Dict[str, str]] = []
        if failed_left > 0 and approved_left > 0:
            row2.append({"text": alt_lbl, "callback_data": f"spl:btgo:{batch_id}:{alt_code}"})
        if failed_left > 0:
            row2.append({"text": "🔍 Inspect Failed", "callback_data": f"spl:btfl:{batch_id}"})
        row2.append({"text": "📋 Summary", "callback_data": f"spl:btsm:{batch_id}"})
        final_rows.append(row2[:3])

    final_rows.append(
        [{"text": "✍️ Confirm on SPRAY.LAND" if (sent_count or dup_count) else "🔗 View Live on SPRAY.LAND", "url": final_link}]
    )
    return {
        "ok": True,
        "already_done": already_done_before,
        "total_done": total_done_now,
        "claimed": claimed_count,
        "sent": sent_count,
        "live": live_count,
        "duplicates_skipped": dup_count,
        "failed": fail_count,
        "remaining": rem,
        "paused_for_cap": paused_for_cap,
        "paused_for_errors": paused_for_errors,
        "stopped": stopped_by_user,
        "failed_items": [{"title": nm, "reason": r} for nm, r in failed_items],
        "placed_lands": [{"land_name": lbl, "parcelId": lpid, "url": parcel_web_url(lpid)} for lbl, lpid in placed_lands],
        "card": "\n".join(lines),
        "inline_rows": final_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Multi-Model Visual Review Gate (Review Each / Approve All)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pc = sub.add_parser("create", help="Stage a batch of .glb models (1 or many lands, optional per-item claim) for 1-tap Approve All or Review Each in Telegram")
    pc.add_argument("--manifest", required=True, help="JSON list of {glb_path, title, description, parcel_id?, land_name?, claim?, offset?, yaw_deg?, scale?}")
    pc.add_argument("--parcel", default="", help="Default parcel ID (optional when manifest items specify parcel_id or claim)")
    pc.add_argument("--land-name", default="")
    pc.add_argument("--title", required=True)
    pc.add_argument("--note", default="")
    pc.add_argument("--no-pbr", action="store_true")
    pc.add_argument("--no-tg", action="store_true")

    ps = sub.add_parser("show", help="Show status of an existing review batch")
    ps.add_argument("--batch", required=True)

    args = parser.parse_args()
    if args.cmd == "create":
        items = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        res = create_review_batch(
            parcel_id=args.parcel,
            land_name=args.land_name or args.parcel,
            batch_title=args.title,
            items=items,
            summary_note=args.note,
            render_pbr=not args.no_pbr,
            send_tg=not args.no_tg,
        )
        out = {k: v for k, v in res.items() if k != "batch"}
        print(json.dumps(out, indent=2))
        return 0 if res.get("ok") else 2

    if args.cmd == "show":
        b = load_batch(args.batch)
        if not b:
            print(json.dumps({"ok": False, "error": "Batch not found"}))
            return 2
        print(json.dumps({"ok": True, "batch_id": b["batch_id"], "status": b["status"], "counts": batch_counts(b)}, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
