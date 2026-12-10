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
from spray_validate import inspect_glb_orientation, sanitize_description, sanitize_title

BATCH_PUBLISH_PACE_S = 12.0
SHEET_COLS = 4
SHEET_ROWS = 2
SHEET_MAX_PER_PAGE = SHEET_COLS * SHEET_ROWS  # 8 zoomed hero tiles per contact sheet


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
        sub_txt = f"Land: {land_name}  ·  Awaiting Your Review (0 published yet)"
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
            draw.text((x0 + 10, ly + 26), f"Height: {h_m:.2f}m ({h_ft:.1f} ft)  ·  3D Check OK", font=f_meta, fill=(116, 224, 198))

        # Footer
        fy = ch - ftr_h
        draw.rectangle([0, fy, cw, ch], fill=(15, 23, 38))
        draw.line([0, fy, cw, fy], fill=(38, 62, 92), width=2)
        draw.text(
            (20, fy + 12),
            "Tap Review Each (1 by 1) to inspect every angle, or Approve All when you love the set.",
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

        item_pid = str(raw.get("parcel_id") or raw.get("parcelId") or parcel_id).strip().upper()
        item_land = str(raw.get("land_name") or raw.get("landName") or (land_name if item_pid == parcel_id.strip().upper() else item_pid)).strip()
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

    nice_land = (land_name or parcel_id).strip()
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
        "parcel_id": parcel_id.strip().upper(),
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
    pid = batch["parcel_id"]
    land = batch.get("land_name") or "your land"
    items = batch.get("items") or []
    c = batch_counts(batch)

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

    text = (
        f"🚀 Ready for Your Review — {batch['title']} ({c['total']} Models)\n"
        f"• Land: {land}\n"
        + h_txt
        + note_txt
        + f"• Quality check: All {c['total']} solid, grounded, and upright\n"
        + f"• Status: {status_line}\n\n"
    )

    rows: List[List[Dict[str, str]]] = []
    if batch.get("status") == "cancelled":
        text += "🗑️ This review batch was discarded — nothing was published."
        rows.append([{"text": "🔗 View Land on SPRAY.LAND", "url": parcel_web_url(pid)}])
        return text, rows

    if done_n == c["total"] and c["total"] > 0:
        text += "✅ All models in this batch have been published!"
        rows.append([{"text": "✍️ Confirm on SPRAY.LAND", "url": parcel_web_url(pid)}])
        return text, rows

    if ready_to_send > 0:
        text += f"Tap below to publish your {ready_to_send} approved model(s), or continue reviewing:"
        rows.append([
            {"text": f"🚀 Publish {ready_to_send} (Sign)", "callback_data": f"spl:btgo:{bid}:h"},
            {"text": f"⚡ Publish {ready_to_send} Now", "callback_data": f"spl:btgo:{bid}:a"},
        ])
    else:
        text += "Nothing has been sent to SPRAY.LAND yet. Choose how you'd like to review:"

    if unreviewed > 0:
        first_idx = next_unreviewed_index(batch, 0)
        lbl = f"🔍 Review Each ({unreviewed} left)" if done_n or ready_to_send or c["rejected"] else "🔍 Review Each (1 by 1)"
        rows.append([{"text": lbl, "callback_data": f"spl:btrv:{bid}:{first_idx}"}])

    if unreviewed > 0:
        rows.append([
            {"text": "✅ Approve All (Sign)", "callback_data": f"spl:btaa:{bid}:h"},
            {"text": "⚡ Approve All Now", "callback_data": f"spl:btaa:{bid}:a"},
        ])

    bottom: List[Dict[str, str]] = []
    if unreviewed > 0 or ready_to_send > 0:
        bottom.append({"text": "❌ Reject All", "callback_data": f"spl:btrj:{bid}"})
    bottom.append({"text": "🔗 View Land", "url": parcel_web_url(pid)})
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

    caption = (
        f"🔍 Model {idx + 1} of {n} — {it['title']}\n"
        f"• Land: {batch.get('land_name') or 'your land'}\n"
        f"• Size: {w_m:.2f} × {h_m:.2f} × {d_m:.2f}m ({h_ft:.1f} ft tall)\n"
        f"• {it.get('description') or ''}\n"
        f"• Status: {dec_lbl}  ({c['approved']} approved · {c['rejected']} rejected)"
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
    land = batch.get("land_name") or "your land"
    mode_lbl = "Place Instantly (no signature needed)" if is_instant else "Place as Me (confirm on your other device)"
    est_min = max(1, int(round((to_send * BATCH_PUBLISH_PACE_S) / 60.0)))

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
        f"• Land: {land}\n"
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


def publish_approved_batch(
    batch_id: str,
    *,
    mode: str = "hybrid",
    approve_all_first: bool = False,
    pace_s: float = BATCH_PUBLISH_PACE_S,
    progress_cb: Optional[Callable[[str, List[List[Dict[str, str]]]], None]] = None,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Publish user-approved models in a batch one by one with safe pacing and pending-queue cap.
    STRICTLY requires live human Telegram inline button authorization!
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
    save_batch(batch, state_dir)

    pid = batch["parcel_id"]
    land = batch.get("land_name") or "your land"
    link = parcel_web_url(pid)
    stop_rows = [[{"text": "🛑 Stop Publishing", "callback_data": f"spl:btst:{batch_id}"}]]

    to_run = [it for it in (batch.get("items") or []) if it.get("decision") in ("approved", "failed")]
    if not to_run:
        batch["status"] = "awaiting_review"
        save_batch(batch, state_dir)
        return {"ok": True, "sent": 0, "remaining": 0, "card": "ℹ️ No approved models left to publish in this batch.", "inline_rows": [[{"text": "🔗 View Land", "url": link}]]}

    live_pending = count_live_pending_signatures(state_dir) if mode != "agent" else 0
    sent_count = 0
    live_count = 0
    dup_count = 0
    fail_count = 0
    paused_for_cap = False
    stopped_by_user = False

    for pos, it in enumerate(to_run):
        # Reload to observe Stop button press
        fresh = load_batch(batch_id, state_dir)
        if fresh and fresh.get("stop_requested"):
            stopped_by_user = True
            break

        if mode != "agent" and live_pending >= PENDING_QUEUE_SOFT_CAP:
            paused_for_cap = True
            break

        if pos > 0 and pace_s > 0:
            slept = 0.0
            while slept < pace_s:
                step = min(1.0, pace_s - slept)
                time.sleep(step)
                slept += step
                fresh = load_batch(batch_id, state_dir)
                if fresh and fresh.get("stop_requested"):
                    stopped_by_user = True
                    break
            if stopped_by_user:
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
        if not res.get("ok") and res.get("http_status") == 429 and pace_s > 0:
            time.sleep(max(14.0, pace_s))
            d_tok = str((load_draft(it["draft_id"], state_dir) or {}).get("confirm_token") or "")
            res = approve_and_place_draft(
                draft_id=it["draft_id"],
                confirm_token=d_tok,
                mode=mode,
                allow_inline_refresh=True,
                force_resubmit=False,
                state_dir=state_dir,
            )

        if res.get("ok"):
            if res.get("requiresConfirmation"):
                it["decision"] = "submitted"
                sent_count += 1
                live_pending += 1
            else:
                it["decision"] = "placed"
                live_count += 1
            it["error"] = ""
        elif res.get("duplicate_pending"):
            it["decision"] = "submitted"
            it["error"] = "Already waiting in your SPRAY.LAND approvals queue"
            dup_count += 1
        else:
            it["decision"] = "failed"
            it["error"] = str(res.get("error") or "Upload failed")[:180]
            fail_count += 1

        save_batch(batch, state_dir)

        if progress_cb and ((pos + 1) % 2 == 0 or pos == 0):
            prog = (
                f"🚀 Publishing {batch['title']} to {land}...\n"
                f"• Progress: {pos + 1} of {len(to_run)} checked\n"
                f"• Sent for signature: {sent_count} · Live: {live_count}"
                + (f" · Already pending: {dup_count}" if dup_count else "")
                + (f" · Failed: {fail_count}" if fail_count else "")
            )
            try:
                progress_cb(prog, stop_rows)
            except Exception:
                pass

    rem = sum(1 for x in (batch.get("items") or []) if x.get("decision") in ("approved", "failed"))
    if stopped_by_user or paused_for_cap:
        batch["status"] = "paused"
    elif rem == 0:
        batch["status"] = "completed"
    else:
        batch["status"] = "awaiting_review"
    save_batch(batch, state_dir)

    mode_code = "a" if mode == "agent" else "h"
    lines = []
    if stopped_by_user:
        lines.append(f"🛑 Publishing Paused — {batch['title']}")
    elif paused_for_cap:
        lines.append(f"⏸️ Paused Safely to Protect Your Queue — {batch['title']}")
    else:
        lines.append(f"📲 Batch Submitted — {batch['title']}" if sent_count else f"✅ Batch Finished — {batch['title']}")

    lines.append(f"• Land: {land}")
    if sent_count:
        lines.append(f"• Queued for signature: {sent_count}")
    if live_count:
        lines.append(f"• Placed live instantly: {live_count}")
    if dup_count:
        lines.append(f"• Already waiting in queue (skipped duplicates): {dup_count}")
    if fail_count:
        lines.append(f"• Failed: {fail_count}")
    if rem:
        lines.append(f"• Remaining ready to send: {rem}")

    if sent_count or dup_count:
        lines.append(
            "\n📲 Action Needed: Open SPRAY.LAND on your phone or other device, tap the Approvals menu, "
            "and confirm the queued transaction(s) (or tap Approve All)."
        )
    if paused_for_cap:
        lines.append("After approving or clearing older requests, tap Continue Remaining below.")

    final_rows: List[List[Dict[str, str]]] = [
        [{"text": "✍️ Confirm on SPRAY.LAND" if (sent_count or dup_count) else "🔗 View Live on SPRAY.LAND", "url": link}]
    ]
    if rem > 0:
        final_rows.append([
            {"text": f"▶️ Continue Remaining ({rem})", "callback_data": f"spl:btgo:{batch_id}:{mode_code}"},
            {"text": "📋 Summary", "callback_data": f"spl:btsm:{batch_id}"},
        ])
    return {
        "ok": True,
        "sent": sent_count,
        "live": live_count,
        "duplicates_skipped": dup_count,
        "failed": fail_count,
        "remaining": rem,
        "paused_for_cap": paused_for_cap,
        "stopped": stopped_by_user,
        "card": "\n".join(lines),
        "inline_rows": final_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Multi-Model Visual Review Gate (Review Each / Approve All)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pc = sub.add_parser("create", help="Stage a batch of .glb models for Review Each / Approve All in Telegram")
    pc.add_argument("--manifest", required=True, help="JSON list of {glb_path, title, description, offset, yaw_deg, scale}")
    pc.add_argument("--parcel", required=True)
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
