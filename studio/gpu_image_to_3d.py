#!/usr/bin/env python3
"""
gpu_image_to_3d.py — Local GPU Generative Image-to-3D Mesh Pipeline (Hunyuan3D-2mini).

Flow:
1. Generates a clean orthographic studio concept image on a neutral background via Venice
   (`flux-3-image` / `z-image-turbo`) on the existing M-tier key.
2. Strips background cleanly with `rembg`.
3. Reconstructs a detailed watertight 3D mesh locally on your local CUDA GPU
   via `tencent/Hunyuan3D-2mini` (`hy3dgen.shapegen.Hunyuan3DDiTFlowMatchingPipeline`).
4. Projects studio colors from the concept image onto the 3D surface + assigns prompt-aware
   metallic/roughness PBR properties.
5. Auto-decimates with `fast_simplification` to stay well inside SPRAY.LAND limits
   (<= 4 MB, <= 150,000 tris), grounds at Y=0, and exports binary `.glb`.
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
import trimesh
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = REPO_ROOT / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

STUDIO_HOME = Path(os.environ.get("SPRAYLAND_STUDIO_HOME", str(Path.home() / ".sprayland-studio"))).expanduser()
HY3D_DIR = Path(os.environ.get("SPRAYLAND_HY3D_DIR", str(STUDIO_HOME / "Hunyuan3D-2"))).expanduser()
if HY3D_DIR.exists() and str(HY3D_DIR) not in sys.path:
    sys.path.insert(0, str(HY3D_DIR))

# Cache HF & Image-to-3D model weights under configurable SPRAYLAND_STUDIO_HOME
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HY3DGEN_MODELS", str(STUDIO_HOME / "hy3d_models"))
os.environ.setdefault("HF_HOME", str(STUDIO_HOME / "hf_cache"))
os.environ.setdefault("TORCH_HOME", str(STUDIO_HOME / "torch_cache"))
os.environ.setdefault("U2NET_HOME", str(STUDIO_HOME / "u2net_cache"))

from spray_mesh_craft import generate_venice_concept_image  # noqa: E402

_PIPE_LOCK = threading.Lock()
_CACHED_PIPE: Any = None
_MODEL_REPO = os.environ.get("SPRAYLAND_HY3D_MODEL", "tencent/Hunyuan3D-2mini")
_MODEL_SUBFOLDER = os.environ.get("SPRAYLAND_HY3D_SUBFOLDER", "hunyuan3d-dit-v2-mini")


def gpu_status() -> Dict[str, Any]:
    try:
        import torch

        if not torch.cuda.is_available():
            return {"cuda": False, "device": "cpu", "vram_total_mb": 0, "vram_free_mb": 0}
        free_b, total_b = torch.cuda.mem_get_info(0)
        return {
            "cuda": True,
            "device": torch.cuda.get_device_name(0),
            "vram_total_mb": int(total_b // (1024 * 1024)),
            "vram_free_mb": int(free_b // (1024 * 1024)),
            "model_loaded": _CACHED_PIPE is not None,
            "hy3d_available": HY3D_DIR.exists(),
        }
    except Exception as e:
        return {"cuda": False, "error": str(e)}


def _get_shapegen_pipeline() -> Any:
    global _CACHED_PIPE
    with _PIPE_LOCK:
        if _CACHED_PIPE is not None:
            return _CACHED_PIPE
        import torch
        from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline

        device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = torch.float16 if device == "cuda" else torch.float32
        pipe = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(
            _MODEL_REPO,
            subfolder=_MODEL_SUBFOLDER,
            use_safetensors=True,
            device=device,
            dtype=dtype,
        )
        _CACHED_PIPE = pipe
        return _CACHED_PIPE


def remove_background_clean(img: Image.Image) -> Image.Image:
    """Strip studio backdrop cleanly into a tight centered RGBA cutout."""
    from rembg import remove

    rgba = remove(img.convert("RGBA"))
    if not isinstance(rgba, Image.Image):
        rgba = Image.fromarray(rgba)
    rgba = rgba.convert("RGBA")
    alpha = np.asarray(rgba)[:, :, 3]
    ys, xs = np.where(alpha > 20)
    if len(xs) > 100 and len(ys) > 100:
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        crop = rgba.crop((x0, y0, x1 + 1, y1 + 1))
        side = max(crop.width, crop.height)
        pad = int(side * 0.14)
        canvas = Image.new("RGBA", (side + 2 * pad, side + 2 * pad), (0, 0, 0, 0))
        canvas.paste(crop, ((canvas.width - crop.width) // 2, (canvas.height - crop.height) // 2), crop)
        return canvas.resize((518, 518), Image.Resampling.LANCZOS)
    return rgba.resize((518, 518), Image.Resampling.LANCZOS)


def _prompt_pbr_hints(prompt: str) -> Tuple[float, float, Optional[list]]:
    low = (prompt or "").lower()
    if any(k in low for k in ("chrome", "mirror", "polished silver", "liquid metal")):
        return 0.96, 0.12, None
    if any(k in low for k in ("gold", "brass", "bronze", "copper", "metallic", "steel", "titanium")):
        return 0.88, 0.22, None
    if any(k in low for k in ("neon", "glow", "cyber", "hologram", "led", "laser")):
        return 0.25, 0.30, [0.12, 0.22, 0.24]
    if any(k in low for k in ("ceramic", "porcelain", "glossy", "lacquer", "glass", "crystal")):
        return 0.12, 0.18, None
    return 0.20, 0.48, None


def _project_concept_colors_onto_mesh(mesh: trimesh.Trimesh, rgba_cutout: Image.Image, prompt: str) -> trimesh.Trimesh:
    """
    Project crisp orthographic studio colors from the RGBA concept cutout onto mesh vertices,
    filling any edge-silhouette pixels safely from nearest opaque foreground color so zero
    black/transparent halos appear on the 3D sculpture.
    """
    im = rgba_cutout.convert("RGBA").resize((512, 512), Image.Resampling.LANCZOS)
    arr = np.asarray(im, dtype=np.uint8)
    rgb = arr[:, :, :3]
    alpha = arr[:, :, 3]

    # Compute foreground bounding box in normalized image coordinates
    ys, xs = np.where(alpha > 32)
    if len(xs) < 64:
        return mesh
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    crop_rgb = rgb[y0 : y1 + 1, x0 : x1 + 1]
    crop_a = alpha[y0 : y1 + 1, x0 : x1 + 1]
    ch, cw = crop_a.shape

    # Fill transparent margins with nearest foreground color using Euclidean distance transform
    from scipy.ndimage import distance_transform_edt

    fg_mask = crop_a > 40
    if not fg_mask.all() and fg_mask.any():
        _, indices = distance_transform_edt(~fg_mask, return_indices=True)
        filled_rgb = crop_rgb[indices[0], indices[1]]
    else:
        filled_rgb = crop_rgb

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    vmin = verts.min(axis=0)
    vmax = verts.max(axis=0)
    vspan = np.maximum(vmax - vmin, 1e-5)

    # Map X -> image U (0..cw-1), Y -> image V (inverted: top=0, bottom=ch-1)
    u = np.clip((verts[:, 0] - vmin[0]) / vspan[0], 0.0, 1.0)
    v = np.clip(1.0 - (verts[:, 1] - vmin[1]) / vspan[1], 0.0, 1.0)
    ix = np.clip(np.round(u * (cw - 1)).astype(np.int64), 0, cw - 1)
    iy = np.clip(np.round(v * (ch - 1)).astype(np.int64), 0, ch - 1)

    vcols = np.empty((len(verts), 4), dtype=np.uint8)
    proj_rgb = filled_rgb[iy, ix].astype(np.float32)

    # Prevent front-face details (eyes/nose) from projecting onto the rear side of the sculpture!
    vnorms = np.asarray(mesh.vertex_normals, dtype=np.float32)
    median_body = np.median(crop_rgb[fg_mask], axis=0).astype(np.float32) if fg_mask.any() else np.array([210, 185, 130], dtype=np.float32)
    back_blend = np.clip((-vnorms[:, 2] - 0.05) / 0.45, 0.0, 0.88)[:, None]
    final_rgb = proj_rgb * (1.0 - back_blend) + median_body[None, :] * back_blend

    vcols[:, :3] = np.clip(final_rgb, 0, 255).astype(np.uint8)
    vcols[:, 3] = 255

    metallic, roughness, emissive = _prompt_pbr_hints(prompt)
    mesh.visual = trimesh.visual.ColorVisuals(mesh=mesh, vertex_colors=vcols)
    # Attach PBR material hints via trimesh SimpleMaterial -> PBRMaterial conversion if exporting scene
    mesh.metadata["pbr_hints"] = {"metallic": metallic, "roughness": roughness, "emissive": emissive}
    return mesh


def _decimate_mesh(mesh: trimesh.Trimesh, target_tris: int = 55000) -> trimesh.Trimesh:
    """
    Blender-grade studio mesh polish pass via PyMeshLab (with fast_simplification fallback):
    1. Remove duplicate faces & unreferenced vertices
    2. Repair non-manifold edges & isolated tiny floaters
    3. Taubin surface smoothing (eliminates voxel/marching-cubes stair-stepping without shrinking detail)
    4. Silhouette-preserving Quadric Edge Collapse decimation <= target_tris
    """
    try:
        import pymeshlab

        ms = pymeshlab.MeshSet()
        ms.add_mesh(
            pymeshlab.Mesh(
                np.asarray(mesh.vertices, dtype=np.float64),
                np.asarray(mesh.faces, dtype=np.int32),
            )
        )
        ms.meshing_remove_duplicate_faces()
        ms.meshing_remove_unreferenced_vertices()
        try:
            ms.meshing_repair_non_manifold_edges()
        except Exception:
            pass
        try:
            ms.meshing_remove_connected_component_by_diameter(mincomponentdiag=pymeshlab.PercentageValue(6.0))
        except Exception:
            pass
        try:
            ms.apply_coord_taubin_smoothing(lambda_=0.45, mu=-0.48, stepsmoothnum=4)
        except Exception:
            pass
        if ms.current_mesh().face_number() > target_tris:
            ms.meshing_decimation_quadric_edge_collapse(
                targetfacenum=int(target_tris),
                preservenormal=True,
                preservetopology=True,
            )
        cur = ms.current_mesh()
        v_out = np.asarray(cur.vertex_matrix(), dtype=np.float64)
        f_out = np.asarray(cur.face_matrix(), dtype=np.int64)
        if len(f_out) > 100:
            out = trimesh.Trimesh(vertices=v_out, faces=f_out, process=True)
            out.fix_normals()
            return out
    except Exception:
        pass

    if len(mesh.faces) <= target_tris:
        return mesh
    try:
        import fast_simplification

        ratio = max(0.05, min(0.95, 1.0 - (float(target_tris) / float(len(mesh.faces)))))
        v_out, f_out = fast_simplification.simplify(
            np.asarray(mesh.vertices, dtype=np.float32),
            np.asarray(mesh.faces, dtype=np.int32),
            target_reduction=ratio,
        )
        if len(f_out) > 100:
            out = trimesh.Trimesh(vertices=v_out, faces=f_out, process=True)
            out.fix_normals()
            return out
    except Exception:
        pass
    return mesh


def generate_gpu_sculpture_mesh(
    prompt: str,
    *,
    max_height_m: float = 2.6,
    style_hint: str = "",
    facing_deg: float = 0.0,
    steps: int = 28,
    octree_resolution: int = 256,
    target_tris: int = 52000,
    concept_img: Optional[Image.Image] = None,
) -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
    """
    Generate a clean grounded, colored, decimated trimesh.Trimesh for any custom 3D prompt
    using Venice concept art + local Local GPU Hunyuan3D-2mini.
    """
    t0 = time.time()
    if concept_img is None:
        studio_prompt = (
            f"Single isolated 3D sculpture of {prompt.strip()}"
            + (f", style: {style_hint.strip()}" if style_hint else "")
            + ", centered front-facing orthographic studio product photograph, crisp sculptural details, "
              "solid pure white seamless background, soft even studio lighting, full object visible with zero cropping, no text overlay"
        )
        concept_img = generate_venice_concept_image(studio_prompt, width=1024, height=1024, model="flux-3-image")
        if concept_img is None:
            raise RuntimeError("Venice concept image generation failed; cannot run Image-to-3D.")

    t_img = time.time()
    cutout = remove_background_clean(concept_img)

    import torch

    pipe = _get_shapegen_pipeline()
    generator = torch.Generator(device="cuda" if torch.cuda.is_available() else "cpu").manual_seed(
        int(time.time()) % 100000
    )
    with torch.inference_mode():
        result = pipe(
            image=cutout,
            num_inference_steps=int(steps),
            octree_resolution=int(octree_resolution),
            generator=generator,
            output_type="trimesh",
        )
    raw_mesh = result[0] if isinstance(result, (list, tuple)) else result
    if isinstance(raw_mesh, trimesh.Scene):
        raw_mesh = raw_mesh.dump(concatenate=True)
    if not isinstance(raw_mesh, trimesh.Trimesh) or len(raw_mesh.faces) < 10:
        raise RuntimeError("Hunyuan3D-2mini produced an empty mesh.")

    # Hunyuan3D-2 outputs Y-up meshes facing +Z or +X; orient cleanly & apply facing_deg
    mesh = _decimate_mesh(raw_mesh, target_tris=target_tris)
    mesh.fix_normals()

    # Ground at Y=0, center X/Z=0, scale cleanly to max_height_m
    bmin, bmax = mesh.bounds[0], mesh.bounds[1]
    dims = bmax - bmin
    h_cur = max(float(dims[1]), 1e-4)
    scale = float(max_height_m) / h_cur
    cx = (bmin[0] + bmax[0]) * 0.5
    cz = (bmin[2] + bmax[2]) * 0.5
    mesh.apply_translation([-cx, -bmin[1], -cz])
    mesh.apply_scale(scale)

    # Project concept image colors BEFORE final yaw rotation so front projection aligns with concept image!
    mesh = _project_concept_colors_onto_mesh(mesh, cutout, prompt)

    if abs(facing_deg) > 1e-3:
        mesh.apply_transform(trimesh.transformations.rotation_matrix(math.radians(facing_deg), [0, 1, 0]))

    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    gc.collect()

    final_dims = [round(float(x), 3) for x in (mesh.bounds[1] - mesh.bounds[0])]
    info = {
        "engine": "hunyuan3d_2mini_gpu",
        "triangle_count": int(len(mesh.faces)),
        "dimensions_m": final_dims,
        "concept_sec": round(t_img - t0, 1),
        "total_sec": round(time.time() - t0, 1),
    }
    return mesh, info


def generate_gpu_sculpture_glb(
    prompt: str,
    *,
    max_height_m: float = 2.6,
    style_hint: str = "",
    facing_deg: float = 0.0,
    steps: int = 28,
    octree_resolution: int = 256,
    concept_img: Optional[Image.Image] = None,
) -> Tuple[bytes, Dict[str, Any]]:
    mesh, info = generate_gpu_sculpture_mesh(
        prompt,
        max_height_m=max_height_m,
        style_hint=style_hint,
        facing_deg=facing_deg,
        steps=steps,
        octree_resolution=octree_resolution,
        concept_img=concept_img,
    )
    scene = trimesh.Scene()
    scene.add_geometry(mesh, geom_name="gpu_sculpture", node_name="gpu_sculpture")
    glb_bytes = scene.export(file_type="glb")
    info["format"] = "glb"
    info["size_bytes"] = len(glb_bytes)
    info["within_limits"] = len(glb_bytes) <= 4 * 1024 * 1024 and info["triangle_count"] <= 150000
    info["title"] = prompt.strip()[:48]
    return glb_bytes, info


def main() -> int:
    parser = argparse.ArgumentParser(description="Local GPU Image-to-3D GLB Generator (Hunyuan3D-2mini)")
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--max-height", type=float, default=2.6)
    parser.add_argument("--style", default="")
    parser.add_argument("--facing-deg", type=float, default=0.0)
    parser.add_argument("--steps", type=int, default=28)
    parser.add_argument("--concept-img", default="")
    args = parser.parse_args()

    cimg = Image.open(args.concept_img) if args.concept_img else None
    glb, meta = generate_gpu_sculpture_glb(
        args.prompt,
        max_height_m=args.max_height,
        style_hint=args.style,
        facing_deg=args.facing_deg,
        steps=args.steps,
        concept_img=cimg,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(glb)
    meta["out_path"] = str(out)
    print(json.dumps({"ok": True, **meta}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
