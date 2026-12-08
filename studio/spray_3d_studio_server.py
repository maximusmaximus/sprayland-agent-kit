#!/usr/bin/env python3
"""
spray_3d_studio_server.py — Local GPU 3D Studio HTTP Service (Optional, Private-Mesh Ready).

Runs on an optional local CUDA GPU host (default http://127.0.0.1:8866)
to power studio-grade 3D generation & photorealistic Three.js WebGL PBR previews for
@your_sprayland_bot on Raspberry Pi and locally:
  - Engine A (precision_mesh_craft): True .ttf bevelled 3D typography, 360° circular text rings,
    chrome/brushed-steel/24k-gold PBR, and embossed double-sided relief coins (Venice art).
  - Engine B (hunyuan3d_2mini_gpu): Local GPU Image-to-3D sculpting for arbitrary
    organic statues, landmarks, characters, props, and architecture.
  - Engine C (composite_gpu_plus_typography): GPU-sculpted central hero + precision bevelled
    3D metallic text ring combined into one grounded .glb.
  - Preview Engine (threejs_pbr_preview): Headless Chrome + Three.js GLTFLoader +
    RoomEnvironment PMREM + ACESFilmic lighting matching https://spray.land 1:1.

Security:
  - Every /api/* endpoint strictly requires `Authorization: Bearer <SPRAYLAND_STUDIO_TOKEN>`.
  - Windows firewall restricts TCP/8866 to Tailscale CGNAT (100.64.0.0/10) + localhost.
"""

from __future__ import annotations

import base64
import hmac
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

import trimesh
import uvicorn
from fastapi import FastAPI, Header, HTTPException
from PIL import Image
from pydantic import BaseModel, Field

STUDIO_DIR = Path(__file__).resolve().parent
REPO_ROOT = STUDIO_DIR.parent
BIN_DIR = REPO_ROOT / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from spray_mesh_craft import (  # noqa: E402
    build_bevelled_text_ring,
    craft_precision_glb,
    export_scene_grounded_glb,
    make_pbr_material,
    parse_typography_and_coin_intent,
)
from spray_notify import load_profile_env  # noqa: E402
from gpu_image_to_3d import (  # noqa: E402
    generate_gpu_sculpture_glb,
    generate_gpu_sculpture_mesh,
    gpu_status,
)

RENDER_MJS = STUDIO_DIR / "render_pbr_preview.mjs"
_GEN_LOCK = threading.Lock()


def _resolve_studio_token() -> str:
    env = load_profile_env()
    return (env.get("SPRAYLAND_STUDIO_TOKEN") or os.environ.get("SPRAYLAND_STUDIO_TOKEN") or "").strip()


def _verify_auth(authorization: Optional[str]) -> None:
    expected = _resolve_studio_token()
    if not expected:
        raise HTTPException(status_code=503, detail="SPRAYLAND_STUDIO_TOKEN is not configured on Studio host.")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token.")
    got = authorization[len("Bearer ") :].strip()
    if not hmac.compare_digest(got, expected):
        raise HTTPException(status_code=403, detail="Invalid Studio Bearer token.")


def render_threejs_pbr_png(
    glb_bytes: bytes,
    *,
    title: str = "3D Model Preview",
    source: str = "Local GPU 3D Studio Studio",
    parcel_id: str = "",
    scale: float = 1.0,
) -> Dict[str, Any]:
    """Render photorealistic 3-view Three.js WebGL PBR PNG via headless Chrome."""
    with tempfile.TemporaryDirectory(prefix="spray_studio_") as td:
        td_p = Path(td)
        glb_p = td_p / "model.glb"
        png_p = td_p / "preview.png"
        glb_p.write_bytes(glb_bytes)

        cmd = [
            "node",
            str(RENDER_MJS),
            "--glb",
            str(glb_p),
            "--out",
            str(png_p),
            "--title",
            title[:56],
            "--source",
            source[:64],
            "--parcel",
            parcel_id[:40],
            "--scale",
            f"{scale:g}",
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=45, cwd=str(REPO_ROOT))
        if r.returncode != 0 or not png_p.exists():
            raise RuntimeError(f"Three.js PBR preview failed: {(r.stderr or r.stdout)[:260]}")
        info = {}
        try:
            info = json.loads(r.stdout.strip().splitlines()[-1] if r.stdout.strip().startswith("{") is False else r.stdout)
        except Exception:
            try:
                idx = r.stdout.rfind("{")
                if idx != -1:
                    info = json.loads(r.stdout[idx:])
            except Exception:
                info = {}
        return {
            "ok": True,
            "preview_png_bytes": png_p.read_bytes(),
            "dimensions_m": info.get("dimensions_m"),
            "triangle_count": info.get("triangle_count"),
        }


