#!/usr/bin/env python3
"""
spray_models3d.py — 6-Repo 3D Model Catalog + Custom Specific 3D Generator
+ Mandatory Visual Preview Approval Gate (Approve / Edit / Reject).

Connects directly to ALL 6 SPRAY.LAND 3D repositories (14,793+ models):
  kenney | quaternius | nasa | khronos | pixels | xeroemoji
AND supports custom user-prompted 3D `.glb` / 4x voxel generation via `spray_glb_gen.py`.

NON-NEGOTIABLE RULE:
Nothing is placed on any Land until:
  1. A visual multi-view PNG preview is rendered (`spray_preview.py`),
  2. The preview photo is sent to Telegram (or returned locally) with exact dimensions & fit,
  3. The user explicitly approves with the single-use `spl1_...` HMAC token (or edits/rejects).
"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import hashlib
import hmac
import json
import math
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from spray_confirm import PREVIEW_TOKEN_TTL_S, get_state_dir, mint_token, verify_and_consume
from spray_glb_gen import build_glb_from_blueprint, fallback_blueprint_for_prompt
from spray_http import call_mcp_tool, http_download_bytes, http_request_json, parcel_web_url
from spray_notify import _tg_photo_delivered, load_profile_env, send_photo, send_telegram
from spray_preview import (
    parse_glb_triangles,
    render_fallback_card_png,
    render_preview_png,
    voxels_to_triangles,
)
from spray_validate import (
    inspect_glb_orientation,
    sanitize_description,
    sanitize_title,
    submit_mcp_with_self_heal,
)

_REAL_3D_PREVIEW_ENGINES = frozenset({"threejs_pbr_webgl", "software_specular"})
PENDING_QUEUE_SOFT_CAP = 22  # SPRAY.LAND approval dropdown displays up to 25 pending requests

_INLINE_GATE_LOCK = threading.Lock()
_INLINE_GATE_SECRET: Optional[str] = None
_INLINE_TLS = threading.local()


_AGENT_KERNEL_ENV_KEYS = (
    "HERMES_KERNEL_DIR",
    "HERMES_KERNEL_SENTINEL",
    "HERMES_KERNEL_PARENT_DEATH_FD",
    "HERMES_KERNEL_SPILL_DIR",
    "HERMES_RPC_SOCKET",
    "HERMES_RPC_TOKEN",
)


def _is_agent_shell_subprocess() -> bool:
    """
    Detect ad-hoc bash/Python scripts launched by the LLM agent (outside the live Telegram gateway).
    Inside the live gateway daemon `gateway.run` is imported in-process (even if the process sets
    HERMES_AGENT in os.environ for telemetry); standalone `terminal` scripts and `execute_code`
    kernels never have `gateway.run` loaded (and kernels set `HERMES_KERNEL_*` / `HERMES_RPC_*`).
    """
    if any(bool(os.environ.get(k, "").strip()) for k in _AGENT_KERNEL_ENV_KEYS):
        return True
    if sys.modules.get("gateway.run") is not None:
        return False
    return (
        os.environ.get("HERMES_AGENT", "").strip().lower() == "true"
        or os.environ.get("AI_AGENT", "").strip().lower() == "hermes-agent"
    )


def is_telegram_preview_gated(state_dir: Optional[Path] = None) -> bool:
    """
    True whenever 3D model placements must pass the visual Telegram preview gate:
    1) Inside any Hermes agent `terminal` or `execute_code` subprocess (regardless of state_dir), OR
    2) Against the live default state directory on a host configured with TELEGRAM_BOT_TOKEN
       (defends even against `env -i` stripping HERMES_* markers).
    Isolated temp `state_dir` calls outside an agent shell remain ungated for offline unit tests.
    """
    if _is_agent_shell_subprocess():
        return True
    try:
        if get_state_dir(state_dir).resolve() == get_state_dir(None).resolve():
            env = load_profile_env()
            if (env.get("TELEGRAM_BOT_TOKEN") or "").strip():
                return True
    except Exception:
        pass
    return False


def _recent_single_preview_count(state_dir: Optional[Path] = None, window_s: int = 900) -> int:
    """Count non-batch single previews staged in the recent window to auto-detect accidental one-by-one batching."""
    cutoff = time.time() - max(60, int(window_s))
    count = 0
    for p in _drafts_dir(state_dir).glob("drf_*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("batch_id"):
            continue
        if float(d.get("created_at") or 0) >= cutoff:
            count += 1
    return count


def _deliver_preview_photo(
    draft: Dict[str, Any],
    preview_png: Path,
    caption: str,
    parcel_id: str,
    *,
    send_tg: bool,
    state_dir: Optional[Path],
) -> Dict[str, Any]:
    """Send the rendered 3D preview photo to Telegram with inline buttons and persist the delivery receipt."""
    if not send_tg:
        draft["preview_delivered"] = False
        draft["preview_tg_message_id"] = None
        draft["preview_sent_at"] = None
        draft["preview_tg_error"] = "suppressed (--no-tg)"
        _save_draft(draft, state_dir)
        return {
            "ok": True,
            "telegram_sent": False,
            "preview_delivered": False,
            "preview_tg_message_id": None,
            "warning": (
                "Preview image was NOT sent to Telegram (--no-tg). Do NOT claim a preview is above, "
                "do NOT ask the user to approve or place it, and placement stays blocked until you "
                "re-run without --no-tg and confirm telegram_sent=true."
            ),
            "next_step": "Preview rendered locally only — re-run without --no-tg to send the image to Telegram before asking the user.",
        }

    inline_rows = build_preview_inline_rows(draft["draft_id"], parcel_id)
    tg_res = send_photo(preview_png, caption=caption, inline_rows=inline_rows)
    delivered, msg_id = _tg_photo_delivered(tg_res)
    err = None if delivered else str((tg_res.get("error") if isinstance(tg_res, dict) else None) or "Telegram sendPhoto failed")
    draft["preview_delivered"] = delivered
    draft["preview_tg_message_id"] = msg_id
    draft["preview_sent_at"] = int(time.time()) if delivered else None
    draft["preview_tg_error"] = err
    _save_draft(draft, state_dir)

    if not delivered:
        return {
            "ok": False,
            "telegram_sent": False,
            "preview_delivered": False,
            "preview_tg_message_id": None,
            "telegram_error": err,
            "error": (
                f"Preview rendered locally, but Telegram photo delivery failed ({err}). "
                "Do NOT claim a preview is above or ask the user to place this model until the photo sends successfully."
            ),
        }

    out: Dict[str, Any] = {
        "ok": True,
        "telegram_sent": True,
        "preview_delivered": True,
        "preview_tg_message_id": msg_id,
        "next_step": (
            "Preview photo delivered to Telegram WITH inline Approve/Reject buttons attached. "
            "STOP here — do NOT call approve-place, do NOT place a test copy, and wait for the user to inspect the image and tap a button."
        ),
    }
    if not draft.get("batch_id"):
        recent_n = _recent_single_preview_count(state_dir, window_s=900)
        if recent_n >= 2:
            out["batch_detected"] = True
            out["recent_single_previews"] = recent_n
            out["batch_hint"] = (
                f"BATCH DETECTED ({recent_n} separate single previews staged in the last 15 min): "
                "STOP sending models one by one! Bundle ALL remaining models (1 or many lands — each manifest item supports "
                "optional 'parcel_id', 'land_name', and 'claim': {parcelId, lat, lng, customName, description, volume} for "
                "sequential auto-claim as starter slots unlock) into ONE `spray_batch.py create` call so the user sees contact "
                "sheets and taps `⚡ Approve & Place All` ONCE instead of approving every single model individually!"
            )
    return out


def _sanitize_cli_output(obj: Any) -> Any:
    """Strip raw confirm_token secrets from CLI stdout when Telegram button gating is active."""
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            if k == "confirm_token":
                out["confirm_token_redacted"] = True
                out["awaiting_human_button"] = True
            else:
                out[k] = _sanitize_cli_output(v)
        return out
    if isinstance(obj, list):
        return [_sanitize_cli_output(x) for x in obj]
    return obj


def register_inline_ui_gate(telegram_app: Any) -> str:
    """
    Bind an in-memory capability token exclusively to the live Telegram inline-button plugin.
    Refuses agent shell subprocesses and objects that aren't a Telegram Application.
    """
    global _INLINE_GATE_SECRET
    if _is_agent_shell_subprocess():
        raise PermissionError("Inline UI gate cannot be registered from an agent shell subprocess.")
    if not (hasattr(telegram_app, "add_handler") and hasattr(telegram_app, "bot")):
        raise PermissionError("Inline UI gate requires a live Telegram Application instance.")
    with _INLINE_GATE_LOCK:
        if _INLINE_GATE_SECRET is None:
            _INLINE_GATE_SECRET = secrets.token_hex(24)
        return _INLINE_GATE_SECRET


@contextmanager
def human_inline_button_context(gate_secret: str) -> Iterator[None]:
    """Authorize inline token refresh, force_resubmit, and batch publishing strictly for a human Telegram button click."""
    if _is_agent_shell_subprocess():
        raise PermissionError("Human inline button actions are blocked inside agent shell subprocesses.")
    expected = _INLINE_GATE_SECRET
    if not gate_secret or not expected or not hmac.compare_digest(str(gate_secret), expected):
        raise PermissionError("Invalid inline UI gate capability token.")
    prev = bool(getattr(_INLINE_TLS, "authorized", False))
    _INLINE_TLS.authorized = True
    try:
        yield
    finally:
        _INLINE_TLS.authorized = prev


def is_human_inline_authorized() -> bool:
    """True ONLY while executing inside a real authorized Telegram inline-button callback."""
    return (not _is_agent_shell_subprocess()) and bool(getattr(_INLINE_TLS, "authorized", False))

DEFAULT_STUDIO_URLS = [
    "http://127.0.0.1:8866",
]


def _studio_candidates() -> Tuple[List[str], str]:
    env = load_profile_env()
    raw_url = (env.get("SPRAYLAND_STUDIO_URL") or "").strip()
    token = (env.get("SPRAYLAND_STUDIO_TOKEN") or "").strip()
    urls: List[str] = []
    if raw_url:
        urls.extend([u.strip().rstrip("/") for u in raw_url.split(",") if u.strip()])
    for d in DEFAULT_STUDIO_URLS:
        if d not in urls:
            urls.append(d)
    return urls, token


def check_studio_health(timeout: float = 2.5) -> Dict[str, Any]:
    """Quick non-blocking check whether Local GPU 3D Studio is awake on Tailscale."""
    urls, token = _studio_candidates()
    for base in urls:
        code, resp, _ = http_request_json("GET", f"{base}/health", timeout=timeout)
        if code == 200 and isinstance(resp, dict) and resp.get("ok"):
            return {"ok": True, "url": base, "has_token": bool(token), "health": resp}
    return {"ok": False, "error": "Local GPU 3D Studio unreachable (PC asleep or service stopped)."}


def call_studio_render_preview(
    glb_bytes: bytes,
    *,
    title: str,
    source: str,
    parcel_id: str,
    scale: float,
) -> Optional[Dict[str, Any]]:
    """Ask Three.js WebGL PBR Studio to render a photorealistic preview PNG if awake."""
    urls, token = _studio_candidates()
    if not token:
        return None
    st = check_studio_health(timeout=2.0)
    if not st.get("ok"):
        return None
    code, resp, _ = http_request_json(
        "POST",
        f"{st['url']}/api/render-preview",
        headers={"Authorization": f"Bearer {token}"},
        body={
            "glb_base64": base64.b64encode(glb_bytes).decode("ascii"),
            "title": title[:80],
            "source": source[:80],
            "parcel_id": parcel_id[:64],
            "scale": float(scale),
        },
        timeout=40.0,
    )
    if code == 200 and isinstance(resp, dict) and resp.get("ok") and resp.get("preview_png_base64"):
        try:
            return {
                "ok": True,
                "preview_png_bytes": base64.b64decode(resp["preview_png_base64"]),
                "dimensions_m": resp.get("dimensions_m"),
                "triangle_count": resp.get("triangle_count"),
                "preview_engine": "threejs_pbr_webgl",
            }
        except Exception:
            return None
    return None


def call_studio_generate(
    *,
    prompt: str,
    max_height_m: float,
    facing_deg: float,
    style_hint: str,
    parcel_id: str,
    title: str,
    scale: float,
    concept_img_bytes: Optional[bytes] = None,
    timeout: float = 190.0,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Call Local GPU 3D Studio to craft/sculpt custom .glb + Three.js PBR preview."""
    _urls, token = _studio_candidates()
    if not token:
        return None, "SPRAYLAND_STUDIO_TOKEN not configured"
    st = check_studio_health(timeout=2.5)
    if not st.get("ok"):
        return None, st.get("error", "Studio offline")
    body: Dict[str, Any] = {
        "prompt": prompt,
        "max_height_m": float(max_height_m),
        "facing_deg": float(facing_deg),
        "style_hint": style_hint,
        "parcel_id": parcel_id,
        "title": title,
        "scale": float(scale),
    }
    if concept_img_bytes:
        body["concept_img_base64"] = base64.b64encode(concept_img_bytes).decode("ascii")
    code, resp, _ = http_request_json(
        "POST",
        f"{st['url']}/api/generate",
        headers={"Authorization": f"Bearer {token}"},
        body=body,
        timeout=timeout,
    )
    if code == 200 and isinstance(resp, dict) and resp.get("ok") and resp.get("glb_base64"):
        return resp, ""
    detail = resp.get("detail") if isinstance(resp, dict) else str(resp)[:200]
    return None, f"Studio HTTP {code}: {detail}"

