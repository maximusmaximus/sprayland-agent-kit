#!/usr/bin/env python3
"""
spray_preview.py — Pure NumPy + Pillow 3D Visual Preview Renderer for SPRAY.LAND.

Renders crisp shaded multi-view PNGs (3/4 isometric + top-down footprint inset + meter
grid + dimensions HUD) on headless Raspberry Pi (aarch64) AND Windows/macOS with zero
OpenGL or browser dependencies:
- Any binary glTF 2.0 `.glb` from SPRAY.LAND's 6 connected repos (kenney, quaternius,
  nasa, khronos, pixels, xeroemoji) OR custom-generated `.glb` files
- Any SPRAY.LAND 4x resolution (`0.05m`) voxel sculpture JSON
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------------------
# Binary glTF 2.0 (.glb) Pure-Python Mesh Extractor
# ---------------------------------------------------------------------------

_COMP_DTYPES = {
    5120: np.int8,
    5121: np.uint8,
    5122: np.int16,
    5123: np.uint16,
    5125: np.uint32,
    5126: np.float32,
}

_TYPE_COUNTS = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT4": 16,
}


def _quat_to_mat4(q: List[float]) -> np.ndarray:
    x, y, z, w = [float(v) for v in q]
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), 0.0],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), 0.0],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )


def _node_local_matrix(node: Dict[str, Any]) -> np.ndarray:
    if "matrix" in node and len(node["matrix"]) == 16:
        return np.array(node["matrix"], dtype=np.float64).reshape((4, 4), order="F")
    t = node.get("translation", [0.0, 0.0, 0.0])
    r = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    s = node.get("scale", [1.0, 1.0, 1.0])
    mt = np.eye(4, dtype=np.float64)
    mt[:3, 3] = [float(t[0]), float(t[1]), float(t[2])]
    mr = _quat_to_mat4(r)
    ms = np.diag([float(s[0]), float(s[1]), float(s[2]), 1.0])
    return mt @ mr @ ms


def _read_accessor(gltf: Dict[str, Any], bin_blob: bytes, acc_idx: int) -> Optional[np.ndarray]:
    accessors = gltf.get("accessors") or []
    if acc_idx < 0 or acc_idx >= len(accessors):
        return None
    acc = accessors[acc_idx]
    bv_idx = acc.get("bufferView")
    if bv_idx is None:
        return None
    bv = (gltf.get("bufferViews") or [])[bv_idx]
    comp_dtype = _COMP_DTYPES.get(int(acc.get("componentType", 0)))
    n_comp = _TYPE_COUNTS.get(str(acc.get("type", "")), 0)
    if comp_dtype is None or n_comp == 0:
        return None
    count = int(acc.get("count", 0))
    if count <= 0:
        return None
    item_size = np.dtype(comp_dtype).itemsize
    elem_bytes = item_size * n_comp
    stride = int(bv.get("byteStride") or elem_bytes)
    offset = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    if offset < 0 or offset + (count - 1) * stride + elem_bytes > len(bin_blob):
        return None

    if stride == elem_bytes:
        arr = np.frombuffer(bin_blob, dtype=comp_dtype, count=count * n_comp, offset=offset)
        arr = arr.reshape((count, n_comp)) if n_comp > 1 else arr.copy()
    else:
        rows = [
            np.frombuffer(bin_blob, dtype=comp_dtype, count=n_comp, offset=offset + i * stride)
            for i in range(count)
        ]
        arr = np.vstack(rows) if n_comp > 1 else np.concatenate(rows)

    if acc.get("normalized") and comp_dtype == np.uint8:
        arr = arr.astype(np.float32) / 255.0
    elif acc.get("normalized") and comp_dtype == np.uint16:
        arr = arr.astype(np.float32) / 65535.0
    return arr


def _material_rgb(gltf: Dict[str, Any], mat_idx: Optional[int], fallback_idx: int = 0) -> Tuple[int, int, int]:
    palette = [
        (0, 224, 198),
        (255, 84, 140),
        (255, 209, 102),
        (86, 178, 255),
        (145, 240, 128),
        (190, 145, 255),
    ]
    materials = gltf.get("materials") or []
    if mat_idx is not None and 0 <= mat_idx < len(materials):
        mat = materials[mat_idx]
        pbr = mat.get("pbrMetallicRoughness") or {}
        bcf = pbr.get("baseColorFactor")
        if isinstance(bcf, list) and len(bcf) >= 3:
            r = max(0, min(255, int(round(float(bcf[0]) * 255))))
            g = max(0, min(255, int(round(float(bcf[1]) * 255))))
            b = max(0, min(255, int(round(float(bcf[2]) * 255))))
            if r + g + b > 20:
                return (r, g, b)
        emi = mat.get("emissiveFactor")
        if isinstance(emi, list) and len(emi) >= 3 and sum(float(c) for c in emi[:3]) > 0.1:
            return (
                max(0, min(255, int(round(float(emi[0]) * 255)))),
                max(0, min(255, int(round(float(emi[1]) * 255)))),
                max(0, min(255, int(round(float(emi[2]) * 255)))),
            )
    return palette[fallback_idx % len(palette)]


def parse_glb_triangles(
    glb_bytes: bytes,
    *,
    scale: float = 1.0,
    rotation_y_deg: float = 0.0,
    max_triangles: int = 9000,
) -> Dict[str, Any]:
    """Parse a binary .glb into world-space triangles (N,3,3) + RGB colors (N,3) + bounds."""
    if len(glb_bytes) < 20 or glb_bytes[:4] != b"glTF":
        raise ValueError("Not a valid binary glTF (.glb) file.")
    _version, _total_len = struct.unpack_from("<II", glb_bytes, 4)

    offset = 12
    gltf_json: Optional[Dict[str, Any]] = None
    bin_blob = b""
    while offset + 8 <= len(glb_bytes):
        chunk_len, chunk_type = struct.unpack_from("<II", glb_bytes, offset)
        offset += 8
        chunk_data = glb_bytes[offset : offset + chunk_len]
        offset += chunk_len
        if chunk_type == 0x4E4F534A:  # JSON
            gltf_json = json.loads(chunk_data.decode("utf-8", errors="replace"))
        elif chunk_type == 0x004E4942:  # BIN
            bin_blob = chunk_data

    if not gltf_json:
        raise ValueError("GLB missing JSON chunk.")

    nodes = gltf_json.get("nodes") or []
    meshes = gltf_json.get("meshes") or []
    scenes = gltf_json.get("scenes") or []
    scene_idx = int(gltf_json.get("scene", 0))
    roots = (scenes[scene_idx].get("nodes") if 0 <= scene_idx < len(scenes) else None) or list(range(len(nodes)))

    all_tris: List[np.ndarray] = []
    all_cols: List[np.ndarray] = []
    total_raw_tris = 0
    prim_counter = 0

    def visit_node(node_idx: int, parent_mat: np.ndarray) -> None:
        nonlocal total_raw_tris, prim_counter
        if node_idx < 0 or node_idx >= len(nodes):
            return
        node = nodes[node_idx]
        world = parent_mat @ _node_local_matrix(node)
        mesh_idx = node.get("mesh")
        if mesh_idx is not None and 0 <= mesh_idx < len(meshes):
            for prim in meshes[mesh_idx].get("primitives") or []:
                mode = int(prim.get("mode", 4))
                if mode != 4:  # TRIANGLES only
                    continue
                attrs = prim.get("attributes") or {}
                pos_idx = attrs.get("POSITION")
                if pos_idx is None:
                    continue
                pos = _read_accessor(gltf_json, bin_blob, int(pos_idx))
                if pos is None or pos.ndim != 2 or pos.shape[1] < 3:
                    continue
                pos = pos[:, :3].astype(np.float64)
                ones = np.ones((pos.shape[0], 1), dtype=np.float64)
                wpos = (np.hstack([pos, ones]) @ world.T)[:, :3]

                idx_acc = prim.get("indices")
                if idx_acc is not None:
                    indices = _read_accessor(gltf_json, bin_blob, int(idx_acc))
                    if indices is None:
                        continue
                    indices = indices.reshape(-1).astype(np.int64)
                else:
                    indices = np.arange(wpos.shape[0], dtype=np.int64)

                n_tri = len(indices) // 3
                if n_tri <= 0:
                    continue
                indices = indices[: n_tri * 3].reshape((n_tri, 3))
                valid = (indices >= 0).all(axis=1) & (indices < wpos.shape[0]).all(axis=1)
                indices = indices[valid]
                if len(indices) == 0:
                    continue

                total_raw_tris += len(indices)
                tris = wpos[indices]

                # Vertex color or material baseColorFactor
                col_idx = attrs.get("COLOR_0")
                col_rgb: Optional[np.ndarray] = None
                if col_idx is not None:
                    vc = _read_accessor(gltf_json, bin_blob, int(col_idx))
                    if vc is not None and vc.ndim == 2 and vc.shape[1] >= 3 and vc.shape[0] == wpos.shape[0]:
                        vc3 = vc[:, :3].astype(np.float64)
                        if vc3.max() <= 1.05:
                            vc3 = vc3 * 255.0
                        col_rgb = np.clip(vc3[indices].mean(axis=1), 0, 255).astype(np.uint8)

                if col_rgb is None:
                    rgb = _material_rgb(gltf_json, prim.get("material"), prim_counter)
                    col_rgb = np.tile(np.array(rgb, dtype=np.uint8), (len(indices), 1))

                all_tris.append(tris)
                all_cols.append(col_rgb)
                prim_counter += 1

        for child in node.get("children") or []:
            visit_node(int(child), world)

    if roots:
        for r_idx in roots:
            visit_node(int(r_idx), np.eye(4, dtype=np.float64))
    else:
        for m_i, mesh in enumerate(meshes):
            # Fallback if glb has meshes with no scene graph
            nodes.append({"mesh": m_i})
            visit_node(len(nodes) - 1, np.eye(4, dtype=np.float64))

    if not all_tris:
        raise ValueError("GLB contains zero renderable triangle primitives (may be Draco-compressed).")

    tris_arr = np.concatenate(all_tris, axis=0)
    cols_arr = np.concatenate(all_cols, axis=0)

    # Apply uniform scale and Y rotation
    s = max(0.001, float(scale))
    tris_arr = tris_arr * s
    if abs(rotation_y_deg) > 1e-4:
        rad = math.radians(rotation_y_deg)
        c, sn = math.cos(rad), math.sin(rad)
        ry = np.array([[c, 0.0, sn], [0.0, 1.0, 0.0], [-sn, 0.0, c]], dtype=np.float64)
        tris_arr = tris_arr @ ry.T

    pts = tris_arr.reshape(-1, 3)
    bmin = pts.min(axis=0)
    bmax = pts.max(axis=0)
    dims = bmax - bmin

    # Stride decimation if very high-poly so Pi stays < 0.5s
    if len(tris_arr) > max_triangles:
        step = max(1, len(tris_arr) // max_triangles)
        tris_arr = tris_arr[::step]
        cols_arr = cols_arr[::step]

    return {
        "triangles": tris_arr,
        "colors": cols_arr,
        "raw_triangle_count": int(total_raw_tris),
        "rendered_triangle_count": int(len(tris_arr)),
        "bounds_min": [round(float(v), 3) for v in bmin],
        "bounds_max": [round(float(v), 3) for v in bmax],
        "dimensions_m": [round(float(v), 3) for v in dims],
        "size_bytes": len(glb_bytes),
    }


# ---------------------------------------------------------------------------
# SPRAY.LAND 4x Voxel Sculpture -> Triangles Converter
# ---------------------------------------------------------------------------

_CUBE_VERTS = np.array(
    [
        [-0.5, -0.5, -0.5], [0.5, -0.5, -0.5], [0.5, 0.5, -0.5], [-0.5, 0.5, -0.5],
        [-0.5, -0.5,  0.5], [0.5, -0.5,  0.5], [0.5, 0.5,  0.5], [-0.5, 0.5,  0.5],
    ],
    dtype=np.float64,
)
_CUBE_TRIS = np.array(
    [
        [0, 2, 1], [0, 3, 2],  # -Z
        [4, 5, 6], [4, 6, 7],  # +Z
        [0, 1, 5], [0, 5, 4],  # -Y
        [2, 3, 7], [2, 7, 6],  # +Y
        [0, 4, 7], [0, 7, 3],  # -X
        [1, 2, 6], [1, 6, 5],  # +X
    ],
    dtype=np.int64,
)


def _hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    h = (hex_color or "#00f5d4").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return (0, 245, 212)
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return (0, 245, 212)


def voxels_to_triangles(
    voxels: List[Dict[str, Any]],
    *,
    block_size: float = 0.048,
    max_voxels: int = 1200,
) -> Dict[str, Any]:
    if not voxels:
        raise ValueError("Voxel list is empty.")
    raw_count = len(voxels)
    step = max(1, raw_count // max_voxels) if raw_count > max_voxels else 1
    sampled = voxels[::step]

    tris_list: List[np.ndarray] = []
    cols_list: List[np.ndarray] = []
    unit_tris = _CUBE_VERTS[_CUBE_TRIS] * block_size  # (12, 3, 3)

    all_centers = np.array([[float(v.get("x", 0)), float(v.get("y", 0)), float(v.get("z", 0))] for v in voxels], dtype=np.float64)
    bmin = all_centers.min(axis=0) - block_size * 0.5
    bmax = all_centers.max(axis=0) + block_size * 0.5
    dims = bmax - bmin

    for v in sampled:
        center = np.array([float(v.get("x", 0)), float(v.get("y", 0)), float(v.get("z", 0))], dtype=np.float64)
        rgb = _hex_to_rgb(str(v.get("color", "#00f5d4")))
        mat = str(v.get("material", "matte")).lower()
        if mat == "neon":
            rgb = (min(255, int(rgb[0] * 1.15 + 20)), min(255, int(rgb[1] * 1.15 + 20)), min(255, int(rgb[2] * 1.15 + 20)))
        elif mat == "glass":
            rgb = (min(255, int(rgb[0] * 0.75 + 65)), min(255, int(rgb[1] * 0.75 + 65)), min(255, int(rgb[2] * 0.75 + 75)))
        tris_list.append(unit_tris + center)
        cols_list.append(np.tile(np.array(rgb, dtype=np.uint8), (12, 1)))

    return {
        "triangles": np.concatenate(tris_list, axis=0),
        "colors": np.concatenate(cols_list, axis=0),
        "raw_voxel_count": raw_count,
        "raw_triangle_count": raw_count * 12,
        "rendered_triangle_count": len(sampled) * 12,
        "bounds_min": [round(float(v), 3) for v in bmin],
        "bounds_max": [round(float(v), 3) for v in bmax],
        "dimensions_m": [round(float(v), 3) for v in dims],
    }


# ---------------------------------------------------------------------------
# Shaded Multi-View Orthographic Rasterizer -> Crisp 960x640 Telegram PNG
# ---------------------------------------------------------------------------

def _camera_matrix(azim_deg: float, elev_deg: float) -> np.ndarray:
    az = math.radians(azim_deg)
    el = math.radians(elev_deg)
    # World Y is UP
    cx, sx = math.cos(el), math.sin(el)
    cy, sy = math.cos(az), math.sin(az)
    ry = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]], dtype=np.float64)
    rx = np.array([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]], dtype=np.float64)
    return rx @ ry


def _draw_viewport(
    img: Image.Image,
    rect: Tuple[int, int, int, int],
    tris: np.ndarray,
    cols: np.ndarray,
    center: np.ndarray,
    span: float,
    azim_deg: float,
    elev_deg: float,
    label: str,
    draw_grid: bool = True,
) -> None:
    x0, y0, w, h = rect
    sub = Image.new("RGB", (w, h), (10, 14, 22))
    draw = ImageDraw.Draw(sub)
    # Viewport frame
    draw.rounded_rectangle([0, 0, w - 1, h - 1], radius=12, fill=(17, 23, 35), outline=(44, 59, 84), width=2)

    cam = _camera_matrix(azim_deg, elev_deg)
    centered = tris - center
    pts_cam = centered @ cam.T  # (N, 3, 3)

    fit_scale = min(w, h) * 0.68 / max(span, 0.05)
    cx_px = w * 0.5
    cy_px = h * 0.52

    def proj(pt3: np.ndarray) -> Tuple[float, float]:
        p = (pt3 - center) @ cam.T
        return (cx_px + p[0] * fit_scale, cy_px - p[1] * fit_scale)

    # Ground meter reference grid at model bottom y
    if draw_grid:
        y_floor = float(tris[:, :, 1].min())
        half_g = max(0.5, span * 0.72)
        grid_step = 0.25 if span < 1.5 else (1.0 if span < 8.0 else 5.0)
        n_lines = min(8, max(2, int(half_g / grid_step)))
        for k in range(-n_lines, n_lines + 1):
            off = k * grid_step
            p1 = proj(np.array([center[0] + off, y_floor, center[2] - n_lines * grid_step]))
            p2 = proj(np.array([center[0] + off, y_floor, center[2] + n_lines * grid_step]))
            p3 = proj(np.array([center[0] - n_lines * grid_step, y_floor, center[2] + off]))
            p4 = proj(np.array([center[0] + n_lines * grid_step, y_floor, center[2] + off]))
            col = (40, 56, 78) if k != 0 else (56, 98, 128)
            draw.line([p1, p2], fill=col, width=1)
            draw.line([p3, p4], fill=col, width=1)

    # Compute normals and lighting in camera space
    v0 = pts_cam[:, 0, :]
    v1 = pts_cam[:, 1, :]
    v2 = pts_cam[:, 2, :]
    normals = np.cross(v1 - v0, v2 - v0)
    norms = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.divide(normals, np.where(norms > 1e-12, norms, 1.0))

    light1 = np.array([0.45, 0.72, 0.53], dtype=np.float64)
    light1 /= np.linalg.norm(light1)
    light2 = np.array([-0.55, 0.25, 0.80], dtype=np.float64)
    light2 /= np.linalg.norm(light2)

    diff1 = np.abs(normals @ light1)
    diff2 = np.maximum(0.0, np.abs(normals @ light2)) * 0.28
    # Blinn-Phong specular glint so metallic chrome/steel/gold catches bright highlights on Pi fallback renders
    view_dir = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    half1 = light1 + view_dir
    half1 /= np.linalg.norm(half1)
    spec = np.power(np.abs(normals @ half1), 16.0) * 0.42
    shade = np.clip(0.32 + 0.58 * diff1 + diff2 + spec, 0.22, 1.32)

    # Painter's sort back-to-front by mean camera Z
    depths = pts_cam[:, :, 2].mean(axis=1)
    order = np.argsort(depths)

    sx = cx_px + pts_cam[:, :, 0] * fit_scale
    sy = cy_px - pts_cam[:, :, 1] * fit_scale

    outline_on = len(order) < 2600
    for idx in order:
        sh = float(shade[idx])
        c = cols[idx]
        fill = (
            min(255, int(c[0] * sh)),
            min(255, int(c[1] * sh)),
            min(255, int(c[2] * sh)),
        )
        poly = [
            (float(sx[idx, 0]), float(sy[idx, 0])),
            (float(sx[idx, 1]), float(sy[idx, 1])),
            (float(sx[idx, 2]), float(sy[idx, 2])),
        ]
        if outline_on:
            edge = (max(0, fill[0] - 24), max(0, fill[1] - 24), max(0, fill[2] - 24))
            draw.polygon(poly, fill=fill, outline=edge)
        else:
            draw.polygon(poly, fill=fill)

    # Viewport tag pill + clean border redraw + paste into parent image
    draw.rounded_rectangle([10, 10, 152, 34], radius=6, fill=(10, 15, 24), outline=(58, 86, 120), width=1)
    draw.text((18, 15), label, fill=(195, 225, 255))
    draw.rounded_rectangle([0, 0, w - 1, h - 1], radius=12, outline=(44, 59, 84), width=2)
    img.paste(sub, (x0, y0))


def render_preview_png(
    mesh_data: Dict[str, Any],
    out_path: str | Path,
    *,
    title: str = "3D Model Preview",
    source_badge: str = "SPRAY.LAND",
    parcel_id: str = "",
    scale: float = 1.0,
) -> Dict[str, Any]:
    tris = mesh_data["triangles"]
    cols = mesh_data["colors"]
    dims = mesh_data["dimensions_m"]
    bmin = np.array(mesh_data["bounds_min"], dtype=np.float64)
    bmax = np.array(mesh_data["bounds_max"], dtype=np.float64)
    center = (bmin + bmax) * 0.5
    span = float(max(dims[0], dims[1], dims[2], 0.1))

    W, H = 960, 640
    img = Image.new("RGB", (W, H), (10, 14, 22))
    draw = ImageDraw.Draw(img)

    # Header bar
    draw.rectangle([0, 0, W, 56], fill=(15, 21, 34))
    draw.line([(0, 56), (W, 56)], fill=(38, 62, 92), width=2)
    font = ImageFont.load_default()
    draw.text((20, 14), f"SPRAY.LAND 3D PREVIEW  |  {title[:48]}", fill=(0, 245, 212), font=font)
    sub = f"Source: {source_badge}   |   Scale: {scale:g}x"
    if parcel_id:
        sub += f"   |   Target: {parcel_id}"
    draw.text((20, 34), sub, fill=(176, 198, 224), font=font)

    # Status pill top-right
    draw.rounded_rectangle([W - 196, 14, W - 18, 42], radius=8, fill=(58, 38, 12), outline=(255, 209, 102), width=1)
    draw.text((W - 182, 22), "AWAITING APPROVAL", fill=(255, 218, 122), font=font)

    # Main 3/4 Isometric view (left) + Front & Top-Down insets (right)
    _draw_viewport(img, (18, 70, 596, 488), tris, cols, center, span, azim_deg=38, elev_deg=26, label="3/4 ISOMETRIC")
    _draw_viewport(img, (628, 70, 314, 236), tris, cols, center, span, azim_deg=0, elev_deg=6, label="FRONT VIEW")
    _draw_viewport(img, (628, 322, 314, 236), tris, cols, center, span, azim_deg=15, elev_deg=82, label="TOP FOOTPRINT")

    # Bottom HUD bar with exact meter dimensions & budget counts
    draw.rectangle([0, 572, W, H], fill=(15, 21, 34))
    draw.line([(0, 572), (W, 572)], fill=(38, 62, 92), width=2)
    dim_str = f"Size: {dims[0]:.2f}m (W) x {dims[1]:.2f}m (H) x {dims[2]:.2f}m (D)"
    if "raw_voxel_count" in mesh_data:
        count_str = f"Voxels: {mesh_data['raw_voxel_count']} / 4096 max (0.05m grid)"
    else:
        kb = mesh_data.get("size_bytes", 0) / 1024.0
        count_str = f"Triangles: {mesh_data['raw_triangle_count']:,} / 150,000 max  |  File: {kb:.1f} KB"
    draw.text((20, 586), dim_str, fill=(235, 245, 255), font=font)
    draw.text((20, 608), count_str, fill=(140, 178, 214), font=font)
    draw.text((W - 350, 598), "Approve / Edit / Reject before placement", fill=(0, 245, 212), font=font)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG", optimize=True)
    return {
        "ok": True,
        "preview_path": str(out),
        "dimensions_m": dims,
        "raw_triangle_count": mesh_data.get("raw_triangle_count", 0),
        "raw_voxel_count": mesh_data.get("raw_voxel_count"),
        "size_bytes": mesh_data.get("size_bytes"),
    }


def render_fallback_card_png(
    out_path: str | Path,
    *,
    title: str,
    source_badge: str,
    note: str,
    parcel_id: str = "",
) -> Dict[str, Any]:
    """Clean fallback preview card if a remote GLB uses Draco compression or fails download."""
    W, H = 960, 420
    img = Image.new("RGB", (W, H), (14, 20, 32))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()
    draw.rounded_rectangle([24, 24, W - 24, H - 24], radius=14, fill=(20, 29, 44), outline=(0, 245, 212), width=2)
    draw.text((48, 56), f"SPRAY.LAND 3D PREVIEW CARD  |  {title[:48]}", fill=(0, 245, 212), font=font)
    draw.text((48, 92), f"Source: {source_badge}   |   Target: {parcel_id or 'Unassigned'}", fill=(210, 226, 245), font=font)
    draw.text((48, 148), note[:110], fill=(255, 209, 102), font=font)
    draw.text((48, 340), "Approve / Edit / Reject in Telegram before placing on any Land.", fill=(160, 195, 228), font=font)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    return {"ok": True, "preview_path": str(out), "fallback": True}


def main() -> int:
    parser = argparse.ArgumentParser(description="Render 3D GLB or Voxel Preview PNG for Telegram")
    parser.add_argument("--glb", default=None, help="Path to binary .glb file")
    parser.add_argument("--voxels", default=None, help="Path to voxel JSON file")
    parser.add_argument("--out", required=True, help="Output PNG path")
    parser.add_argument("--title", default="3D Model Preview")
    parser.add_argument("--source", default="SPRAY.LAND")
    parser.add_argument("--parcel", default="")
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--rot-y", type=float, default=0.0)
    args = parser.parse_args()

    if args.glb:
        blob = Path(args.glb).read_bytes()
        mesh = parse_glb_triangles(blob, scale=args.scale, rotation_y_deg=args.rot_y)
    elif args.voxels:
        raw = json.loads(Path(args.voxels).read_text(encoding="utf-8"))
        vox = raw.get("voxels", raw) if isinstance(raw, dict) else raw
        mesh = voxels_to_triangles(vox)
    else:
        print(json.dumps({"ok": False, "error": "Provide --glb or --voxels"}))
        return 2

    res = render_preview_png(
        mesh, args.out, title=args.title, source_badge=args.source, parcel_id=args.parcel, scale=args.scale
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