def _needs_organic_centerpiece_with_text(prompt: str, intent: Dict[str, Any]) -> bool:
    """Detect composite prompts requesting BOTH 3D text/ring AND a non-coin organic centerpiece."""
    if not intent.get("has_text") or intent.get("has_coin") or intent.get("has_obelisk") or intent.get("has_sign"):
        return False
    low = (prompt or "").lower()
    organic_cues = (
        "statue", "sculpture", "dragon", "shiba", "dog ", "cat ", "robot", "astronaut",
        "trophy", "fountain", "monument", "figure", "creature", "mascot", "phoenix",
        "rocket", "skull", "bust", "animal", "tower", "tree", "crystal", "diamond",
    )
    return any(k in low for k in organic_cues)


def _strip_text_clauses_for_centerpiece(prompt: str) -> str:
    cleaned = re.sub(r"(?:3d\s+)?(?:extruded\s+)?text(?:\s+ring)?\s+(?:reading|saying)\s+['\"][^'\"]+['\"]", "", prompt, flags=re.I)
    cleaned = re.sub(r"['\"][^'\"]{2,90}['\"]", "", cleaned)
    return (cleaned.strip(" ,.;:-") or prompt)[:240]


class GenerateRequest(BaseModel):
    prompt: str = Field(..., min_length=3, max_length=1200)
    max_height_m: float = Field(default=2.8, ge=0.4, le=40.0)
    facing_deg: float = Field(default=0.0, ge=-360.0, le=360.0)
    style_hint: str = Field(default="", max_length=240)
    parcel_id: str = Field(default="", max_length=64)
    title: str = Field(default="", max_length=80)
    scale: float = Field(default=1.0, ge=0.05, le=40.0)
    engine_override: str = Field(default="", max_length=40)
    concept_img_base64: str = Field(default="")


class RenderPreviewRequest(BaseModel):
    glb_base64: str = Field(..., min_length=20)
    title: str = Field(default="3D Model Preview", max_length=80)
    source: str = Field(default="SPRAY.LAND Catalog", max_length=80)
    parcel_id: str = Field(default="", max_length=64)
    scale: float = Field(default=1.0, ge=0.05, le=40.0)


app = FastAPI(title="SPRAY.LAND Local GPU 3D Studio", version="1.0.0")


@app.get("/health")
def health() -> Dict[str, Any]:
    return {
        "ok": True,
        "service": "sprayland-3d-studio",
        "version": "1.0.0",
        "timestamp": int(time.time()),
        "gpu": gpu_status(),
        "engines": [
            "precision_mesh_craft",
            "hunyuan3d_2mini_gpu",
            "composite_gpu_plus_typography",
            "threejs_pbr_preview",
        ],
        "render_script_ready": RENDER_MJS.exists(),
    }