CONNECTED_REPOS = [
    ("kenney", "Kenney 3D (CC0)", "maximusmaximus/kenney"),
    ("quaternius", "Quaternius (CC0)", "maximusmaximus/quaternius-showcase"),
    ("nasa", "NASA 3D", "nasa/NASA-3D-Resources"),
    ("khronos", "Khronos PBR", "KhronosGroup/glTF-Sample-Assets"),
    ("pixels", "Pixels Atlas", "maximusmaximus/pixels"),
    ("xeroemoji", "XeroEmoji Pile", "maximusmaximus/xeroemoji-pile"),
]


def _drafts_dir(state_dir: Optional[Path] = None) -> Path:
    d = get_state_dir(state_dir) / "pending_placements"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _previews_dir(state_dir: Optional[Path] = None) -> Path:
    d = get_state_dir(state_dir) / "previews"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save_draft(draft: Dict[str, Any], state_dir: Optional[Path] = None) -> Path:
    p = _drafts_dir(state_dir) / f"{draft['draft_id']}.json"
    p.write_text(json.dumps(draft, indent=2) + "\n", encoding="utf-8")
    return p


def load_draft(draft_id: str, state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    safe = "".join(c for c in draft_id if c.isalnum() or c in ("_", "-"))
    p = _drafts_dir(state_dir) / f"{safe}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def list_pending_drafts(state_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    out = []
    for p in sorted(_drafts_dir(state_dir).glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if d.get("status") == "awaiting_approval":
                out.append(d)
        except Exception:
            continue
    return out


def search_catalog(
    query: str,
    *,
    source: str = "all",
    limit: int = 8,
    mode: str = "agent",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    res = call_mcp_tool(
        "search_3d_catalog",
        {"query": query.strip(), "source": source, "limit": max(1, min(20, int(limit)))},
        mode=mode,
        state_dir=state_dir,
    )
    if not res.get("ok"):
        return res
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    items = data.get("items") or data.get("results") or []
    return {
        "ok": True,
        "query": query,
        "source": source,
        "totalMatches": data.get("totalMatches", len(items)),
        "totalCatalogCount": data.get("totalCatalogCount", 14793),
        "sources": data.get("sources") or [],
        "items": items[:limit],
    }


def format_search_card(res: Dict[str, Any]) -> str:
    if not res.get("ok"):
        return f"❌ 3D catalog search failed: {res.get('error', 'Unknown error')}"
    items = res.get("items") or []
    if not items:
        return (
            f"🔍 No exact matches for \"{res['query']}\" in the 6 connected repos.\n"
            "💡 Type your custom description and I'll generate a bespoke 3D model and show you a preview!"
        )
    lines = [
        f"🧊 3D Model Matches for \"{res['query']}\" ({res.get('totalMatches', len(items))} found)",
    ]
    for i, it in enumerate(items[:8], 1):
        title = it.get("title") or "3D Model"
        src = it.get("sourceName") or it.get("source") or ""
        cat = f" · {it['category']}" if it.get("category") else ""
        detail = f" ({src}{cat})" if (src or cat) else ""
        lines.append(f"{i}. {title}{detail}")
    lines.append("")
    lines.append("Reply with a number to preview it in 3D, or describe any custom idea and I'll design it from scratch!")
    return "\n".join(lines)


def stage_catalog_preview(
    *,
    catalog_item_id: str,
    parcel_id: str,
    title: str = "",
    description: str = "",
    scale: float = 1.0,
    rotation_y: float = 0.0,
    offset: Optional[List[float]] = None,
    send_tg: bool = True,
    mode: str = "agent",
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Validate a repo 3D model, render visual 3-view preview PNG, mint spl1_... approval token."""
    anchor = offset or [0.0, 0.0, 0.0]
    val_args: Dict[str, Any] = {
        "catalogItemId": catalog_item_id,
        "parcelId": parcel_id,
        "modelScale": float(scale),
        "anchorOffset": {"x": float(anchor[0]), "y": float(anchor[1]), "z": float(anchor[2])},
    }
    val = call_mcp_tool("validate_3d_model_url", val_args, mode=mode, state_dir=state_dir)
    vdata = val.get("data") if isinstance(val.get("data"), dict) else {}

    # Resolve model URL & metadata via catalog search if validate didn't echo URL
    model_url = str(vdata.get("modelUrl") or vdata.get("resolvedUrl") or "")
    item_title = title or str(vdata.get("title") or catalog_item_id.split(":")[-1].replace("-", " ").title())
    source_id = catalog_item_id.split(":")[0] if ":" in catalog_item_id else "catalog"
    if not model_url:
        q_hint = catalog_item_id.split(":")[-1].split("/")[-1]
        sres = search_catalog(q_hint, source=source_id if source_id in dict((r[0], r[1]) for r in CONNECTED_REPOS) else "all", limit=10, mode=mode, state_dir=state_dir)
        for it in sres.get("items") or []:
            if it.get("id") == catalog_item_id:
                model_url = str(it.get("modelUrl") or "")
                item_title = title or str(it.get("title") or item_title)
                break

    # Apply maxSafeScale hint automatically if user kept scale=1.0 and model is oversized
    max_safe = vdata.get("maxSafeScale")
    effective_scale = float(scale)
    if isinstance(max_safe, (int, float)) and max_safe > 0 and effective_scale > float(max_safe):
        effective_scale = round(float(max_safe) * 0.95, 3)

    draft_id = f"drf_{secrets.token_hex(5)}"
    preview_png = _previews_dir(state_dir) / f"{draft_id}.png"

    render_info: Dict[str, Any] = {}
    if model_url:
        code, blob, dl_err = http_download_bytes(model_url, timeout=25.0)
        if code == 200 and blob:
            # Prefer photorealistic Three.js WebGL PBR Studio render on GPU Studio Host if awake!
            studio_pbr = call_studio_render_preview(
                blob,
                title=item_title,
                source=f"Repo: {source_id}",
                parcel_id=parcel_id,
                scale=effective_scale,
            )
            if studio_pbr and studio_pbr.get("ok"):
                preview_png.write_bytes(studio_pbr["preview_png_bytes"])
                render_info = {
                    "ok": True,
                    "preview_path": str(preview_png),
                    "dimensions_m": studio_pbr.get("dimensions_m"),
                    "raw_triangle_count": studio_pbr.get("triangle_count", 0),
                    "preview_engine": "threejs_pbr_webgl",
                }
            else:
                try:
                    mesh = parse_glb_triangles(blob, scale=effective_scale, rotation_y_deg=rotation_y)
                    render_info = render_preview_png(
                        mesh,
                        preview_png,
                        title=item_title,
                        source_badge=f"Repo: {source_id}",
                        parcel_id=parcel_id,
                        scale=effective_scale,
                    )
                except Exception as e:
                    render_info = render_fallback_card_png(
                        preview_png,
                        title=item_title,
                        source_badge=f"Repo: {source_id}",
                        note=f"Mesh preview fallback ({str(e)[:80]}) · Validated by SPRAY.LAND",
                        parcel_id=parcel_id,
                    )
        else:
            render_info = render_fallback_card_png(
                preview_png,
                title=item_title,
                source_badge=f"Repo: {source_id}",
                note=f"Remote fetch skipped ({dl_err[:70]})",
                parcel_id=parcel_id,
            )
    else:
        render_info = render_fallback_card_png(
            preview_png,
            title=item_title,
            source_badge=f"Repo: {source_id}",
            note=f"Catalog ID: {catalog_item_id}",
            parcel_id=parcel_id,
        )

    place_params = {
        "parcelId": parcel_id,
        "title": sanitize_title(item_title, fallback="Catalog 3D Model"),
        "description": sanitize_description(
            description or f"{item_title} sourced from {source_id} 3D catalog.",
            fallback=f"3D model sourced from {source_id} catalog.",
        ),
        "catalogItemId": catalog_item_id,
        "modelScale": effective_scale,
        "modelRotationY": round(math.radians(float(rotation_y)), 6),
        "anchorOffset": {"x": float(anchor[0]), "y": float(anchor[1]), "z": float(anchor[2])},
    }
    tok = mint_token(
        "place_3d_model",
        parcel_id,
        place_params,
        ttl_s=PREVIEW_TOKEN_TTL_S,
        metadata={"draft_id": draft_id},
        state_dir=state_dir,
    )

    draft = {
        "draft_id": draft_id,
        "kind": "catalog",
        "status": "awaiting_approval",
        "created_at": int(time.time()),
        "parcel_id": parcel_id,
        "source_badge": f"Repo: {source_id}",
        "model_url": model_url,
        "preview_path": str(preview_png),
        "dimensions_m": render_info.get("dimensions_m") or vdata.get("dimensions"),
        "validation_ok": bool(val.get("ok")),
        "validation_note": val.get("error") if not val.get("ok") else "Fits parcel bounds",
        "place_params": place_params,
        "confirm_token": tok["token"],
    }
    _save_draft(draft, state_dir)

    _SOURCE_NAMES = {
        "kenney": "Kenney 3D Library",
        "quaternius": "Quaternius 3D Library",
        "nasa": "NASA 3D Collection",
        "khronos": "Khronos 3D Collection",
        "pixels": "Pixel Atlas Library",
        "xeroemoji": "3D Emoji Pack",
    }
    src_lbl = _SOURCE_NAMES.get(str(source_id or "").lower(), "3D Model Library")
    dims = draft.get("dimensions_m")
    dim_txt = f"{dims[0]:.2f}×{dims[1]:.2f}×{dims[2]:.2f}m" if isinstance(dims, list) and len(dims) == 3 else "checked"
    caption = (
        f"🖼️ 3D Preview Ready — {item_title}\n"
        f"• Collection: {src_lbl}\n"
        f"• Size: {dim_txt} · Scale: {effective_scale:g}x\n"
        "Tap ✅ Place as Me (confirm on SPRAY.LAND), ⚡ Place Instantly (no signature), or ❌ Reject."
    )
    delivery = _deliver_preview_photo(draft, preview_png, caption, parcel_id, send_tg=send_tg, state_dir=state_dir)
    return {**delivery, "draft": draft, "caption": caption}


def stage_custom_generated_preview(
    *,
    prompt: str,
    parcel_id: str,
    title: str = "",
    description: str = "",
    max_height_m: float = 3.0,
    style_hint: str = "",
    scale: float = 1.0,
    rotation_y: float = 0.0,
    offset: Optional[List[float]] = None,
    concept_img_bytes: Optional[bytes] = None,
    offline: bool = False,
    send_tg: bool = True,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Generate a studio-grade custom binary .glb from user prompt, render visual PBR preview PNG,
    and mint single-use spl1_... approval token.

    3-Tier Routing (ZERO silent generic placeholder fallbacks!):
      1. Local GPU 3D Studio (Tailscale) -> Precision Craft / Hunyuan3D-2mini /
         Composite + Photorealistic Three.js WebGL PBR preview PNG.
      2. Pi-Native 24/7 Precision Fallback -> True .ttf bevelled typography, curved rings &
         double-sided Venice-art coins directly on Raspberry Pi when PC is asleep.
      3. Honest Error -> Never silently emits a generic cylinder/pyramid monolith if GPU Studio
         is offline for an organic sculpture prompt!
    """
    anchor = offset or [0.0, 0.0, 0.0]
    draft_id = f"drf_{secrets.token_hex(5)}"
    glb_path = _previews_dir(state_dir) / f"{draft_id}.glb"
    preview_png = _previews_dir(state_dir) / f"{draft_id}.png"

    glb_bytes: Optional[bytes] = None
    preview_png_bytes: Optional[bytes] = None
    engine = ""
    preview_engine = "software_specular"
    meta: Dict[str, Any] = {}
    item_title = (title or "").strip()

    if offline:
        # Offline deterministic path strictly for local unit tests
        try:
            from spray_mesh_craft import craft_precision_glb, parse_typography_and_coin_intent

            intent = parse_typography_and_coin_intent(prompt)
            if intent["is_precision_craft"]:
                glb_bytes, meta = craft_precision_glb(
                    prompt, max_height_m=max_height_m, facing_deg=rotation_y, use_venice_art=False
                )
                engine = "precision_mesh_craft_offline"
        except Exception:
            glb_bytes = None
        if glb_bytes is None:
            bp = fallback_blueprint_for_prompt(prompt, max_height_m)
            glb_bytes, meta = build_glb_from_blueprint(bp)
            engine = "deterministic_offline_test"
    else:
        # Tier 1: Try Local GPU 3D Studio over Tailscale
        studio_res, studio_err = call_studio_generate(
            prompt=prompt,
            max_height_m=max_height_m,
            facing_deg=rotation_y,
            style_hint=style_hint,
            parcel_id=parcel_id,
            title=item_title,
            scale=scale,
            concept_img_bytes=concept_img_bytes,
        )
        if studio_res and studio_res.get("ok"):
            glb_bytes = base64.b64decode(studio_res["glb_base64"])
            if studio_res.get("preview_png_base64"):
                preview_png_bytes = base64.b64decode(studio_res["preview_png_base64"])
                preview_engine = str(studio_res.get("preview_engine") or "threejs_pbr_webgl")
            engine = str(studio_res.get("engine") or "studio_gpu")
            meta = {
                "title": studio_res.get("title") or prompt[:48],
                "dimensions_m": studio_res.get("dimensions_m"),
                "triangle_count": int(studio_res.get("triangle_count") or 0),
                "size_bytes": len(glb_bytes),
                "within_limits": bool(studio_res.get("within_limits", True)),
            }
        else:
            # Tier 2: 24/7 Pi-Native Precision Craft Fallback for Typography / Curved Rings / Coins
            precision_attempted = False
            try:
                from spray_mesh_craft import craft_precision_glb, parse_typography_and_coin_intent

                intent = parse_typography_and_coin_intent(prompt)
                if intent["is_precision_craft"]:
                    precision_attempted = True
                    glb_bytes, meta = craft_precision_glb(
                        prompt,
                        max_height_m=max_height_m,
                        facing_deg=rotation_y,
                        use_venice_art=True,
                    )
                    engine = "precision_mesh_craft_pi"
            except Exception as e:
                if precision_attempted:
                    return {
                        "ok": False,
                        "error": f"Precision 3D craft failed on Pi ({e}) and Local GPU Studio was unavailable ({studio_err}).",
                    }

            # Tier 3: Honest Error — NEVER silently substitute a fake monolith!
            if glb_bytes is None:
                return {
                    "ok": False,
                    "error": (
                        "Local GPU 3D Studio is currently offline/asleep, so custom organic 3D sculpting "
                        "is paused (3D bevelled typography & double-sided coins still work 24/7 on Pi!). "
                        "Wake GPU Studio Host or search the 6 connected repos (14,793 ready-made models) instead. "
                        f"({studio_err})"
                    ),
                }

    if not meta.get("within_limits", True) or len(glb_bytes) > 4 * 1024 * 1024:
        return {"ok": False, "error": "Generated model exceeded SPRAY.LAND 4MB / 150k-triangle cap."}

    orient_audit = inspect_glb_orientation(glb_bytes)
    if not orient_audit.get("ok", True):
        return {
            "ok": False,
            "orientation_error": True,
            "orientation_audit": orient_audit,
            "error": "Generated 3D model failed orientation check: " + "; ".join(orient_audit.get("issues") or []),
        }

    glb_path.write_bytes(glb_bytes)
    item_title = (item_title or str(meta.get("title") or prompt[:44])).strip()

    if preview_png_bytes:
        preview_png.write_bytes(preview_png_bytes)
        render_info = {
            "ok": True,
            "preview_path": str(preview_png),
            "dimensions_m": meta.get("dimensions_m") or [1.0, 1.0, 1.0],
        }
    else:
        mesh = parse_glb_triangles(glb_bytes, scale=scale, rotation_y_deg=0.0)
        render_info = render_preview_png(
            mesh,
            preview_png,
            title=item_title,
            source_badge=f"Custom 3D ({engine})",
            parcel_id=parcel_id,
            scale=scale,
        )

    rotation_baked = engine != "deterministic_offline_test"
    place_params = {
        "parcelId": parcel_id,
        "title": sanitize_title(item_title, fallback="Custom 3D Sculpture"),
        "description": sanitize_description(
            description or f"Custom 3D model: {prompt.strip()}",
            fallback="Custom 3D sculpture crafted for AR display.",
        ),
        "modelFormat": "glb",
        "modelScale": float(scale),
        # facing_deg is already baked into the exported .glb mesh; SPRAY.LAND expects radians in modelRotationY!
        "modelRotationY": 0.0 if rotation_baked else round(math.radians(float(rotation_y)), 6),
        "anchorOffset": {"x": float(anchor[0]), "y": float(anchor[1]), "z": float(anchor[2])},
        "localGlbSha256": hashlib.sha256(glb_bytes).hexdigest(),
    }

    tok = mint_token(
        "place_3d_model",
        parcel_id,
        place_params,
        ttl_s=PREVIEW_TOKEN_TTL_S,
        metadata={"draft_id": draft_id},
        state_dir=state_dir,
    )

    dims = render_info.get("dimensions_m") or meta.get("dimensions_m") or [1.0, 1.0, 1.0]
    tri_count = int(meta.get("triangle_count") or 0)
    size_bytes = len(glb_bytes)

    draft = {
        "draft_id": draft_id,
        "kind": "custom_glb",
        "status": "awaiting_approval",
        "created_at": int(time.time()),
        "parcel_id": parcel_id,
        "prompt": prompt,
        "style_hint": style_hint,
        "engine": engine,
        "preview_engine": preview_engine,
        "glb_path": str(glb_path),
        "preview_path": str(preview_png),
        "dimensions_m": dims,
        "triangle_count": tri_count,
        "size_bytes": size_bytes,
        "place_params": place_params,
        "confirm_token": tok["token"],
    }
    _save_draft(draft, state_dir)

    desc_line = f"• {place_params['description']}\n" if place_params.get("description") else ""
    caption = (
        f"✨ 3D Preview Ready — {item_title}\n"
        + desc_line
        + f"• Size: {dims[0]:.2f}×{dims[1]:.2f}×{dims[2]:.2f}m\n"
        + "Tap ✅ Place as Me (confirm on SPRAY.LAND), ⚡ Place Instantly (no signature), or ❌ Reject."
    )
    delivery = _deliver_preview_photo(draft, preview_png, caption, parcel_id, send_tg=send_tg, state_dir=state_dir)
    return {**delivery, "draft": draft, "caption": caption}


def stage_local_glb_preview(
    *,
    glb_path_in: str | Path,
    parcel_id: str,
    title: str,
    description: str = "",
    scale: float = 1.0,
    yaw_deg: float = 0.0,
    offset: Optional[List[float]] = None,
    engine: str = "custom_local_glb",
    prompt: str = "",
    send_tg: bool = True,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Validate orientation & UVs of any exported binary .glb, render a REAL 3-view 3D preview
    from the actual .glb bytes (never a flat 2D image!), mint a single-use approval token,
    and optionally send the preview photo to Telegram with Approve / Instant / Reject buttons.
    """
    src_p = Path(glb_path_in)
    if not src_p.exists():
        return {"ok": False, "error": f"3D model file not found: {src_p}"}
    glb_bytes = src_p.read_bytes()
    if len(glb_bytes) < 20 or glb_bytes[:4] != b"glTF":
        return {"ok": False, "error": "File is not a valid binary glTF 2.0 (.glb) model."}
    if len(glb_bytes) > 4 * 1024 * 1024:
        return {"ok": False, "error": "3D model exceeded SPRAY.LAND 4MB cap."}

    orient_audit = inspect_glb_orientation(glb_bytes)
    if not orient_audit.get("ok", True):
        return {
            "ok": False,
            "orientation_error": True,
            "orientation_audit": orient_audit,
            "error": (
                "Blocked preview: 3D model texture appears upside down or mirrored — "
                + "; ".join(orient_audit.get("issues") or [])
            ),
        }

    item_title = sanitize_title(title, fallback="Custom 3D Model")
    item_desc = sanitize_description(
        description or f"Custom 3D artwork: {item_title}.",
        fallback="Custom 3D artwork crafted for AR display.",
    )
    anchor = offset or [0.0, 0.0, 0.0]
    draft_id = f"drf_{secrets.token_hex(5)}"
    glb_path = _previews_dir(state_dir) / f"{draft_id}.glb"
    preview_png = _previews_dir(state_dir) / f"{draft_id}.png"
    glb_path.write_bytes(glb_bytes)

    preview_engine = "software_specular"
    dims: List[float] = [1.0, 1.0, 1.0]
    tri_count = 0

    pbr = call_studio_render_preview(
        glb_bytes,
        title=item_title,
        source=f"Custom 3D ({engine})",
        parcel_id=parcel_id,
        scale=scale,
    )
    if pbr and pbr.get("ok") and pbr.get("preview_png_bytes"):
        preview_png.write_bytes(pbr["preview_png_bytes"])
        preview_engine = "threejs_pbr_webgl"
        if isinstance(pbr.get("dimensions_m"), list) and len(pbr["dimensions_m"]) == 3:
            dims = [float(x) for x in pbr["dimensions_m"]]
        tri_count = int(pbr.get("triangle_count") or 0)
    else:
        mesh = parse_glb_triangles(glb_bytes, scale=scale, rotation_y_deg=0.0)
        render_info = render_preview_png(
            mesh,
            preview_png,
            title=item_title,
            source_badge=f"Custom 3D ({engine})",
            parcel_id=parcel_id,
            scale=scale,
        )
        if isinstance(render_info.get("dimensions_m"), list) and len(render_info["dimensions_m"]) == 3:
            dims = [float(x) for x in render_info["dimensions_m"]]
        tris = mesh.get("triangles") if isinstance(mesh, dict) else None
        tri_count = int(len(tris)) if tris is not None else 0

    # Keep modelRotationY = 0.0 (radians) and store placement yaw in anchorOffset.yaw (degrees)
    # so SPRAY.LAND's 3D bounding box stays tight and matches the viewer HUD 1:1.
    anchor_obj: Dict[str, Any] = {
        "x": float(anchor[0]),
        "y": float(anchor[1]),
        "z": float(anchor[2]),
    }
    if abs(float(yaw_deg)) > 1e-4:
        anchor_obj = {
            "dx": float(anchor[0]),
            "dy": float(anchor[1]),
            "dz": float(anchor[2]),
            "yaw": round(float(yaw_deg), 3),
            "pitch": 0.0,
            "roll": 0.0,
            "scale": float(scale),
        }

    place_params = {
        "parcelId": parcel_id,
        "title": item_title,
        "description": item_desc,
        "modelFormat": "glb",
        "modelScale": float(scale),
        "modelRotationY": 0.0,
        "anchorOffset": anchor_obj,
        "localGlbSha256": hashlib.sha256(glb_bytes).hexdigest(),
    }
    tok = mint_token(
        "place_3d_model",
        parcel_id,
        place_params,
        ttl_s=PREVIEW_TOKEN_TTL_S,
        metadata={"draft_id": draft_id},
        state_dir=state_dir,
    )
    draft = {
        "draft_id": draft_id,
        "kind": "custom_glb",
        "status": "awaiting_approval",
        "created_at": int(time.time()),
        "parcel_id": parcel_id,
        "prompt": prompt or item_title,
        "style_hint": engine,
        "engine": engine,
        "preview_engine": preview_engine,
        "orientation_audit": orient_audit,
        "glb_path": str(glb_path),
        "preview_path": str(preview_png),
        "dimensions_m": dims,
        "triangle_count": tri_count,
        "size_bytes": len(glb_bytes),
        "place_params": place_params,
        "confirm_token": tok["token"],
    }
    _save_draft(draft, state_dir)

    desc_line = f"• {item_desc}\n" if item_desc else ""
    caption = (
        f"✨ 3D Preview Ready — {item_title}\n"
        + desc_line
        + f"• Size: {dims[0]:.2f}×{dims[1]:.2f}×{dims[2]:.2f}m\n"
        + "Tap ✅ Place as Me (confirm on SPRAY.LAND), ⚡ Place Instantly (no signature), or ❌ Reject."
    )
    delivery = _deliver_preview_photo(draft, preview_png, caption, parcel_id, send_tg=send_tg, state_dir=state_dir)
    return {**delivery, "draft": draft, "orientation_audit": orient_audit, "caption": caption}


def stage_textured_sign_preview(
    *,
    front_image: str | Path,
    parcel_id: str,
    title: str,
    description: str = "",
    back_image: Optional[str | Path] = None,
    double_sided: bool = False,
    width_m: Optional[float] = None,
    height_m: float = 4.2,
    thickness_m: float = 0.14,
    frame_material: str = "matte_teal",
    scale: float = 1.0,
    yaw_deg: float = 0.0,
    offset: Optional[List[float]] = None,
    send_tg: bool = True,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Build a guaranteed-upright framed textured 3D sign/billboard/poster .glb via
    `build_textured_sign_panel`, validate glTF UVs, and render a real 3-view 3D preview!
    """
    from spray_mesh_craft import build_textured_sign_panel, export_scene_grounded_glb

    scene = build_textured_sign_panel(
        front_image,
        back_img=back_image,
        width_m=width_m,
        height_m=height_m,
        thickness_m=thickness_m,
        double_sided=double_sided,
        frame_material=frame_material,
    )
    glb_bytes, _meta = export_scene_grounded_glb(scene, max_height_m=max(0.5, float(height_m)))
    tmp_glb = _previews_dir(state_dir) / f"sign_tmp_{secrets.token_hex(4)}.glb"
    tmp_glb.write_bytes(glb_bytes)
    try:
        return stage_local_glb_preview(
            glb_path_in=tmp_glb,
            parcel_id=parcel_id,
            title=title,
            description=description,
            scale=scale,
            yaw_deg=yaw_deg,
            offset=offset,
            engine="textured_sign_panel",
            prompt=f"Framed textured 3D sign: {title}",
            send_tg=send_tg,
            state_dir=state_dir,
        )
    finally:
        tmp_glb.unlink(missing_ok=True)


def is_pending_signature_response(data: Any) -> bool:
    """Accurately detect whether SPRAY.LAND queued a pending signature (vs executed immediately)."""
    if not isinstance(data, dict):
        return False
    raw_status = str(data.get("status") or "").strip().lower()
    req = data.get("request") if isinstance(data.get("request"), dict) else {}
    req_status = str(req.get("status") or "").strip().lower()
    if raw_status in ("executed_by_agent", "executed", "placed", "completed") or req_status in ("executed", "approved", "completed"):
        return False
    return bool(
        data.get("requiresMobileSignature")
        or data.get("requiresSignature")
        or raw_status in ("pending_mobile_signature", "pending_signature", "pending")
        or req_status == "pending"
    )


def build_preview_inline_rows(draft_id: str, parcel_id: str) -> List[List[Dict[str, str]]]:
    return [
        [
            {"text": "✅ Place as Me (Sign)", "callback_data": f"spl:approve3d:{draft_id}"},
            {"text": "⚡ Place Instantly", "callback_data": f"spl:approveag:{draft_id}"},
        ],
        [
            {"text": "❌ Reject", "callback_data": f"spl:reject3d:{draft_id}"},
            {"text": "🔗 Open Land", "url": parcel_web_url(parcel_id)},
        ],
    ]


def build_submitted_inline_rows(
    draft_id: str,
    parcel_id: str,
    *,
    requires_confirmation: bool,
) -> List[List[Dict[str, str]]]:
    link = parcel_web_url(parcel_id)
    if requires_confirmation:
        return [
            [
                {"text": "✍️ Confirm on SPRAY.LAND", "url": link},
                {"text": "🔄 Check If Live", "callback_data": f"spl:chk3d:{draft_id}"},
            ],
            [
                {"text": "⚡ Place Instantly Instead", "callback_data": f"spl:approveag:{draft_id}"},
                {"text": "🔁 Resubmit Fresh", "callback_data": f"spl:reapprove3d:{draft_id}"},
            ],
        ]
    return [
        [
            {"text": "🔗 View Live on SPRAY.LAND", "url": link},
            {"text": "🎮 Add Activity", "callback_data": f"spl:act:{parcel_id}"},
        ],
    ]


def _minutes_until_iso(iso_str: str) -> Optional[int]:
    if not iso_str:
        return None
    try:
        from datetime import datetime, timezone

        s = str(iso_str).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        rem = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(0, int(round(rem / 60.0)))
    except Exception:
        return None


def check_draft_live_status(
    draft_id: str,
    *,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Check SPRAY.LAND live to tell whether a submitted draft is live, still waiting for approval, or expired."""
    draft = load_draft(draft_id, state_dir)
    if not draft:
        return {"ok": False, "state": "missing", "error": "That 3D preview is no longer available."}
    parcel_id = str(draft.get("parcel_id") or "")
    title = str((draft.get("place_params") or {}).get("title") or "your 3D model")
    link = parcel_web_url(parcel_id)
    pr = draft.get("placement_result") if isinstance(draft.get("placement_result"), dict) else {}
    req = pr.get("request") if isinstance(pr.get("request"), dict) else {}
    req_id = str(req.get("id") or "").strip()

    # Check if already placed via direct agent execution
    if draft.get("status") == "placed" or str(pr.get("status") or "").lower() == "executed_by_agent":
        draft["status"] = "placed"
        _save_draft(draft, state_dir)
        return {
            "ok": True,
            "state": "live",
            "parcelId": parcel_id,
            "spraylandUrl": link,
            "requiresConfirmation": False,
            "card": f"✅ Live on Your Land: {title}\n🔗 View on Land: {link}",
        }

    # Check live pending signatures on owner account
    total_pending = 0
    matched_req: Optional[Dict[str, Any]] = None
    ps = call_mcp_tool("list_pending_signatures", {}, mode="owner", state_dir=state_dir, timeout=12.0)
    if ps.get("ok") and isinstance(ps.get("data"), dict):
        reqs = ps["data"].get("requests") or ps["data"].get("pending") or []
        total_pending = len(reqs)
        for r in reqs:
            if not isinstance(r, dict):
                continue
            rid = str(r.get("id") or r.get("requestId") or "").strip()
            if req_id and rid == req_id and str(r.get("status") or "pending").lower() == "pending":
                matched_req = r
                break

    if matched_req:
        mins = _minutes_until_iso(str(matched_req.get("expiresAt") or req.get("expiresAt") or ""))
        exp_txt = f" (about {mins} min left)" if mins is not None else ""
        q_note = (
            f"• Pending Queue: {total_pending} approval(s) waiting"
            + (" (you can tap Approve All once on SPRAY.LAND!)" if total_pending > 1 else "")
            + "\n"
        )
        card = (
            f"⏳ Already Submitted — Waiting for Your Approval\n"
            f"• Model: {title}{exp_txt}\n"
            + q_note
            + "• How to finish: Open SPRAY.LAND on your phone or signed-in browser, tap the Pairing / Approvals menu at the top, and approve it.\n"
            + "• Want it live right now without signing? Tap ⚡ Place Instantly Instead below.\n"
            + f"🔗 Open Land: {link}"
        )
        return {
            "ok": True,
            "state": "pending",
            "parcelId": parcel_id,
            "spraylandUrl": link,
            "minutesLeft": mins,
            "totalPending": total_pending,
            "requiresConfirmation": True,
            "card": card,
        }

    # Check if the sculpture actually went live on the land!
    gl = call_mcp_tool("get_land", {"parcelId": parcel_id}, mode="owner", state_dir=state_dir, timeout=12.0)
    if gl.get("ok") and isinstance(gl.get("data"), dict):
        scs = gl["data"].get("sculptures") or []
        want_low = title.strip().lower()
        for sc in scs:
            if isinstance(sc, dict) and str(sc.get("title") or "").strip().lower() == want_low:
                draft["status"] = "placed"
                _save_draft(draft, state_dir)
                return {
                    "ok": True,
                    "state": "live",
                    "parcelId": parcel_id,
                    "spraylandUrl": link,
                    "requiresConfirmation": False,
                    "card": f"✅ Confirmed Live on Your Land: {title}\n🔗 View on Land: {link}",
                }

    return {
        "ok": True,
        "state": "expired",
        "parcelId": parcel_id,
        "spraylandUrl": link,
        "totalPending": total_pending,
        "requiresConfirmation": False,
        "card": (
            f"⌛ Previous approval request for {title} expired or was cleared before signing.\n"
            "Tap 🔁 Resubmit Fresh to queue a new approval, or ⚡ Place Instantly to put it live right away."
        ),
    }


def _reissue_inline_token(draft: Dict[str, Any], state_dir: Optional[Path] = None) -> Tuple[bool, str]:
    if not is_human_inline_authorized():
        return (
            False,
            "Blocked: scripts cannot self-mint approval tokens. Stage your models with "
            "spray_batch.py or spray_models3d.py preview-glb so the user can Review Each or Approve All via Telegram buttons.",
        )
    parcel_id = draft["parcel_id"]
    place_params = dict(draft["place_params"])
    if draft.get("kind") == "custom_glb":
        glb_p = Path(draft.get("glb_path") or "")
        if not glb_p.exists():
            return False, "The saved 3D model preview expired — please generate a fresh preview."
        expected_sha = str(place_params.get("localGlbSha256") or "")
        actual_sha = hashlib.sha256(glb_p.read_bytes()).hexdigest()
        if not expected_sha or actual_sha != expected_sha:
            return False, "The saved 3D model preview changed — please generate a fresh preview."
    refreshed = mint_token(
        "place_3d_model",
        parcel_id,
        place_params,
        ttl_s=PREVIEW_TOKEN_TTL_S,
        metadata={"draft_id": draft["draft_id"], "refreshed_by_inline_button": True},
        state_dir=state_dir,
    )
    draft["confirm_token"] = refreshed["token"]
    _save_draft(draft, state_dir)
    return True, refreshed["token"]


def approve_and_place_draft(
    *,
    draft_id: str,
    confirm_token: str,
    mode: str = "agent",
    allow_inline_refresh: bool = False,
    force_resubmit: bool = False,
    state_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify & consume spl1_... approval token and place the previewed 3D model onto the Land."""
    human_btn = is_human_inline_authorized()
    tg_gated = is_telegram_preview_gated(state_dir)
    if (allow_inline_refresh or force_resubmit) and not human_btn:
        return {
            "ok": False,
            "error": (
                "Blocked: only a human tapping an inline Telegram button (Approve / Approve All / Resubmit Fresh) "
                "can refresh or force-resubmit 3D models. Stage models for user review via spray_batch.py or preview-glb instead."
            ),
        }

    draft = load_draft(draft_id, state_dir)
    if not draft:
        return {"ok": False, "error": "That 3D preview is no longer available. Please generate a fresh preview."}

    if tg_gated and draft.get("preview_delivered") is False:
        return {
            "ok": False,
            "error": (
                "Blocked: no 3D preview image has been delivered to Telegram for this draft yet. "
                "Run preview-glb / preview-sign / preview-catalog WITHOUT --no-tg (confirming telegram_sent=true) "
                "so the user can inspect the image BEFORE placing or being asked to place it."
            ),
        }

    if tg_gated and not human_btn:
        if not draft.get("preview_delivered"):
            return {
                "ok": False,
                "error": (
                    "Blocked: no verified Telegram preview photo receipt exists for this draft. "
                    "Send the preview photo WITHOUT --no-tg first and let the user review it before placement."
                ),
            }
        return {
            "ok": False,
            "error": (
                "Blocked: 3D models cannot be placed automatically from an agent script or shell command. "
                "STOP after sending the preview photo to Telegram and wait for the user to inspect the image "
                "and tap the inline Approve / Place button (or Review Each / Approve All for batches)."
            ),
        }

    if draft.get("batch_id") and not human_btn:
        return {
            "ok": False,
            "error": (
                "Blocked: batch-staged models require the user to tap Review Each or Approve All in Telegram "
                "before publishing to SPRAY.LAND."
            ),
        }

    cur_status = str(draft.get("status") or "")
    parcel_id = draft["parcel_id"]
    place_params = dict(draft["place_params"])
    link = parcel_web_url(parcel_id)
    title_lbl = str(place_params.get("title") or "your 3D model")

    if cur_status == "rejected":
        return {"ok": False, "error": "That preview was already discarded. Generate a fresh preview to place it."}

    if cur_status == "placed" and not force_resubmit:
        if allow_inline_refresh:
            return {
                "ok": True,
                "alreadyLive": True,
                "requiresConfirmation": False,
                "parcelId": parcel_id,
                "spraylandUrl": link,
                "card": f"✅ Already Live on Your Land: {title_lbl}\n🔗 View on Land: {link}",
            }
        return {"ok": False, "error": "This 3D model was already placed on your land."}

    if cur_status == "pending_confirmation":
        if not allow_inline_refresh and not force_resubmit:
            return {
                "ok": False,
                "error": "Already submitted — open SPRAY.LAND on your other device and confirm the pending approval.",
            }
        # If user tapped Place Instantly (agent mode) or Resubmit Fresh, skip blocking & submit right away!
        if not force_resubmit and mode != "agent":
            live_st = check_draft_live_status(draft_id, state_dir=state_dir)
            if live_st.get("state") == "live":
                return {**live_st, "alreadyLive": True}
            if live_st.get("state") == "pending":
                return {**live_st, "alreadyPending": True}
            # Otherwise expired/cleared on site -> fall through & auto-resubmit fresh!

    tok_to_use = confirm_token
    # Peek FIRST so a recoverable backend validation error never burns the approval token before placement succeeds!
    ok, reason, _meta = verify_and_consume(
        tok_to_use, "place_3d_model", parcel_id, place_params, state_dir=state_dir, peek_only=True
    )
    if not ok and (allow_inline_refresh or force_resubmit) and human_btn and (
        force_resubmit
        or not str(tok_to_use or "").strip()
        or cur_status == "pending_confirmation"
        or "expired" in reason.lower()
        or "not found" in reason.lower()
        or "already used" in reason.lower()
    ):
        re_ok, re_val = _reissue_inline_token(draft, state_dir=state_dir)
        if not re_ok:
            return {"ok": False, "error": re_val}
        tok_to_use = re_val
        ok, reason, _meta = verify_and_consume(
            tok_to_use, "place_3d_model", parcel_id, place_params, state_dir=state_dir, peek_only=True
        )
    if not ok:
        return {"ok": False, "error": "Approval expired — tap Approve again or generate a fresh preview."}

    mcp_args = {k: v for k, v in place_params.items() if k != "localGlbSha256"}
    if draft.get("kind") == "custom_glb":
        pe = str(draft.get("preview_engine") or "").strip().lower()
        if pe not in _REAL_3D_PREVIEW_ENGINES:
            return {
                "ok": False,
                "error": (
                    "Custom 3D models must be previewed from the real exported 3D model "
                    "(not a flat 2D image) before placing so orientation can be verified. "
                    "Please re-stage with spray_models3d.py preview-glb or preview-sign."
                ),
            }
        glb_p = Path(draft["glb_path"])
        if not glb_p.exists():
            return {"ok": False, "error": "The saved 3D model preview expired — please generate a fresh preview."}
        glb_raw = glb_p.read_bytes()
        audit = inspect_glb_orientation(glb_raw)
        if not audit.get("ok", True):
            return {
                "ok": False,
                "orientation_error": True,
                "orientation_audit": audit,
                "error": (
                    "Blocked placement: 3D model texture appears upside down or mirrored ("
                    + "; ".join(audit.get("issues") or [])
                    + "). Rebuild with preview-sign and verify the real 3D preview first."
                ),
            }
        mcp_args["modelBase64"] = base64.b64encode(glb_raw).decode("ascii")
        mcp_args["modelFormat"] = "glb"

    # Pre-flight sanitize AND auto-heal recoverable policy/bounds rejections (description <=240, title <=48, maxSafeScale, overlap)
    res = submit_mcp_with_self_heal(
        "load_3d_model_on_land",
        mcp_args,
        mode=mode,
        state_dir=state_dir,
        timeout=95.0,
        allow_duplicate=bool(force_resubmit and human_btn),
    )
    if not res.get("ok"):
        return res

    # Only consume token & update status AFTER SPRAY.LAND actually accepted the submission!
    verify_and_consume(tok_to_use, "place_3d_model", parcel_id, place_params, state_dir=state_dir, peek_only=False)
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    needs_confirm = is_pending_signature_response(data)

    draft["status"] = "pending_confirmation" if needs_confirm else "placed"
    draft["placed_at"] = int(time.time())
    draft["placement_mode"] = mode
    draft["placement_result"] = data
    if res.get("auto_adjustments"):
        draft["auto_adjustments"] = res["auto_adjustments"]
    _save_draft(draft, state_dir)

    sc_id = (
        data.get("sculptureId")
        or (data.get("sculpture") or {}).get("id")
        or (((data.get("request") or {}).get("result") or {}).get("sculpture") or {}).get("id")
        or ""
    )
    submitted_title = (res.get("submitted_args") or {}).get("title") or mcp_args["title"]
    adj_lines = ""
    if res.get("auto_adjustments"):
        adj_lines = "• Adjusted slightly to fit SPRAY.LAND limits.\n"

    if needs_confirm:
        card = (
            f"📲 Model Submitted — Confirm on Your Other Device!\n"
            f"• Model: {submitted_title}\n"
            + adj_lines
            + "• Action Needed: Open SPRAY.LAND on your phone or signed-in browser, tap the Pairing / Approvals menu at the top, and confirm the transaction (or tap Approve All).\n"
            + "• Prefer it placed right now with no signature? Tap ⚡ Place Instantly Instead below.\n"
            + f"🔗 Confirm on Land: {link}"
        )
    else:
        card = (
            f"✅ Placed Live on Your Land: {submitted_title}\n"
            + adj_lines
            + "• Your 3D model is already live — no extra confirmation needed!\n"
            + f"🔗 View Live on Land: {link}"
        )
    return {
        "ok": True,
        "parcelId": parcel_id,
        "sculptureId": sc_id,
        "requiresConfirmation": needs_confirm,
        "spraylandUrl": link,
        "data": data,
        "card": card,
    }


def reject_draft(draft_id: str, state_dir: Optional[Path] = None) -> Dict[str, Any]:
    draft = load_draft(draft_id, state_dir)
    if not draft:
        return {"ok": False, "error": "That preview is no longer available."}
    draft["status"] = "rejected"
    draft["rejected_at"] = int(time.time())
    _save_draft(draft, state_dir)
    return {"ok": True, "draft_id": draft_id, "card": "🗑️ Discarded this 3D preview — nothing was placed."}


def main() -> int:
    parser = argparse.ArgumentParser(description="SPRAY.LAND 3D Catalog, Custom Generator & Visual Preview Approval Gate")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_s = sub.add_parser("search", help="Search all 6 connected 3D model repositories (14.7k models)")
    p_s.add_argument("--query", required=True)
    p_s.add_argument("--source", default="all", choices=["all", "kenney", "quaternius", "nasa", "khronos", "pixels", "xeroemoji"])
    p_s.add_argument("--limit", type=int, default=8)
    p_s.add_argument("--card", action="store_true")

    p_r = sub.add_parser("repos", help="List the 6 connected 3D model repositories")
    p_r.add_argument("--card", action="store_true")

    p_pc = sub.add_parser("preview-catalog", help="Render visual preview of a repo 3D model before placement")
    p_pc.add_argument("--item", required=True, help="catalogItemId e.g. kenney:coaster/tree")
    p_pc.add_argument("--parcel", required=True)
    p_pc.add_argument("--title", default="")
    p_pc.add_argument("--desc", default="")
    p_pc.add_argument("--scale", type=float, default=1.0)
    p_pc.add_argument("--rot-y", type=float, default=0.0)
    p_pc.add_argument("--offset", default="0,0,0")
    p_pc.add_argument("--no-tg", action="store_true")

    p_gc = sub.add_parser("generate-custom", help="Generate a custom specific 3D .glb and render visual preview")
    p_gc.add_argument("--prompt", required=True)
    p_gc.add_argument("--parcel", required=True)
    p_gc.add_argument("--title", default="")
    p_gc.add_argument("--max-height", type=float, default=3.0)
    p_gc.add_argument("--style", default="")
    p_gc.add_argument("--scale", type=float, default=1.0)
    p_gc.add_argument("--rot-y", type=float, default=0.0)
    p_gc.add_argument("--offset", default="0,0,0")
    p_gc.add_argument("--offline", action="store_true")
    p_gc.add_argument("--no-tg", action="store_true")

    p_pg = sub.add_parser("preview-glb", help="Audit orientation & render real 3D preview of a local .glb file")
    p_pg.add_argument("--glb", required=True)
    p_pg.add_argument("--parcel", required=True)
    p_pg.add_argument("--title", required=True)
    p_pg.add_argument("--desc", default="")
    p_pg.add_argument("--scale", type=float, default=1.0)
    p_pg.add_argument("--yaw", type=float, default=0.0, help="Placement yaw in degrees (stored in anchorOffset.yaw)")
    p_pg.add_argument("--offset", default="0,0,0")
    p_pg.add_argument("--no-tg", action="store_true")

    p_ps = sub.add_parser("preview-sign", help="Build UV-safe upright framed textured 3D sign/poster .glb & render 3D preview")
    p_ps.add_argument("--front", required=True, help="Path to front poster/sign image (PNG/JPG)")
    p_ps.add_argument("--back", default="", help="Optional path to back poster/sign image")
    p_ps.add_argument("--double-sided", action="store_true")
    p_ps.add_argument("--parcel", required=True)
    p_ps.add_argument("--title", required=True)
    p_ps.add_argument("--desc", default="")
    p_ps.add_argument("--width", type=float, default=0.0, help="Width in meters (0 = match image aspect ratio)")
    p_ps.add_argument("--height", type=float, default=4.2, help="Height in meters")
    p_ps.add_argument("--thickness", type=float, default=0.14)
    p_ps.add_argument("--frame", default="matte_teal")
    p_ps.add_argument("--scale", type=float, default=1.0)
    p_ps.add_argument("--yaw", type=float, default=0.0, help="Placement yaw in degrees (stored in anchorOffset.yaw)")
    p_ps.add_argument("--offset", default="0,0,0")
    p_ps.add_argument("--no-tg", action="store_true")

    p_ap = sub.add_parser("approve-place", help="Approve previewed draft with spl1_... token and place on Land")
    p_ap.add_argument("--draft", required=True)
    p_ap.add_argument("--confirm", required=True)
    p_ap.add_argument("--mode", default="agent", choices=["agent", "owner", "hybrid"])
    p_ap.add_argument("--card", action="store_true")

    p_rj = sub.add_parser("reject", help="Reject & discard a pending preview draft")
    p_rj.add_argument("--draft", required=True)

    p_ls = sub.add_parser("pending", help="List pending preview drafts awaiting approval")
    p_ls.add_argument("--card", action="store_true")

    sub.add_parser("studio-health", help="Check Local GPU 3D Studio Tailscale reachability")

    args = parser.parse_args()
    if args.cmd == "search":
        res = search_catalog(args.query, source=args.source, limit=args.limit)
        print(format_search_card(res) if args.card else json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2

    if args.cmd == "repos":
        if args.card:
            lines = ["📦 6 Connected SPRAY.LAND 3D Model Repos (14,793+ GLBs):"]
            for sid, name, repo in CONNECTED_REPOS:
                lines.append(f"• {sid}: {name} — https://github.com/{repo}")
            lines.append("\nPlus ✨ Custom 3D Generator for anything specific you describe!")
            print("\n".join(lines))
        else:
            print(json.dumps({"ok": True, "repos": [{"id": s, "name": n, "repo": r} for s, n, r in CONNECTED_REPOS]}, indent=2))
        return 0

    def _dump_cli(payload: Dict[str, Any]) -> None:
        out = _sanitize_cli_output(payload) if is_telegram_preview_gated(None) else payload
        print(json.dumps(out, indent=2))

    if args.cmd == "preview-catalog":
        off = [float(x) for x in args.offset.split(",")[:3]]
        res = stage_catalog_preview(
            catalog_item_id=args.item,
            parcel_id=args.parcel,
            title=args.title,
            description=args.desc,
            scale=args.scale,
            rotation_y=args.rot_y,
            offset=off,
            send_tg=not args.no_tg,
        )
        _dump_cli(res)
        return 0 if res.get("ok") else 2

    if args.cmd == "generate-custom":
        off = [float(x) for x in args.offset.split(",")[:3]]
        res = stage_custom_generated_preview(
            prompt=args.prompt,
            parcel_id=args.parcel,
            title=args.title,
            max_height_m=args.max_height,
            style_hint=args.style,
            scale=args.scale,
            rotation_y=args.rot_y,
            offset=off,
            offline=args.offline,
            send_tg=not args.no_tg,
        )
        _dump_cli(res)
        return 0 if res.get("ok") else 2

    if args.cmd == "preview-glb":
        off = [float(x) for x in args.offset.split(",")[:3]]
        res = stage_local_glb_preview(
            glb_path_in=args.glb,
            parcel_id=args.parcel,
            title=args.title,
            description=args.desc,
            scale=args.scale,
            yaw_deg=args.yaw,
            offset=off,
            send_tg=not args.no_tg,
        )
        _dump_cli(res)
        return 0 if res.get("ok") else 2

    if args.cmd == "preview-sign":
        off = [float(x) for x in args.offset.split(",")[:3]]
        res = stage_textured_sign_preview(
            front_image=args.front,
            back_image=(args.back or None),
            double_sided=bool(args.double_sided),
            parcel_id=args.parcel,
            title=args.title,
            description=args.desc,
            width_m=(args.width if args.width > 0 else None),
            height_m=args.height,
            thickness_m=args.thickness,
            frame_material=args.frame,
            scale=args.scale,
            yaw_deg=args.yaw,
            offset=off,
            send_tg=not args.no_tg,
        )
        _dump_cli(res)
        return 0 if res.get("ok") else 2

    if args.cmd == "approve-place":
        res = approve_and_place_draft(draft_id=args.draft, confirm_token=args.confirm, mode=args.mode)
        print(res["card"] if (args.card and res.get("card")) else json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2

    if args.cmd == "reject":
        res = reject_draft(args.draft)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2

    if args.cmd == "studio-health":
        res = check_studio_health(timeout=3.0)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 2

    if args.cmd == "pending":
        drafts = list_pending_drafts()
        if args.card:
            if not drafts:
                print("🖼️ No pending 3D model previews right now.")
            else:
                lines = [f"🖼️ Pending 3D Previews Awaiting Approval ({len(drafts)}):"]
                for d in drafts[:6]:
                    sent_tag = "✅ preview sent" if d.get("preview_delivered") else "⏳ preview not sent"
                    lines.append(f"• {d['place_params']['title']} ({sent_tag})")
                lines.append("\nTap the inline Approve or Reject button directly under each preview photo.")
                print("\n".join(lines))
        else:
            _dump_cli({"ok": True, "pending": drafts})
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