@app.post("/api/render-preview")
def api_render_preview(req: RenderPreviewRequest, authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _verify_auth(authorization)
    try:
        glb_bytes = base64.b64decode(req.glb_base64)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid glb_base64: {e}")
    if len(glb_bytes) < 20 or glb_bytes[:4] != b"glTF":
        raise HTTPException(status_code=400, detail="Payload is not a valid binary .glb file.")
    try:
        res = render_threejs_pbr_png(
            glb_bytes,
            title=req.title,
            source=req.source,
            parcel_id=req.parcel_id,
            scale=req.scale,
        )
        return {
            "ok": True,
            "preview_png_base64": base64.b64encode(res["preview_png_bytes"]).decode("ascii"),
            "dimensions_m": res.get("dimensions_m"),
            "triangle_count": res.get("triangle_count"),
            "preview_engine": "threejs_pbr_webgl",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/generate")
def api_generate(req: GenerateRequest, authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _verify_auth(authorization)
    t0 = time.time()
    intent = parse_typography_and_coin_intent(req.prompt)
    override = (req.engine_override or "").strip().lower()
    supplied_concept_img: Optional[Image.Image] = None
    if req.concept_img_base64:
        try:
            supplied_concept_img = Image.open(io.BytesIO(base64.b64decode(req.concept_img_base64))).convert("RGBA")
        except Exception:
            supplied_concept_img = None

    with _GEN_LOCK:
        try:
            if override == "precision" or (
                not override and intent["is_precision_craft"] and not _needs_organic_centerpiece_with_text(req.prompt, intent)
            ):
                glb_bytes, meta = craft_precision_glb(
                    req.prompt,
                    max_height_m=req.max_height_m,
                    facing_deg=req.facing_deg,
                    use_venice_art=True,
                )
            elif override == "composite" or (not override and _needs_organic_centerpiece_with_text(req.prompt, intent)):
                # Engine C: Local GPU sculpted centerpiece + precision bevelled 3D metallic text ring!
                center_prompt = _strip_text_clauses_for_centerpiece(req.prompt)
                hero_mesh, _hero_info = generate_gpu_sculpture_mesh(
                    center_prompt,
                    max_height_m=min(2.0, req.max_height_m * 0.72),
                    style_hint=req.style_hint,
                    facing_deg=req.facing_deg,
                    concept_img=supplied_concept_img,
                )
                combined = trimesh.Scene()
                hero_mesh.apply_translation([0.0, 0.12, 0.0])
                combined.add_geometry(hero_mesh, geom_name="gpu_centerpiece", node_name="gpu_centerpiece")

                h_dims = hero_mesh.bounds[1] - hero_mesh.bounds[0]
                ring_r = max(1.22, float(max(h_dims[0], h_dims[2])) * 0.65 + 0.35)
                center_y = float(hero_mesh.bounds[0][1] + h_dims[1] * 0.45)

                text_scene = build_bevelled_text_ring(
                    intent["text"],
                    font_hint=intent["font_hint"],
                    ring_radius=ring_r,
                    letter_height=0.22 if len(intent["text"]) > 18 else 0.28,
                    depth=0.085,
                    bevel=0.014,
                    y_center=center_y,
                    materials_cycle=intent["metals"],
                    ring_mode=True,
                    facing_deg=req.facing_deg,
                    tilt_x_deg=15.0,
                )
                for nm, gm in text_scene.geometry.items():
                    uid = f"ring_{nm}"
                    combined.add_geometry(gm, geom_name=uid, node_name=uid)

                glb_bytes, meta = export_scene_grounded_glb(combined, max_height_m=req.max_height_m)
                meta["title"] = (req.title or intent["text"] or req.prompt)[:48]
                meta["engine"] = "composite_gpu_plus_typography"
            else:
                # Engine B: Local GPU Hunyuan3D-2mini generative sculpture + PyMeshLab quality polish
                glb_bytes, meta = generate_gpu_sculpture_glb(
                    req.prompt,
                    max_height_m=req.max_height_m,
                    style_hint=req.style_hint,
                    facing_deg=req.facing_deg,
                    concept_img=supplied_concept_img,
                )

            item_title = (req.title or meta.get("title") or req.prompt[:48]).strip()
            engine_name = str(meta.get("engine") or "studio_gpu")
            pbr = render_threejs_pbr_png(
                glb_bytes,
                title=item_title,
                source=f"{engine_name} (Local GPU)",
                parcel_id=req.parcel_id,
                scale=req.scale,
            )

            return {
                "ok": True,
                "engine": engine_name,
                "preview_engine": "threejs_pbr_webgl",
                "title": item_title,
                "dimensions_m": pbr.get("dimensions_m") or meta.get("dimensions_m"),
                "triangle_count": pbr.get("triangle_count") or meta.get("triangle_count"),
                "size_bytes": len(glb_bytes),
                "within_limits": bool(meta.get("within_limits", True)),
                "elapsed_sec": round(time.time() - t0, 1),
                "glb_base64": base64.b64encode(glb_bytes).decode("ascii"),
                "preview_png_base64": base64.b64encode(pbr["preview_png_bytes"]).decode("ascii"),
            }
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"3D Studio generation failed: {e}")


def main() -> int:
    host = os.environ.get("SPRAYLAND_STUDIO_HOST", "0.0.0.0")
    port = int(os.environ.get("SPRAYLAND_STUDIO_PORT", "8866"))
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
