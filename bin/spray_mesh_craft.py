#!/usr/bin/env python3
"""
spray_mesh_craft.py — True Precision 3D Typography, Curved Bevelled Text Rings,
Multi-Metal PBR (Chrome, Brushed Steel, 24k Gold) & Embossed Double-Sided 3D Relief Coins.

Runs natively on BOTH GPU Studio Host AND Raspberry Pi (using fontTools, shapely,
mapbox-earcut, trimesh, numpy, pillow) with ZERO generic placeholder fallbacks:
1. True Vector .ttf Font Extrusion (Open Sans Bold + system fonts):
   - Traces exact quadratic/cubic Bezier glyph outlines with holes (O, P, R, A, D, B...)
   - Builds smooth multi-step bevelled front & back chamfers + crisp extruded walls
   - Wraps text seamlessly onto a true 360° 3D circular ring (or flat arched sign)
   - Assigns true PBR metallic/roughness materials (chrome, brushed steel, 24k gold, neon)
2. High-Detail Embossed Double-Sided 3D Coin / Medallion:
   - Generates crisp high-contrast metallic coin face artwork via Venice image API
     (flux-3-image / flux-2-pro on the existing M-tier key)
   - Displaces a high-resolution polar mesh on BOTH front and back faces into true 3D
     sculpted relief + 120-groove reeded edge + circular UV-mapped metallic PBR texture!
3. Auto-merges composite scenes (e.g., curved bevelled 3D text ring circling a double-sided
   Dogecoin) into one grounded, SPRAY.LAND-compliant (<=4 MB, <=150k tris, <=8 mats) .glb!
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import mapbox_earcut as earcut
import numpy as np
import trimesh
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from shapely.geometry import MultiPolygon, Polygon
from shapely.ops import unary_union

from spray_http import http_request_json
from spray_venice import VENICE_BASE_URL, resolve_venice_key

# ---------------------------------------------------------------------------
# True PBR Material Library (glTF 2.0 Metallic-Roughness)
# ---------------------------------------------------------------------------

PBR_MATERIALS: Dict[str, Dict[str, Any]] = {
    "chrome": {
        "baseColorFactor": [0.92, 0.94, 0.98, 1.0],
        "metallicFactor": 1.0,
        "roughnessFactor": 0.08,
    },
    "brushed_steel": {
        "baseColorFactor": [0.74, 0.77, 0.82, 1.0],
        "metallicFactor": 0.92,
        "roughnessFactor": 0.28,
    },
    "gold": {
        "baseColorFactor": [0.98, 0.79, 0.28, 1.0],
        "metallicFactor": 0.98,
        "roughnessFactor": 0.14,
    },
    "satin_gold": {
        "baseColorFactor": [0.82, 0.54, 0.10, 1.0],
        "metallicFactor": 0.90,
        "roughnessFactor": 0.34,
    },
    "mirror_gold": {
        "baseColorFactor": [1.0, 0.96, 0.78, 1.0],
        "metallicFactor": 1.0,
        "roughnessFactor": 0.015,
    },
    "mirror_cap_gold": {
        "baseColorFactor": [0.96, 0.74, 0.22, 1.0],
        "metallicFactor": 0.98,
        "roughnessFactor": 0.06,
    },
    "rose_gold": {
        "baseColorFactor": [0.94, 0.65, 0.56, 1.0],
        "metallicFactor": 0.96,
        "roughnessFactor": 0.18,
    },
    "obsidian": {
        "baseColorFactor": [0.05, 0.07, 0.11, 1.0],
        "metallicFactor": 0.18,
        "roughnessFactor": 0.42,
    },
    "neon_cyan": {
        "baseColorFactor": [0.0, 0.96, 0.83, 1.0],
        "metallicFactor": 0.1,
        "roughnessFactor": 0.25,
        "emissiveFactor": [0.0, 0.72, 0.62],
    },
    "neon_magenta": {
        "baseColorFactor": [1.0, 0.24, 0.50, 1.0],
        "metallicFactor": 0.1,
        "roughnessFactor": 0.25,
        "emissiveFactor": [0.78, 0.16, 0.38],
    },
    "white": {
        "baseColorFactor": [0.96, 0.96, 0.98, 1.0],
        "metallicFactor": 0.05,
        "roughnessFactor": 0.40,
    },
    "matte_teal": {
        "baseColorFactor": [0.0, 0.59, 0.57, 1.0],
        "metallicFactor": 0.12,
        "roughnessFactor": 0.45,
    },
}


def _safe_fix_normals(mesh: trimesh.Trimesh) -> None:
    """Fix winding/normals using pure NumPy without requiring optional scipy on Raspberry Pi."""
    try:
        mesh.fix_normals(multibody=False)
    except Exception:
        try:
            trimesh.repair.fix_winding(mesh)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Guaranteed Y-Up Solid Primitive Helpers (glTF 2.0 / SPRAY.LAND Standard)
# ---------------------------------------------------------------------------
# IMPORTANT: `trimesh.creation.cylinder`, `.cone`, and `.torus` default to Z-axis!
# Always use these Y-up helpers so cylinders, cones, frustums, and rings stand
# upright along +Y and connect solidly with zero floating/sideways parts.

_RX_NEG90 = trimesh.transformations.rotation_matrix(-math.pi * 0.5, [1.0, 0.0, 0.0])
_RX_POS90 = trimesh.transformations.rotation_matrix(math.pi * 0.5, [1.0, 0.0, 0.0])


def y_cylinder(radius: float, height: float, sections: int = 24, *, base_at_zero: bool = False) -> trimesh.Trimesh:
    """Upright Y-axis cylinder. Centered on Y by default, or [0, height] when base_at_zero=True."""
    m = trimesh.creation.cylinder(radius=max(1e-4, float(radius)), height=max(1e-4, float(height)), sections=max(6, int(sections)))
    m.apply_transform(_RX_NEG90)
    if base_at_zero:
        m.apply_translation([0.0, float(height) * 0.5, 0.0])
    _safe_fix_normals(m)
    return m


def y_cone(radius: float, height: float, sections: int = 24) -> trimesh.Trimesh:
    """Upright Y-axis cone with circular base at Y=0 and apex pointing straight up to Y=+height."""
    m = trimesh.creation.cone(radius=max(1e-4, float(radius)), height=max(1e-4, float(height)), sections=max(6, int(sections)))
    m.apply_transform(_RX_NEG90)
    _safe_fix_normals(m)
    return m


def y_frustum(r_bottom: float, r_top: float, height: float, sections: int = 24) -> trimesh.Trimesh:
    """Watertight upright Y-axis tapered cylinder/frustum (base at Y=0, top at Y=+height)."""
    rb = max(1e-4, float(r_bottom))
    rt = max(1e-4, float(r_top))
    h = max(1e-4, float(height))
    n = max(6, int(sections))
    angs = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
    ca, sa = np.cos(angs), np.sin(angs)
    verts = [[0.0, 0.0, 0.0], [0.0, h, 0.0]]
    for c, s in zip(ca, sa):
        verts.append([rb * float(c), 0.0, rb * float(s)])
    for c, s in zip(ca, sa):
        verts.append([rt * float(c), h, rt * float(s)])
    faces = []
    b0 = 2
    t0 = 2 + n
    for i in range(n):
        j = (i + 1) % n
        faces.append([0, b0 + i, b0 + j])
        faces.append([1, t0 + j, t0 + i])
        faces.append([b0 + i, t0 + i, t0 + j])
        faces.append([b0 + i, t0 + j, b0 + j])
    m = trimesh.Trimesh(vertices=np.asarray(verts, dtype=np.float64), faces=np.asarray(faces, dtype=np.int64), process=False)
    _safe_fix_normals(m)
    return m


def y_torus(major_radius: float, minor_radius: float, major_sections: int = 28, minor_sections: int = 12) -> trimesh.Trimesh:
    """Horizontal torus ring lying flat in the XZ plane around the vertical +Y axis."""
    m = trimesh.creation.torus(
        major_radius=max(1e-4, float(major_radius)),
        minor_radius=max(1e-4, float(minor_radius)),
        major_sections=max(8, int(major_sections)),
        minor_sections=max(6, int(minor_sections)),
    )
    m.apply_transform(_RX_POS90)
    _safe_fix_normals(m)
    return m


def y_ogive_nose(radius: float, height: float, sections: int = 24, rings: int = 10, power: float = 0.68) -> trimesh.Trimesh:
    """Smooth sculpted aerodynamic ogive rocket nose cone from Y=0 (radius) to apex Y=+height."""
    r0 = max(1e-4, float(radius))
    h = max(1e-4, float(height))
    n = max(8, int(sections))
    nr = max(3, int(rings))
    angs = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
    ca, sa = np.cos(angs), np.sin(angs)
    verts = [[0.0, 0.0, 0.0]]  # 0: bottom center
    for ri in range(nr):
        t = ri / float(nr)
        rr = r0 * max(0.02, (1.0 - t) ** power)
        yy = h * t
        for c, s in zip(ca, sa):
            verts.append([rr * float(c), yy, rr * float(s)])
    apex_idx = len(verts)
    verts.append([0.0, h, 0.0])
    faces = []
    # Bottom cap
    for i in range(n):
        j = (i + 1) % n
        faces.append([0, 1 + i, 1 + j])
    # Side rings
    for ri in range(nr - 1):
        row0 = 1 + ri * n
        row1 = 1 + (ri + 1) * n
        for i in range(n):
            j = (i + 1) % n
            faces.append([row0 + i, row1 + i, row1 + j])
            faces.append([row0 + i, row1 + j, row0 + j])
    # Apex fan
    top_row = 1 + (nr - 1) * n
    for i in range(n):
        j = (i + 1) % n
        faces.append([top_row + i, apex_idx, top_row + j])
    m = trimesh.Trimesh(vertices=np.asarray(verts, dtype=np.float64), faces=np.asarray(faces, dtype=np.int64), process=False)
    _safe_fix_normals(m)
    return m


_ROCKET_PALETTE: Dict[str, Tuple[float, float, float, float]] = {
    "chrome": (0.88, 0.90, 0.94, 1.0),
    "gold": (0.95, 0.74, 0.22, 1.0),
    "copper": (0.78, 0.40, 0.20, 1.0),
    "gun": (0.28, 0.31, 0.36, 1.0),
    "ink": (0.08, 0.09, 0.12, 1.0),
    "red": (0.84, 0.11, 0.14, 1.0),
    "orange": (0.96, 0.46, 0.09, 1.0),
    "yellow": (0.98, 0.83, 0.14, 1.0),
    "lime": (0.52, 0.90, 0.18, 1.0),
    "teal": (0.06, 0.66, 0.62, 1.0),
    "cyan": (0.10, 0.78, 0.90, 1.0),
    "blue": (0.12, 0.32, 0.84, 1.0),
    "navy": (0.07, 0.13, 0.36, 1.0),
    "violet": (0.48, 0.24, 0.84, 1.0),
    "magenta": (0.88, 0.12, 0.56, 1.0),
    "pink": (0.98, 0.50, 0.68, 1.0),
    "white": (0.95, 0.96, 0.98, 1.0),
    "cream": (0.94, 0.90, 0.78, 1.0),
    "glass": (0.64, 0.90, 1.0, 0.36),
    "smoke": (0.34, 0.38, 0.44, 0.52),
}


ROCKET_RING_SPECS: List[Tuple[str, str, str, float, str, int, int, str]] = [
    ("ATLAS PIN", "chrome", "red", 1.50, "ogive", 4, 2, "windows"),
    ("SIGNAL MAST", "white", "orange", 1.35, "needle", 3, 2, "antenna"),
    ("COPPER DROP", "copper", "cream", 1.05, "dome", 4, 2, "windows,glass"),
    ("TWIN SPARK", "gun", "yellow", 1.20, "split", 4, 2, "lights,boosters"),
    ("TEAL TORCH", "teal", "chrome", 0.95, "flame", 3, 2, "glass"),
    ("PAPER LANCE", "cream", "navy", 1.40, "ogive", 4, 1, "fins2"),
    ("BLUE PILGRIM", "blue", "white", 1.45, "needle", 3, 2, "windows,boosters"),
    ("HALO ROCKET", "magenta", "gold", 1.10, "dome", 4, 3, "rings"),
    ("ASH SKIFF", "smoke", "cyan", 0.90, "skirt", 4, 2, "lights"),
    ("GOLD BEACON", "gold", "ink", 1.25, "ogive", 5, 2, "windows,antenna"),
    ("LIME LADDER", "lime", "gun", 1.30, "split", 3, 2, "rungs"),
    ("VIOLET SOUNDER", "violet", "pink", 1.00, "needle", 4, 2, "glass"),
    ("RED RELAY", "red", "chrome", 1.15, "dome", 4, 2, "antenna,windows"),
    ("ORANGE OBELISK", "orange", "ink", 1.42, "ogive", 3, 2, "windows,boosters"),
    ("PINK PINWHEEL", "pink", "white", 0.80, "spinner", 5, 2, "fins2"),
    ("NAVY NEEDLE", "navy", "cyan", 1.38, "needle", 3, 2, "lights"),
    ("CYAN COIL", "cyan", "violet", 1.05, "coil", 4, 3, "rings"),
    ("WHITE WHISTLE", "white", "teal", 1.22, "ogive", 4, 2, "glass,fins2"),
    ("GUNMETAL GNAT", "gun", "orange", 0.72, "skirt", 4, 1, "fins2"),
    ("CREAM COMET", "cream", "magenta", 1.48, "flame", 4, 2, "windows,boosters"),
    ("CHROME CHOIR", "chrome", "blue", 1.12, "dome", 5, 3, "lights,rings"),
]


def build_upright_rocket(
    *,
    body_color: str = "chrome",
    trim_color: str = "red",
    height_m: float = 1.25,
    nose_style: str = "ogive",
    fin_count: int = 4,
    ring_count: int = 2,
    extras: str = "windows",
) -> trimesh.Scene:
    """
    Build a solid, watertight, museum-grade upright Y-up rocket standing on its tail/fins
    grounded flush at Y=0. Every stage, nozzle bell, swept fin, collar band, porthole, and nose
    cone cleanly overlaps its neighbor along +Y with ZERO floating/detached parts!
    """
    H = max(0.45, float(height_m))
    # Proportions sum cleanly with intentional vertical overlap so no gaps ever appear
    nozzle_h = H * 0.11
    lower_h = H * 0.16
    mid_h = H * 0.34
    upper_h = H * 0.18
    nose_base_y = nozzle_h * 0.82 + lower_h * 0.90 + mid_h * 0.92 + upper_h * 0.92
    nose_h = max(H * 0.18, H - nose_base_y)

    r_body = H * 0.112
    r_belly = r_body * 1.16
    r_upper = r_body * 0.86

    mat_cache: Dict[str, trimesh.visual.material.PBRMaterial] = {}

    def _rmat(cname: str, *, alpha: Optional[float] = None, metallic: Optional[float] = None, roughness: Optional[float] = None, emissive: Optional[List[float]] = None):
        key = f"{cname}:{alpha}:{metallic}:{roughness}:{emissive}"
        if key in mat_cache:
            return mat_cache[key]
        rgba = _ROCKET_PALETTE.get(cname, (0.86, 0.88, 0.92, 1.0))
        a = rgba[3] if alpha is None else float(alpha)
        is_metal = cname in ("chrome", "gold", "copper", "gun", "ink")
        m_val = (0.12 if a < 1.0 else (0.92 if is_metal else 0.38)) if metallic is None else metallic
        r_val = (0.14 if a < 1.0 else (0.18 if is_metal else 0.30)) if roughness is None else roughness
        # glTF 2.0 baseColorFactor uses linear RGB (convert sRGB palette values for rich true colors!)
        lin_rgb = [round(max(0.0, min(1.0, float(ch))) ** 2.2, 4) for ch in rgba[:3]]
        spec: Dict[str, Any] = {
            "baseColorFactor": [lin_rgb[0], lin_rgb[1], lin_rgb[2], a],
            "metallicFactor": m_val,
            "roughnessFactor": r_val,
        }
        if emissive:
            spec["emissiveFactor"] = emissive
        mt = make_pbr_material(f"rk_{cname}", spec)
        if a < 0.99:
            mt.alphaMode = "BLEND"
            mt.doubleSided = True
        mat_cache[key] = mt
        return mt

    m_body = _rmat(body_color)
    m_trim = _rmat(trim_color)
    m_dark = _rmat("ink", metallic=0.85, roughness=0.34)
    m_steel = _rmat("chrome", metallic=0.95, roughness=0.14)
    m_glass = _rmat("glass", alpha=0.38, metallic=0.10, roughness=0.08)
    m_glow = _rmat("cyan" if trim_color in ("blue", "navy", "cyan", "teal") else "orange", alpha=0.82, emissive=[0.25, 0.55, 0.72] if trim_color in ("blue", "navy", "cyan", "teal") else [0.85, 0.34, 0.06])

    buckets: Dict[str, Tuple[Any, List[trimesh.Trimesh]]] = {}

    def _put(bkey: str, mt: Any, mesh: trimesh.Trimesh) -> None:
        if bkey not in buckets:
            buckets[bkey] = (mt, [])
        buckets[bkey][1].append(mesh)

    # 1. Grounded flared engine nozzle bell + thruster core + pedestal collar (Y=0)
    pad = y_frustum(r_body * 0.92, r_body * 0.68, nozzle_h, sections=24)
    _put("dark", m_dark, pad)
    glow_core = y_frustum(r_body * 0.62, r_body * 0.42, nozzle_h * 0.55, sections=18)
    glow_core.apply_translation([0.0, 0.002, 0.0])
    _put("glow", m_glow, glow_core)
    lip = y_torus(r_body * 0.90, r_body * 0.08, major_sections=24, minor_sections=10)
    lip.apply_translation([0.0, r_body * 0.08, 0.0])
    _put("steel", m_steel, lip)

    # 2. Classic retro-futuristic multi-stage contoured fuselage (all overlapping cleanly along +Y)
    y_l0 = nozzle_h * 0.78
    lower = y_frustum(r_body * 0.78, r_belly, lower_h, sections=26)
    lower.apply_translation([0.0, y_l0, 0.0])
    _put("body", m_body, lower)

    y_m0 = y_l0 + lower_h * 0.88
    mid = y_frustum(r_belly, r_body * 1.02, mid_h, sections=26)
    mid.apply_translation([0.0, y_m0, 0.0])
    _put("body", m_body, mid)

    y_u0 = y_m0 + mid_h * 0.90
    upper = y_frustum(r_body * 1.02, r_upper, upper_h, sections=26)
    upper.apply_translation([0.0, y_u0, 0.0])
    _put("body", m_body, upper)

    tip_y = y_u0 + upper_h * 0.90

    # 3. Sleek metallic stage collar rings wrapped tightly onto the hull
    n_rings = max(1, min(4, int(ring_count)))
    for k in range(n_rings):
        frac = (k + 0.5) / float(n_rings)
        ry = y_l0 + lower_h * 0.45 + frac * (tip_y - (y_l0 + lower_h * 0.65))
        t_hull = max(0.0, min(1.0, (ry - y_m0) / max(1e-4, tip_y - y_m0)))
        r_here = r_belly * (1.0 - t_hull) + r_upper * t_hull
        rg = y_torus(r_here * 1.01, r_body * 0.095, major_sections=26, minor_sections=10)
        rg.apply_translation([0.0, ry, 0.0])
        _put("trim", m_trim, rg)

    # 4. Contoured swept aerodynamic tail fins (extruded trapezoidal delta polygons touching ground Y=0 and embedded into hull!)
    fin_poly = Polygon([
        (r_body * 0.45, 0.0),
        (r_body * 2.15, 0.0),
        (r_body * 2.02, H * 0.09),
        (r_body * 1.32, H * 0.25),
        (r_body * 0.55, H * 0.34),
    ])
    fin_thick = max(0.014, r_body * 0.20)
    n_fins = max(3, min(6, int(fin_count)))
    for k in range(n_fins):
        ang = 2.0 * math.pi * k / float(n_fins)
        fm = _extrude_polygon_bevelled(fin_poly, depth=fin_thick, bevel=fin_thick * 0.22, bevel_steps=1)
        if fm is not None and len(fm.faces) > 0:
            fm.apply_translation([0.0, 0.0, -fin_thick * 0.5])
            fm.apply_transform(trimesh.transformations.rotation_matrix(ang, [0.0, 1.0, 0.0]))
            _put("trim", m_trim, fm)
            # Grounded aerodynamic wingtip landing pod
            pod = y_frustum(r_body * 0.14, r_body * 0.09, H * 0.11, sections=10)
            pod.apply_translation([math.cos(ang) * r_body * 2.08, 0.0, -math.sin(ang) * r_body * 2.08])
            _put("dark", m_dark, pod)

    # 5. Recessed cabin porthole windows & translucent cockpit band
    ext_low = (extras or "").lower()
    if "windows" in ext_low or "glass" in ext_low:
        wy = y_u0 + upper_h * 0.36
        r_w = r_body * 0.94
        if "glass" in ext_low:
            band = y_frustum(r_w * 1.04, r_w * 0.98, upper_h * 0.34, sections=24)
            band.apply_translation([0.0, wy - upper_h * 0.17, 0.0])
            _put("glass", m_glass, band)
        for k in range(4):
            ang = 2.0 * math.pi * k / 4.0 + 0.35
            frame_w = trimesh.creation.cylinder(radius=r_body * 0.28, height=r_body * 0.32, sections=16)
            frame_w.apply_transform(trimesh.transformations.rotation_matrix(ang, [0.0, 1.0, 0.0]))
            frame_w.apply_translation([math.sin(ang) * r_w * 0.88, wy, math.cos(ang) * r_w * 0.88])
            _put("steel", m_steel, frame_w)
            pane = trimesh.creation.uv_sphere(radius=r_body * 0.22, count=[10, 14])
            pane.apply_translation([math.sin(ang) * r_w * 0.96, wy, math.cos(ang) * r_w * 0.96])
            _put("glass", m_glass, pane)

    # 6. Distinct upright +Y nose styles (all overlapping into top of upper stage at tip_y!)
    ns = (nose_style or "ogive").lower()
    base_collar = y_torus(r_upper * 1.03, r_body * 0.10, major_sections=24, minor_sections=10)
    base_collar.apply_translation([0.0, tip_y, 0.0])
    _put("steel", m_steel, base_collar)

    if ns in ("ogive", "cone"):
        nc = y_ogive_nose(r_upper * 1.02, nose_h * 1.05, sections=24, rings=9, power=0.65 if ns == "ogive" else 1.0)
        nc.apply_translation([0.0, tip_y - 0.01, 0.0])
        _put("trim", m_trim, nc)
    elif ns == "needle":
        nc = y_ogive_nose(r_upper * 1.0, nose_h * 0.68, sections=22, rings=7, power=0.72)
        nc.apply_translation([0.0, tip_y - 0.01, 0.0])
        _put("trim", m_trim, nc)
        sp = y_frustum(r_upper * 0.18, r_upper * 0.04, nose_h * 0.62, sections=12)
        sp.apply_translation([0.0, tip_y + nose_h * 0.48, 0.0])
        _put("steel", m_steel, sp)
    elif ns == "dome":
        dm = trimesh.creation.uv_sphere(radius=r_upper * 1.02, count=[14, 22])
        dm.apply_scale([1.0, max(0.85, (nose_h * 0.85) / max(1e-4, r_upper)), 1.0])
        dm.apply_translation([0.0, tip_y + nose_h * 0.10, 0.0])
        _put("glass" if "glass" in ext_low else "trim", m_glass if "glass" in ext_low else m_trim, dm)
        inner_cap = y_ogive_nose(r_upper * 0.68, nose_h * 0.62, sections=18, rings=6)
        inner_cap.apply_translation([0.0, tip_y - 0.005, 0.0])
        _put("trim", m_trim, inner_cap)
    elif ns == "split":
        bridge = y_frustum(r_upper * 1.02, r_upper * 0.82, nose_h * 0.25, sections=20)
        bridge.apply_translation([0.0, tip_y - 0.005, 0.0])
        _put("trim", m_trim, bridge)
        for sx in (-1.0, 1.0):
            pod_n = y_ogive_nose(r_upper * 0.56, nose_h * 0.88, sections=18, rings=7)
            pod_n.apply_translation([sx * r_upper * 0.42, tip_y + nose_h * 0.12, 0.0])
            _put("trim", m_trim, pod_n)
    elif ns == "flame":
        m_fl1 = _rmat("orange", alpha=0.68, emissive=[0.85, 0.35, 0.05])
        m_fl2 = _rmat("yellow", alpha=0.78, emissive=[0.95, 0.72, 0.10])
        f1 = y_ogive_nose(r_upper * 1.02, nose_h * 0.90, sections=20, rings=7, power=0.78)
        f1.apply_translation([0.0, tip_y - 0.005, 0.0])
        _put("fl1", m_fl1, f1)
        f2 = y_ogive_nose(r_upper * 0.62, nose_h * 1.15, sections=18, rings=7, power=0.90)
        f2.apply_translation([0.0, tip_y + nose_h * 0.04, 0.0])
        _put("fl2", m_fl2, f2)
    elif ns == "spinner":
        core = y_ogive_nose(r_upper * 0.92, nose_h * 0.98, sections=20, rings=7)
        core.apply_translation([0.0, tip_y - 0.005, 0.0])
        _put("body", m_body, core)
        vane_p = Polygon([(r_upper * 0.25, 0.0), (r_upper * 1.42, nose_h * 0.12), (r_upper * 1.12, nose_h * 0.56), (r_upper * 0.25, nose_h * 0.68)])
        vt = max(0.012, r_upper * 0.16)
        for k in range(5):
            vm = _extrude_polygon_bevelled(vane_p, depth=vt, bevel=vt * 0.18, bevel_steps=1)
            if vm is not None and len(vm.faces) > 0:
                vm.apply_translation([0.0, tip_y + nose_h * 0.02, -vt * 0.5])
                vm.apply_transform(trimesh.transformations.rotation_matrix(2.0 * math.pi * k / 5.0, [0.0, 1.0, 0.0]))
                _put("trim", m_trim, vm)
    elif ns == "coil":
        spire = y_ogive_nose(r_upper * 0.66, nose_h * 1.05, sections=18, rings=7)
        spire.apply_translation([0.0, tip_y - 0.005, 0.0])
        _put("steel", m_steel, spire)
        for k in range(4):
            rr = r_upper * (1.02 - 0.18 * k)
            cg = y_torus(rr, r_upper * 0.14, major_sections=22, minor_sections=9)
            cg.apply_translation([0.0, tip_y + nose_h * (0.14 + 0.19 * k), 0.0])
            _put("trim", m_trim, cg)
    else:  # flared retro skirt + probe cap
        sk = y_frustum(r_upper * 1.24, r_upper * 0.72, nose_h * 0.52, sections=22)
        sk.apply_translation([0.0, tip_y - 0.005, 0.0])
        _put("trim", m_trim, sk)
        cap = y_ogive_nose(r_upper * 0.72, nose_h * 0.62, sections=20, rings=6)
        cap.apply_translation([0.0, tip_y + nose_h * 0.44, 0.0])
        _put("body", m_body, cap)

    # 7. Connected extras (every single one touches/embeds cleanly into the hull!)
    if "antenna" in ext_low:
        cur_top = tip_y + nose_h * 0.80
        mast = y_cylinder(r_body * 0.075, H * 0.16, sections=10, base_at_zero=True)
        mast.apply_translation([0.0, cur_top - H * 0.03, 0.0])
        _put("steel", m_steel, mast)
        ball = trimesh.creation.uv_sphere(radius=r_body * 0.19, count=[10, 14])
        ball.apply_translation([0.0, cur_top + H * 0.13, 0.0])
        _put("glow", m_glow, ball)

    if "boosters" in ext_low:
        for sx in (-1.0, 1.0):
            bx = sx * r_belly * 1.26
            # Connecting structural strut
            strut = trimesh.creation.box(extents=[r_belly * 0.9, H * 0.04, r_body * 0.28])
            strut.apply_translation([sx * r_belly * 0.68, y_m0 + mid_h * 0.25, 0.0])
            _put("dark", m_dark, strut)
            strut2 = strut.copy()
            strut2.apply_translation([0.0, mid_h * 0.42, 0.0])
            _put("dark", m_dark, strut2)
            # Solid upright booster tank + nose + nozzle grounded at Y=0
            bnozz = y_frustum(r_body * 0.34, r_body * 0.24, nozzle_h * 0.85, sections=14)
            bnozz.apply_translation([bx, 0.0, 0.0])
            _put("dark", m_dark, bnozz)
            btank = y_cylinder(r_body * 0.36, lower_h + mid_h * 0.72, sections=16, base_at_zero=True)
            btank.apply_translation([bx, nozzle_h * 0.70, 0.0])
            _put("trim", m_trim, btank)
            bcap = y_ogive_nose(r_body * 0.36, H * 0.11, sections=16, rings=5)
            bcap.apply_translation([bx, nozzle_h * 0.70 + lower_h + mid_h * 0.70, 0.0])
            _put("steel", m_steel, bcap)

    if "lights" in ext_low:
        ly = y_m0 + mid_h * 0.55
        for k in range(4):
            ang = 2.0 * math.pi * k / 4.0
            pod = trimesh.creation.uv_sphere(radius=r_body * 0.18, count=[10, 12])
            pod.apply_translation([math.cos(ang) * r_belly * 0.96, ly, math.sin(ang) * r_belly * 0.96])
            _put("glow", m_glow, pod)

    if "fins2" in ext_low:
        can_p = Polygon([(r_upper * 0.55, 0.0), (r_upper * 1.72, 0.0), (r_upper * 1.50, H * 0.05), (r_upper * 0.62, H * 0.13)])
        ct = max(0.012, r_body * 0.15)
        for k in range(3):
            ang = 2.0 * math.pi * k / 3.0 + 0.5
            cm = _extrude_polygon_bevelled(can_p, depth=ct, bevel=ct * 0.2, bevel_steps=1)
            if cm is not None and len(cm.faces) > 0:
                cm.apply_translation([0.0, y_u0 + upper_h * 0.18, -ct * 0.5])
                cm.apply_transform(trimesh.transformations.rotation_matrix(ang, [0.0, 1.0, 0.0]))
                _put("steel", m_steel, cm)

    if "rungs" in ext_low:
        rail_h = mid_h * 0.85
        for sz in (-r_body * 0.26, r_body * 0.26):
            rail = y_cylinder(r_body * 0.045, rail_h, sections=8, base_at_zero=True)
            rail.apply_translation([r_belly * 1.03, y_m0 + mid_h * 0.05, sz])
            _put("steel", m_steel, rail)
        for k in range(5):
            rung = trimesh.creation.box(extents=[r_body * 0.36, r_body * 0.055, r_body * 0.58])
            rung.apply_translation([r_belly * 0.94, y_m0 + mid_h * (0.12 + 0.16 * k), 0.0])
            _put("steel", m_steel, rung)

    if "rings" in ext_low:
        ry = y_m0 + mid_h * 0.45
        halo = y_torus(r_belly * 1.55, r_body * 0.11, major_sections=30, minor_sections=10)
        tilt = trimesh.transformations.euler_matrix(0.32, 0.0, 0.18)
        halo.apply_transform(tilt)
        halo.apply_translation([0.0, ry, 0.0])
        _put("glass", m_glass, halo)
        # 2 slim diagonal arms physically attaching the glass halo to the hull
        for sa in (-1.0, 1.0):
            arm = trimesh.creation.box(extents=[r_belly * 1.55, r_body * 0.09, r_body * 0.09])
            arm.apply_transform(tilt)
            arm.apply_translation([sa * r_belly * 0.72, ry, 0.0])
            _put("steel", m_steel, arm)

    scene = trimesh.Scene()
    for bkey, (mt, mlist) in buckets.items():
        if not mlist:
            continue
        merged = trimesh.util.concatenate(mlist)
        merged.visual = trimesh.visual.TextureVisuals(material=mt)
        scene.add_geometry(merged, geom_name=f"rocket_{bkey}", node_name=f"rocket_{bkey}")

    # Scale smoothly so final total height equals H and bottom rests flush at Y=0
    bnds = scene.bounds
    if bnds is not None:
        cur_h = max(1e-4, float(bnds[1][1] - bnds[0][1]))
        cx = float(bnds[0][0] + bnds[1][0]) * 0.5
        cz = float(bnds[0][2] + bnds[1][2]) * 0.5
        min_y = float(bnds[0][1])
        sc = H / cur_h
        xf = np.eye(4)
        xf[:3, :3] *= sc
        xf[:3, 3] = np.array([-cx, -min_y, -cz]) * sc
        scene.apply_transform(xf)
    return scene


def make_pbr_material(name: str, spec: Optional[Dict[str, Any]] = None, texture: Optional[Image.Image] = None) -> trimesh.visual.material.PBRMaterial:
    s = dict(spec or PBR_MATERIALS.get(name, PBR_MATERIALS["chrome"]))
    kwargs: Dict[str, Any] = {
        "name": name,
        "metallicFactor": float(s.get("metallicFactor", 0.9)),
        "roughnessFactor": float(s.get("roughnessFactor", 0.2)),
        "doubleSided": True,
    }
    if texture is not None:
        kwargs["baseColorTexture"] = texture.convert("RGBA")
        kwargs["baseColorFactor"] = [1.0, 1.0, 1.0, 1.0]
    else:
        bcf = s.get("baseColorFactor", [0.9, 0.92, 0.95, 1.0])
        kwargs["baseColorFactor"] = [float(c) for c in bcf]
    if s.get("emissiveFactor"):
        kwargs["emissiveFactor"] = [float(c) for c in s["emissiveFactor"]]
    return trimesh.visual.material.PBRMaterial(**kwargs)


def find_font_path(font_hint: str = "Open Sans Bold") -> Path:
    repo_root = Path(__file__).resolve().parent.parent
    bundled = repo_root / "assets" / "fonts" / "OpenSans-Bold.ttf"
    candidates = [
        bundled,
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
        Path(r"C:\Windows\Fonts\segoeuib.ttf"),
        Path(r"C:\Windows\Fonts\arialbd.ttf"),
    ]
    hint_low = (font_hint or "").lower()
    if "open sans" not in hint_low:
        for sys_dir in (Path("/usr/share/fonts"), Path(r"C:\Windows\Fonts")):
            if sys_dir.exists():
                for p in sys_dir.rglob("*.ttf"):
                    if all(tok in p.stem.lower() for tok in hint_low.split()[:2]):
                        return p
    for c in candidates:
        if c.exists() and c.stat().st_size > 10_000:
            return c
    raise FileNotFoundError("No usable TrueType (.ttf) font found for 3D text extrusion.")


# ---------------------------------------------------------------------------
# True Bezier Glyph Contour Extraction -> Smooth Bevelled 3D Extrusion
# ---------------------------------------------------------------------------

def _eval_quad(p0: Tuple[float, float], p1: Tuple[float, float], p2: Tuple[float, float], steps: int = 8) -> List[Tuple[float, float]]:
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        pts.append((mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0], mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1]))
    return pts


def _eval_cubic(p0: Tuple[float, float], p1: Tuple[float, float], p2: Tuple[float, float], p3: Tuple[float, float], steps: int = 10) -> List[Tuple[float, float]]:
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        pts.append((
            mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0],
            mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1],
        ))
    return pts


def _glyph_to_polygons(font: TTFont, glyph_name: str, scale: float) -> List[Polygon]:
    gset = font.getGlyphSet()
    if glyph_name not in gset:
        return []
    pen = RecordingPen()
    gset[glyph_name].draw(pen)

    contours: List[List[Tuple[float, float]]] = []
    cur: List[Tuple[float, float]] = []
    start: Optional[Tuple[float, float]] = None

    for op, pts in pen.value:
        if op == "moveTo":
            if len(cur) >= 3:
                contours.append(cur)
            p = (pts[0][0] * scale, pts[0][1] * scale)
            cur = [p]
            start = p
        elif op == "lineTo":
            cur.append((pts[0][0] * scale, pts[0][1] * scale))
        elif op == "qCurveTo":
            if not cur:
                continue
            # TrueType implied on-curve midpoints between consecutive off-curve points
            qpts = [(p[0] * scale, p[1] * scale) for p in pts]
            p0 = cur[-1]
            if qpts[-1] is None:
                continue
            for idx in range(len(qpts) - 1):
                c1 = qpts[idx]
                if idx < len(qpts) - 2:
                    nxt = qpts[idx + 1]
                    mid = ((c1[0] + nxt[0]) * 0.5, (c1[1] + nxt[1]) * 0.5)
                    cur.extend(_eval_quad(p0, c1, mid, steps=6))
                    p0 = mid
                else:
                    cur.extend(_eval_quad(p0, c1, qpts[-1], steps=6))
                    p0 = qpts[-1]
        elif op == "curveTo":
            if not cur:
                continue
            cpts = [(p[0] * scale, p[1] * scale) for p in pts]
            if len(cpts) == 3:
                cur.extend(_eval_cubic(cur[-1], cpts[0], cpts[1], cpts[2], steps=8))
        elif op in ("closePath", "endPath"):
            if start is not None and len(cur) >= 3:
                contours.append(cur)
            cur = []
            start = None

    if len(cur) >= 3:
        contours.append(cur)

    # Separate outer shells from holes via containment nesting depth (even=solid, odd=hole)
    raw_polys: List[Polygon] = []
    for c in contours:
        try:
            poly = Polygon(c).buffer(0)
            if not poly.is_empty and poly.area > 1e-8:
                if isinstance(poly, MultiPolygon):
                    raw_polys.extend([g for g in poly.geoms if g.area > 1e-8])
                elif isinstance(poly, Polygon):
                    raw_polys.append(poly)
        except Exception:
            continue

    if not raw_polys:
        return []

    raw_polys.sort(key=lambda g: g.area, reverse=True)
    depths = [0] * len(raw_polys)
    for i, pi in enumerate(raw_polys):
        pt = pi.representative_point()
        for j in range(i):
            if raw_polys[j].contains(pt):
                depths[i] += 1

    solids = [raw_polys[i] for i in range(len(raw_polys)) if depths[i] % 2 == 0]
    holes = [raw_polys[i] for i in range(len(raw_polys)) if depths[i] % 2 == 1]

    geom = unary_union(solids)
    if holes:
        geom = geom.difference(unary_union(holes))
    geom = geom.buffer(0)
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return [g for g in geom.geoms if g.area > 1e-8]
    return []


def _triangulate_polygon_2d(poly: Polygon) -> Tuple[np.ndarray, np.ndarray]:
    """Triangulate a 2D shapely Polygon (with holes) via mapbox-earcut."""
    ext = np.asarray(poly.exterior.coords, dtype=np.float64)[:-1]
    rings = [ext]
    for interior in poly.interiors:
        ic = np.asarray(interior.coords, dtype=np.float64)[:-1]
        if len(ic) >= 3:
            rings.append(ic)
    verts_2d = np.vstack(rings)
    ring_ends = np.cumsum([len(r) for r in rings], dtype=np.uint32)
    tri_idx = earcut.triangulate_float64(verts_2d, ring_ends)
    if len(tri_idx) == 0:
        return np.zeros((0, 2)), np.zeros((0, 3), dtype=np.int64)
    return verts_2d, tri_idx.reshape((-1, 3)).astype(np.int64)


def _extrude_polygon_bevelled(
    poly: Polygon,
    *,
    depth: float = 0.08,
    bevel: float = 0.012,
    bevel_steps: int = 3,
) -> Optional[trimesh.Trimesh]:
    """
    Build a true smooth-bevelled 3D extruded mesh from a 2D polygon:
    - Outer full-profile extruded body (middle slab)
    - Smooth quarter-circle multi-step front & back chamfered cap layers
    """
    poly = poly.simplify(min(bevel * 0.15, 0.0015), preserve_topology=True).buffer(0)
    if poly.is_empty:
        return None
    if isinstance(poly, MultiPolygon):
        meshes = [_extrude_polygon_bevelled(g, depth=depth, bevel=bevel, bevel_steps=bevel_steps) for g in poly.geoms]
        valid = [m for m in meshes if m is not None and len(m.faces) > 0]
        return trimesh.util.concatenate(valid) if valid else None

    half_d = depth * 0.5
    eff_bevel = min(bevel, half_d * 0.42)
    # Build Z-slices from -half_d -> +half_d with inset offsets along a smooth quarter-circle arc
    slices: List[Tuple[float, float]] = []  # (z, inset)
    for k in range(bevel_steps, 0, -1):
        ang = (math.pi * 0.5) * (k / bevel_steps)
        inset = eff_bevel * (1.0 - math.cos(ang))
        z_off = eff_bevel * math.sin(ang)
        slices.append((-half_d + eff_bevel - z_off, inset))
    slices.append((-half_d + eff_bevel, 0.0))
    slices.append((half_d - eff_bevel, 0.0))
    for k in range(1, bevel_steps + 1):
        ang = (math.pi * 0.5) * (k / bevel_steps)
        inset = eff_bevel * (1.0 - math.cos(ang))
        z_off = eff_bevel * math.sin(ang)
        slices.append((half_d - eff_bevel + z_off, inset))

    # Deduplicate adjacent slices
    clean_slices: List[Tuple[float, float]] = []
    for z, ins in slices:
        if not clean_slices or abs(z - clean_slices[-1][0]) > 1e-6:
            clean_slices.append((z, ins))

    sub_meshes: List[trimesh.Trimesh] = []

    def add_extruded_slab(p2d: Polygon, z0: float, z1: float, cap_bottom: bool, cap_top: bool) -> None:
        if p2d.is_empty or p2d.area < 1e-8 or z1 <= z0 + 1e-6:
            return
        v2, f2 = _triangulate_polygon_2d(p2d)
        if len(f2) == 0:
            return
        n = len(v2)
        v_bot = np.column_stack([v2, np.full(n, z0)])
        v_top = np.column_stack([v2, np.full(n, z1)])
        verts = np.vstack([v_bot, v_top])
        faces = []
        if cap_top:
            faces.append(f2 + n)
        if cap_bottom:
            faces.append(f2[:, ::-1])

        # Side walls along exterior + interiors
        rings = [np.asarray(p2d.exterior.coords, dtype=np.float64)[:-1]]
        for ir in p2d.interiors:
            ic = np.asarray(ir.coords, dtype=np.float64)[:-1]
            if len(ic) >= 3:
                rings.append(ic)
        idx_off = 0
        wall_faces = []
        for r in rings:
            rn = len(r)
            for i in range(rn):
                j = (i + 1) % rn
                a, b = idx_off + i, idx_off + j
                c, d = n + a, n + b
                wall_faces.append([a, b, d])
                wall_faces.append([a, d, c])
            idx_off += rn
        if wall_faces:
            faces.append(np.asarray(wall_faces, dtype=np.int64))
        m = trimesh.Trimesh(vertices=verts, faces=np.vstack(faces), process=False)
        sub_meshes.append(m)

    # Create smooth stacked bevel frustum layers via buffer(-inset)
    # Build continuous tapered bevel loft for exterior+interiors when topology matches, else clean stepped slabs
    for idx in range(len(clean_slices) - 1):
        z0, ins0 = clean_slices[idx]
        z1, ins1 = clean_slices[idx + 1]
        ins_mid = (ins0 + ins1) * 0.5
        p_layer = poly.buffer(-ins_mid, join_style=1).buffer(0) if ins_mid > 1e-6 else poly
        if p_layer.is_empty:
            p_layer = poly.buffer(-min(ins_mid * 0.4, 0.002), join_style=1).buffer(0)
        if p_layer.is_empty:
            continue
        polys_l = list(p_layer.geoms) if isinstance(p_layer, MultiPolygon) else [p_layer]
        for pl in polys_l:
            add_extruded_slab(
                pl,
                z0,
                z1,
                cap_bottom=(idx == 0),
                cap_top=(idx == len(clean_slices) - 2),
            )
            # Also add tiny horizontal bevel shelf caps between steps for watertight specular highlights
            if idx > 0:
                add_extruded_slab(pl, z0 - 1e-5, z0 + 1e-5, cap_bottom=True, cap_top=True)

    if not sub_meshes:
        return None
    out = trimesh.util.concatenate(sub_meshes)
    _safe_fix_normals(out)
    return out


def build_bevelled_text_ring(
    text: str,
    *,
    font_hint: str = "Open Sans Bold",
    ring_radius: float = 1.24,
    letter_height: float = 0.24,
    depth: float = 0.085,
    bevel: float = 0.014,
    y_center: float = 1.08,
    materials_cycle: Optional[List[str]] = None,
    ring_mode: bool = True,
    facing_deg: float = 0.0,
    tilt_x_deg: float = 0.0,
) -> trimesh.Scene:
    """
    Build real smooth-bevelled 3D extruded typography in Open Sans Bold (or any font),
    either wrapped seamlessly around a 360° circular ring OR arched horizontally,
    with alternating polished reflective PBR metals (chrome, brushed steel, 24k gold).
    """
    font_path = find_font_path(font_hint)
    tt = TTFont(str(font_path))
    cmap = tt.getBestCmap() or {}
    hmtx = tt["hmtx"].metrics
    upm = float(tt["head"].unitsPerEm or 2048)

    clean_text = (text or "SPRAY.LAND").strip()
    if ring_mode and not clean_text.endswith(" "):
        clean_text = clean_text + "  ·  "

    # Auto-tune letter height slightly in ring mode so the full phrase fills ~92% of the circle gracefully
    raw_adv_units = 0.0
    for ch in clean_text:
        gname = cmap.get(ord(ch))
        adv_u = hmtx.get(gname, (int(upm * 0.35), 0))[0] if gname else int(upm * 0.35)
        raw_adv_units += float(adv_u) * 1.08
    if ring_mode and raw_adv_units > 100.0:
        target_arc = 2.0 * math.pi * float(ring_radius) * 0.94
        ideal_scale = target_arc / raw_adv_units
        ideal_h = ideal_scale * (upm * 0.72)
        eff_letter_h = max(0.17, min(0.32, ideal_h))
    else:
        eff_letter_h = float(letter_height)

    # Scale so capital letters equal exact `eff_letter_h` in meters
    scale = eff_letter_h / (upm * 0.72)

    mat_names = materials_cycle or ["chrome", "gold", "brushed_steel"]
    glyph_entries: List[Tuple[str, float, Optional[trimesh.Trimesh]]] = []
    total_adv = 0.0

    for ch in clean_text:
        gname = cmap.get(ord(ch))
        adv_units = hmtx.get(gname, (int(upm * 0.35), 0))[0] if gname else int(upm * 0.35)
        adv_m = float(adv_units) * scale * 1.08  # airy tracking for bevel reflections
        mesh: Optional[trimesh.Trimesh] = None
        if gname and ch.strip():
            polys = _glyph_to_polygons(tt, gname, scale)
            parts = [_extrude_polygon_bevelled(p, depth=depth, bevel=bevel, bevel_steps=3) for p in polys]
            valid = [m for m in parts if m is not None and len(m.faces) > 0]
            if valid:
                mesh = trimesh.util.concatenate(valid)
        glyph_entries.append((ch, adv_m, mesh))
        total_adv += adv_m

    # Ensure ring never squeezes characters even on very long strings
    eff_radius = float(ring_radius)
    if ring_mode and total_adv > 0.1:
        min_radius = (total_adv / (2.0 * math.pi)) * 1.05
        eff_radius = max(eff_radius, min_radius)

    # Group letters by PBR material so glTF stays <= 8 materials!
    buckets: Dict[str, List[trimesh.Trimesh]] = {}
    cursor_x = 0.0
    word_idx = 0
    tilt_rad = math.radians(tilt_x_deg)
    rot_tilt = trimesh.transformations.rotation_matrix(tilt_rad, [1, 0, 0]) if abs(tilt_rad) > 1e-4 else None
    rot_face = trimesh.transformations.rotation_matrix(math.radians(facing_deg), [0, 1, 0]) if abs(facing_deg) > 1e-4 else None

    for ch, adv_m, mesh in glyph_entries:
        if ch == " ":
            word_idx += 1
        if mesh is not None:
            m = mesh.copy()
            cx = adv_m * 0.5
            verts = m.vertices.copy()
            verts[:, 0] -= cx
            verts[:, 1] -= eff_letter_h * 0.45

            if ring_mode:
                # Start first ~55% of the phrase right across the FRONT (+Z) facing pedestrian traffic!
                s_pos = cursor_x + cx + verts[:, 0]
                theta = (s_pos / eff_radius) - (total_adv * 0.34 / eff_radius)
                r_local = eff_radius + verts[:, 2]
                nx = r_local * np.sin(theta)
                ny = verts[:, 1]
                nz = r_local * np.cos(theta)
                m.vertices = np.column_stack([nx, ny, nz])
                if rot_tilt is not None:
                    m.apply_transform(rot_tilt)
                if rot_face is not None:
                    m.apply_transform(rot_face)
                m.apply_translation([0.0, y_center, 0.0])
            else:
                nx = (cursor_x + cx + verts[:, 0]) - total_adv * 0.5
                ny = verts[:, 1]
                nz = verts[:, 2]
                m.vertices = np.column_stack([nx, ny, nz])
                if rot_face is not None:
                    m.apply_transform(rot_face)
                m.apply_translation([0.0, y_center, 0.0])

            _safe_fix_normals(m)
            mname = mat_names[word_idx % len(mat_names)]
            buckets.setdefault(mname, []).append(m)

        cursor_x += adv_m

    scene = trimesh.Scene()
    for mname, mlist in buckets.items():
        merged = trimesh.util.concatenate(mlist)
        merged.visual = trimesh.visual.TextureVisuals(material=make_pbr_material(mname))
        nm = f"text_{mname}"
        scene.add_geometry(merged, geom_name=nm, node_name=nm)

    # Subtle sleek metallic ring rails above & below the circular typography to unify the halo
    if ring_mode:
        for rail_i, (y_off, rail_mat) in enumerate([(eff_letter_h * 0.62, "gold"), (-eff_letter_h * 0.62, "chrome")]):
            tor = trimesh.creation.torus(major_radius=eff_radius - depth * 0.32, minor_radius=0.016, major_sections=72, minor_sections=12)
            # trimesh torus lies in XY plane -> rotate 90° around X so it lies horizontally in XZ!
            tor.apply_transform(trimesh.transformations.rotation_matrix(math.pi * 0.5, [1, 0, 0]))
            tor.apply_translation([0.0, y_off, 0.0])
            if rot_tilt is not None:
                tor.apply_transform(rot_tilt)
            if rot_face is not None:
                tor.apply_transform(rot_face)
            tor.apply_translation([0.0, y_center, 0.0])
            tor.visual = trimesh.visual.TextureVisuals(material=make_pbr_material(rail_mat))
            nm = f"ring_rail_{rail_i}"
            scene.add_geometry(tor, geom_name=nm, node_name=nm)

    return scene


# ---------------------------------------------------------------------------
# High-Detail Authentic Double-Sided 3D Relief Coin / Medallion Builder
# ---------------------------------------------------------------------------

def generate_venice_concept_image(
    prompt: str,
    *,
    width: int = 1024,
    height: int = 1024,
    model: str = "flux-3-image",
) -> Optional[Image.Image]:
    """Generate crisp studio artwork using Venice's live image models on the existing M-tier key."""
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


def _procedural_coin_face_fallback(subject: str, size: int = 768) -> Image.Image:
    """Clean metallic gold embossed fallback coin artwork if Venice image API is offline."""
    img = Image.new("RGBA", (size, size), (242, 194, 68, 255))
    draw = ImageDraw.Draw(img)
    cx, cy = size // 2, size // 2
    r = int(size * 0.48)
    # Outer raised rim & inner medallion rings
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(246, 200, 74, 255), outline=(255, 232, 138, 255), width=22)
    r2 = int(size * 0.41)
    draw.ellipse([cx - r2, cy - r2, cx + r2, cy + r2], fill=(215, 162, 42, 255), outline=(255, 224, 118, 255), width=8)
    r3 = int(size * 0.30)
    draw.ellipse([cx - r3, cy - r3, cx + r3, cy + r3], fill=(248, 206, 86, 255), outline=(175, 128, 28, 255), width=6)
    # Bold central emblem ("Ð" for Dogecoin or first initial)
    emblem = "Ð" if "doge" in subject.lower() else (subject.strip()[:1].upper() or "S")
    try:
        from PIL import ImageFont
        font = ImageFont.truetype(str(find_font_path("Open Sans Bold")), int(size * 0.34))
    except Exception:
        from PIL import ImageFont
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), emblem, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text((cx - tw // 2, cy - th // 2 - 14), emblem, fill=(255, 244, 185, 255), font=font)
    return img


def build_double_sided_relief_coin(
    subject: str = "authentic Dogecoin Shiba Inu emblem",
    *,
    radius: float = 0.78,
    thickness: float = 0.14,
    relief_depth: float = 0.032,
    y_center: float = 1.25,
    facing_deg: float = 0.0,
    front_img: Optional[Image.Image] = None,
    back_img: Optional[Image.Image] = None,
    use_venice_art: bool = True,
    rings: int = 44,
    sectors: int = 96,
) -> trimesh.Scene:
    """
    Build a high-detail double-sided 3D metallic coin with:
    - True 3D relief heightfield displacement on BOTH front and back faces
    - Crisp circular UV-mapped metallic gold albedo texture from Venice `flux-3-image`
    - Authentic 96-groove reeded metallic edge rim
    """
    if use_venice_art and (front_img is None or back_img is None):
        from concurrent.futures import ThreadPoolExecutor

        front_prompt = (
            f"Centered orthographic straight-on macro studio photograph of the front obverse face of a solid 24k polished gold coin featuring {subject}, "
            "crisp high-relief engraved Shiba Inu doge portrait and bold D symbol with crossbar, raised coin rim filling exact circular frame, "
            "even flat studio lighting, zero perspective tilt, clean dark background outside coin edge"
            if "doge" in subject.lower()
            else f"Centered orthographic straight-on macro studio photo of the front face of a solid 24k gold commemorative coin featuring {subject}, "
                 "crisp high-relief engraving, raised rim filling exact circle, flat even lighting, dark background outside edge"
        )
        back_prompt = (
            "Centered orthographic straight-on macro studio photograph of the reverse back face of an authentic 24k gold Dogecoin coin, "
            "large engraved bold letter D with a horizontal crossbar in the exact center, surrounded by crisp concentric minting rings and laurel stars along the raised circular border, "
            "high-relief gold coin engraving, zero perspective tilt, even flat studio lighting, dark background outside coin edge"
            if "doge" in subject.lower()
            else f"Centered orthographic straight-on macro studio photo of the reverse back face of a 24k gold commemorative coin for {subject}, "
                 "bold engraved emblem and concentric laurel border, raised rim, even lighting, dark background"
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_fut = pool.submit(generate_venice_concept_image, front_prompt, width=1024, height=1024) if front_img is None else None
            b_fut = pool.submit(generate_venice_concept_image, back_prompt, width=1024, height=1024) if back_img is None else None
            if f_fut is not None:
                front_img = f_fut.result()
            if b_fut is not None:
                back_img = b_fut.result()

    if front_img is None:
        front_img = _procedural_coin_face_fallback(subject)
    if back_img is None:
        back_img = front_img.copy()

    def _prep_coin_tex(im: Image.Image, px: int = 512) -> Tuple[Image.Image, np.ndarray]:
        sq = ImageOps.fit(im.convert("RGB"), (px, px), method=Image.Resampling.LANCZOS)
        # Light trim (1.5%) to cleanly hug the circular minted rim without clipping it
        pad = int(px * 0.015)
        sq = sq.crop((pad, pad, px - pad, px - pad)).resize((px, px), Image.Resampling.LANCZOS)
        # Silky Gaussian smooth on heightfield prevents sharp triangle faceting on fur/whiskers while keeping crisp minted relief
        gray = sq.convert("L").filter(ImageFilter.GaussianBlur(radius=2.6))
        hmap = np.asarray(gray, dtype=np.float64) / 255.0
        lo, hi = np.percentile(hmap, 10), np.percentile(hmap, 94)
        hmap = np.clip((hmap - lo) / max(hi - lo, 0.10), 0.0, 1.0)
        return sq, hmap

    f_tex, f_hmap = _prep_coin_tex(front_img)
    b_tex, b_hmap = _prep_coin_tex(back_img)

    def _build_face_mesh(hmap: np.ndarray, tex: Image.Image, sign_z: float) -> trimesh.Trimesh:
        px = hmap.shape[0]
        verts: List[List[float]] = []
        uvs: List[List[float]] = []
        # Center vertex
        hc = float(hmap[px // 2, px // 2])
        verts.append([0.0, 0.0, sign_z * (thickness * 0.5 + hc * relief_depth)])
        uvs.append([0.5, 0.5])

        for ri in range(1, rings + 1):
            frac = ri / rings
            r_cur = radius * frac
            # Raised outer coin rim lip near frac > 0.90
            rim_boost = 0.018 if frac >= 0.90 else 0.0
            for si in range(sectors):
                ang = 2.0 * math.pi * si / sectors
                x = r_cur * math.cos(ang)
                y = r_cur * math.sin(ang)
                # UV coordinate: trimesh expects OpenGL convention (V=0 bottom, V=1 top) and
                # automatically flips V -> 1-V to glTF 2.0 (V=0 top, V=1 bottom) during .glb export.
                u = 0.5 + (0.48 * frac * math.cos(ang)) * (1.0 if sign_z > 0 else -1.0)
                v = 0.5 + 0.48 * frac * math.sin(ang)
                ix = max(0, min(px - 1, int(round(u * (px - 1)))))
                iy = max(0, min(px - 1, int(round((1.0 - v) * (px - 1)))))
                h = float(hmap[iy, ix])
                z = sign_z * (thickness * 0.5 + h * relief_depth + rim_boost)
                verts.append([x, y, z])
                uvs.append([u, v])

        faces: List[List[int]] = []
        # Inner fan around center vertex 0
        for si in range(sectors):
            a = 1 + si
            b = 1 + ((si + 1) % sectors)
            faces.append([0, a, b] if sign_z > 0 else [0, b, a])
        # Concentric rings
        for ri in range(1, rings):
            row0 = 1 + (ri - 1) * sectors
            row1 = 1 + ri * sectors
            for si in range(sectors):
                s2 = (si + 1) % sectors
                a, b = row0 + si, row0 + s2
                c, d = row1 + si, row1 + s2
                if sign_z > 0:
                    faces.append([a, c, d])
                    faces.append([a, d, b])
                else:
                    faces.append([a, d, c])
                    faces.append([a, b, d])

        m = trimesh.Trimesh(vertices=np.asarray(verts, dtype=np.float64), faces=np.asarray(faces, dtype=np.int64), process=False)
        m.visual = trimesh.visual.TextureVisuals(
            uv=np.asarray(uvs, dtype=np.float64),
            material=make_pbr_material(
                "coin_gold_front" if sign_z > 0 else "coin_gold_back",
                {"metallicFactor": 0.92, "roughnessFactor": 0.20},
                texture=tex,
            ),
        )
        _safe_fix_normals(m)
        return m

    # Build authentic reeded edge rim (subtle ridges around coin circumference)
    edge_segs = sectors * 2
    e_verts = []
    e_faces = []
    hz = thickness * 0.5 + 0.018
    for i in range(edge_segs):
        ang = 2.0 * math.pi * i / edge_segs
        r_e = radius + (0.008 if i % 2 == 0 else -0.004)
        e_verts.append([r_e * math.cos(ang), r_e * math.sin(ang), -hz])
        e_verts.append([r_e * math.cos(ang), r_e * math.sin(ang), hz])
    for i in range(edge_segs):
        j = (i + 1) % edge_segs
        a, b = 2 * i, 2 * i + 1
        c, d = 2 * j, 2 * j + 1
        e_faces.append([a, c, d])
        e_faces.append([a, d, b])
    edge_mesh = trimesh.Trimesh(vertices=np.asarray(e_verts), faces=np.asarray(e_faces), process=False)
    edge_mesh.visual = trimesh.visual.TextureVisuals(material=make_pbr_material("gold"))
    _safe_fix_normals(edge_mesh)

    front_m = _build_face_mesh(f_hmap, f_tex, +1.0)
    back_m = _build_face_mesh(b_hmap, b_tex, -1.0)

    scene = trimesh.Scene()
    rot_m = trimesh.transformations.rotation_matrix(math.radians(facing_deg), [0, 1, 0])
    trans_m = trimesh.transformations.translation_matrix([0.0, y_center, 0.0])
    xf = trans_m @ rot_m

    for name, gm in [("coin_front", front_m), ("coin_back", back_m), ("coin_reeded_rim", edge_mesh)]:
        gm.apply_transform(xf)
        scene.add_geometry(gm, geom_name=name, node_name=name)
    return scene


def _create_tapered_square_frustum(w_bot: float, w_top: float, y0: float, y1: float) -> trimesh.Trimesh:
    """Create a watertight 4-sided tapered obelisk shaft (half-widths w_bot at y0, w_top at y1)."""
    verts = np.array([
        [-w_bot, y0, -w_bot],  # 0
        [ w_bot, y0, -w_bot],  # 1
        [ w_bot, y0,  w_bot],  # 2
        [-w_bot, y0,  w_bot],  # 3
        [-w_top, y1, -w_top],  # 4
        [ w_top, y1, -w_top],  # 5
        [ w_top, y1,  w_top],  # 6
        [-w_top, y1,  w_top],  # 7
    ], dtype=np.float64)
    faces = np.array([
        # Bottom (-Y)
        [0, 1, 2], [0, 2, 3],
        # Top (+Y)
        [4, 6, 5], [4, 7, 6],
        # Front (+Z)
        [3, 2, 6], [3, 6, 7],
        # Back (-Z)
        [1, 0, 4], [1, 4, 5],
        # Right (+X)
        [2, 1, 5], [2, 5, 6],
        # Left (-X)
        [0, 3, 7], [0, 7, 4],
    ], dtype=np.int64)
    m = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    _safe_fix_normals(m)
    return m


def _create_square_pyramid(half_w: float, y0: float, y_apex: float) -> trimesh.Trimesh:
    """Create a watertight 4-sided pyramidion apex cap."""
    verts = np.array([
        [-half_w, y0, -half_w],  # 0
        [ half_w, y0, -half_w],  # 1
        [ half_w, y0,  half_w],  # 2
        [-half_w, y0,  half_w],  # 3
        [ 0.0, y_apex, 0.0],     # 4 apex
    ], dtype=np.float64)
    faces = np.array([
        [0, 1, 2], [0, 2, 3],
        [3, 2, 4],
        [1, 0, 4],
        [2, 1, 4],
        [0, 3, 4],
    ], dtype=np.int64)
    m = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    _safe_fix_normals(m)
    return m


def build_stacked_text_obelisk(
    text: str,
    *,
    font_hint: str = "Open Sans Bold",
    total_height_m: float = 12.0,
    no_spacing: bool = True,
    shaft_material: str = "satin_gold",
    text_material: str = "mirror_gold",
    facing_deg: float = 0.0,
) -> trimesh.Scene:
    """
    Build a monumental 4-sided golden obelisk on a stepped pedestal with true vector-extruded
    bevelled vertical stacked typography along ALL 4 tapered faces (zero gap when no_spacing=True)
    and ultra-reflective mirror-gold lettering contrasting sharply against a satin-gold shaft.
    """
    H = max(2.0, float(total_height_m))
    base1_h = H * 0.042
    base2_h = H * 0.040
    collar_h = H * 0.018
    shaft_y0 = base1_h + base2_h + collar_h
    shaft_y1 = H * 0.875
    shaft_h = shaft_y1 - shaft_y0

    w_bot = H * 0.092
    w_top = H * 0.056
    slope_alpha = math.atan2(w_bot - w_top, shaft_h)

    scene = trimesh.Scene()

    # Stepped dark granite/obsidian pedestal + bright gold collar molding
    b1 = _create_tapered_square_frustum(w_bot * 1.72, w_bot * 1.62, 0.0, base1_h)
    b1.visual = trimesh.visual.TextureVisuals(material=make_pbr_material("obsidian"))
    scene.add_geometry(b1, geom_name="obelisk_plinth_lower", node_name="obelisk_plinth_lower")

    b2 = _create_tapered_square_frustum(w_bot * 1.40, w_bot * 1.28, base1_h, base1_h + base2_h)
    b2.visual = trimesh.visual.TextureVisuals(material=make_pbr_material("obsidian"))
    scene.add_geometry(b2, geom_name="obelisk_plinth_upper", node_name="obelisk_plinth_upper")

    collar = _create_tapered_square_frustum(w_bot * 1.16, w_bot * 1.03, base1_h + base2_h, shaft_y0)
    collar.visual = trimesh.visual.TextureVisuals(material=make_pbr_material("mirror_cap_gold"))
    scene.add_geometry(collar, geom_name="obelisk_collar", node_name="obelisk_collar")

    # Main tapered satin-gold shaft
    shaft = _create_tapered_square_frustum(w_bot, w_top, shaft_y0, shaft_y1)
    shaft.visual = trimesh.visual.TextureVisuals(material=make_pbr_material(shaft_material))
    scene.add_geometry(shaft, geom_name="obelisk_shaft", node_name="obelisk_shaft")

    # Subtle bright mirror-gold cornice ring under the pyramidion
    neck_h = H * 0.010
    neck = _create_tapered_square_frustum(w_top * 1.06, w_top * 1.06, shaft_y1 - neck_h * 0.5, shaft_y1 + neck_h * 0.5)
    neck.visual = trimesh.visual.TextureVisuals(material=make_pbr_material("mirror_cap_gold"))
    scene.add_geometry(neck, geom_name="obelisk_neck_trim", node_name="obelisk_neck_trim")

    # Reflective pyramidion cap
    cap = _create_square_pyramid(w_top, shaft_y1, H)
    cap.visual = trimesh.visual.TextureVisuals(material=make_pbr_material("mirror_cap_gold"))
    scene.add_geometry(cap, geom_name="obelisk_pyramidion", node_name="obelisk_pyramidion")

    # Stacked vertical letters along ALL 4 tapered faces
    raw_letters = (text or "OBELISK").strip().upper()
    if no_spacing:
        chars = [ch for ch in raw_letters if not ch.isspace()]
    else:
        chars = list(raw_letters)

    if chars:
        font_path = find_font_path(font_hint)
        tt = TTFont(str(font_path))
        cmap = tt.getBestCmap() or {}
        upm = float(tt["head"].unitsPerEm or 2048)

        y_top = shaft_y1 - shaft_h * 0.045
        y_bot = shaft_y0 + shaft_h * 0.045
        span = y_top - y_bot
        n = len(chars)
        # Zero vertical gap when no_spacing=True: each letter fills 100.4% of its slot so glyphs kiss cleanly!
        slot_h = span / max(1, n)
        glyph_target_h = slot_h * (1.004 if no_spacing else 0.86)
        extrude_depth = max(0.025, H * 0.0085)
        bevel_sz = extrude_depth * 0.22

        # Cache unit-scale polygons per unique character so all 64 letters build rapidly
        poly_cache: Dict[str, Tuple[List[Any], Tuple[float, float, float, float]]] = {}
        unit_scale = 1.0 / upm
        for ch in set(chars):
            if ch.isspace():
                continue
            gname = cmap.get(ord(ch))
            if not gname:
                continue
            polys = _glyph_to_polygons(tt, gname, unit_scale)
            if not polys:
                continue
            xs0 = min(p.bounds[0] for p in polys)
            ys0 = min(p.bounds[1] for p in polys)
            xs1 = max(p.bounds[2] for p in polys)
            ys1 = max(p.bounds[3] for p in polys)
            poly_cache[ch] = (polys, (xs0, ys0, xs1, ys1))

        # Build ONE front (+Z) column of bevelled 3D glyphs flush against the tapered face,
        # then rotate cleanly to 0°, 90°, 180°, 270° around Y!
        front_glyphs: List[trimesh.Trimesh] = []
        tilt_xf = trimesh.transformations.rotation_matrix(-slope_alpha, [1, 0, 0])

        for idx, ch in enumerate(chars):
            entry = poly_cache.get(ch)
            if not entry:
                continue
            polys, (gx0, gy0, gx1, gy1) = entry
            gh = max(1e-5, gy1 - gy0)
            gw = max(1e-5, gx1 - gx0)

            yc = y_top - (idx + 0.5) * slot_h
            t_y = (yc - shaft_y0) / shaft_h
            half_w_here = w_bot + (w_top - w_bot) * t_y

            # Match exact vertical slot height so stacked letters touch seamlessly with zero spacing
            sy = glyph_target_h / gh
            max_w_allowed = half_w_here * 1.44
            sx = min(sy, max_w_allowed / gw)

            parts = []
            for p in polys:
                from shapely import affinity
                p_centered = affinity.translate(p, xoff=-(gx0 + gx1) * 0.5, yoff=-(gy0 + gy1) * 0.5)
                p_scaled = affinity.scale(p_centered, xfact=sx, yfact=sy, origin=(0.0, 0.0))
                gm = _extrude_polygon_bevelled(p_scaled, depth=extrude_depth, bevel=bevel_sz, bevel_steps=1)
                if gm is not None and len(gm.faces) > 0:
                    parts.append(gm)
            if not parts:
                continue
            gmesh = trimesh.util.concatenate(parts)
            # Embed back ~28% into the obelisk shaft so zero floating gap on the sloped face
            gmesh.apply_translation([0.0, 0.0, extrude_depth * 0.22])
            gmesh.apply_transform(tilt_xf)
            gmesh.apply_translation([0.0, yc, half_w_here])
            front_glyphs.append(gmesh)

        if front_glyphs:
            one_side = trimesh.util.concatenate(front_glyphs)
            all_sides = []
            for deg in (0, 90, 180, 270):
                sm = one_side.copy()
                if deg != 0:
                    sm.apply_transform(trimesh.transformations.rotation_matrix(math.radians(deg), [0, 1, 0]))
                all_sides.append(sm)
            merged_text = trimesh.util.concatenate(all_sides)
            merged_text.visual = trimesh.visual.TextureVisuals(material=make_pbr_material(text_material))
            scene.add_geometry(merged_text, geom_name="obelisk_text_all_sides", node_name="obelisk_text_all_sides")

    if abs(facing_deg) > 1e-4:
        scene.apply_transform(trimesh.transformations.rotation_matrix(math.radians(facing_deg), [0, 1, 0]))
    return scene


def build_flat_sign_panel(
    text: str,
    *,
    font_hint: str = "Open Sans Bold",
    width_m: float = 3.6,
    height_m: float = 2.6,
    thickness_m: float = 0.16,
    double_sided: bool = False,
    frame_material: str = "brushed_steel",
    board_material: str = "white",
    text_material: str = "obsidian",
    facing_deg: float = 0.0,
) -> trimesh.Scene:
    """
    Build a crisp framed rectangular architectural 3D sign / billboard / marquee panel with
    bevelled outer frame, clean backing plate, and raised multi-line Open Sans Bold 3D text.
    """
    import textwrap as _tw
    from shapely import affinity

    W = max(0.8, float(width_m))
    H = max(0.6, float(height_m))
    T = max(0.06, float(thickness_m))
    border = max(0.08, min(W, H) * 0.055)
    y_mid = H * 0.5

    scene = trimesh.Scene()

    # Main clean backing board
    board = trimesh.creation.box(extents=[W - border * 1.1, H - border * 1.1, T * 0.72])
    board.apply_translation([0.0, y_mid, 0.0])
    board.visual = trimesh.visual.TextureVisuals(material=make_pbr_material(board_material))
    scene.add_geometry(board, geom_name="sign_board", node_name="sign_board")

    # 4-piece raised bevelled metallic perimeter frame
    top_bar = trimesh.creation.box(extents=[W, border, T])
    top_bar.apply_translation([0.0, H - border * 0.5, 0.0])
    bot_bar = trimesh.creation.box(extents=[W, border, T])
    bot_bar.apply_translation([0.0, border * 0.5, 0.0])
    left_bar = trimesh.creation.box(extents=[border, H, T])
    left_bar.apply_translation([-W * 0.5 + border * 0.5, y_mid, 0.0])
    right_bar = trimesh.creation.box(extents=[border, H, T])
    right_bar.apply_translation([W * 0.5 - border * 0.5, y_mid, 0.0])
    frame = trimesh.util.concatenate([top_bar, bot_bar, left_bar, right_bar])
    frame.visual = trimesh.visual.TextureVisuals(material=make_pbr_material(frame_material))
    scene.add_geometry(frame, geom_name="sign_frame", node_name="sign_frame")

    raw_txt = (text or "SPRAY.LAND").strip()
    if "|" in raw_txt:
        lines = [ln.strip() for ln in raw_txt.split("|") if ln.strip()][:5]
    elif "\n" in raw_txt:
        lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()][:5]
    else:
        wrap_w = max(8, min(16, int(round(len(raw_txt) / 2.2)))) if len(raw_txt) > 12 else 18
        lines = _tw.wrap(raw_txt, width=wrap_w)[:5] or [raw_txt[:24]]

    font_path = find_font_path(font_hint)
    tt = TTFont(str(font_path))
    cmap = tt.getBestCmap() or {}
    hmtx = tt["hmtx"].metrics
    upm = float(tt["head"].unitsPerEm or 2048)

    inner_w = (W - border * 2.4) * 0.88
    inner_h = (H - border * 2.4) * 0.84
    row_h = inner_h / max(1, len(lines))
    extrude_d = max(0.025, T * 0.30)
    bevel_d = extrude_d * 0.18
    unit_scale = 1.0 / upm

    front_meshes: List[trimesh.Trimesh] = []
    for li, ln in enumerate(lines):
        # Compute unscaled line advance width
        advs = []
        for ch in ln:
            gname = cmap.get(ord(ch))
            au = hmtx.get(gname, (int(upm * 0.35), 0))[0] if gname else int(upm * 0.35)
            advs.append((ch, gname, float(au) * unit_scale * 1.04))
        total_u = max(0.1, sum(a[2] for a in advs))
        scale_h = (row_h * 0.64) / 0.72
        scale_w = inner_w / total_u
        sc = min(scale_h, scale_w)

        yc = (y_mid + inner_h * 0.5) - (li + 0.5) * row_h
        cursor_x = -total_u * sc * 0.5
        for ch, gname, adv_u in advs:
            adv_m = adv_u * sc
            if gname and ch.strip():
                polys = _glyph_to_polygons(tt, gname, sc * unit_scale)
                for p in polys:
                    p_pos = affinity.translate(p, xoff=cursor_x, yoff=yc - sc * 0.36)
                    gm = _extrude_polygon_bevelled(p_pos, depth=extrude_d, bevel=bevel_d, bevel_steps=1)
                    if gm is not None and len(gm.faces) > 0:
                        front_meshes.append(gm)
            cursor_x += adv_m

    if front_meshes:
        front_txt = trimesh.util.concatenate(front_meshes)
        front_txt.apply_translation([0.0, 0.0, T * 0.36])
        if double_sided:
            back_txt = front_txt.copy()
            back_txt.apply_transform(trimesh.transformations.rotation_matrix(math.pi, [0, 1, 0]))
            all_txt = trimesh.util.concatenate([front_txt, back_txt])
        else:
            all_txt = front_txt
        all_txt.visual = trimesh.visual.TextureVisuals(material=make_pbr_material(text_material))
        scene.add_geometry(all_txt, geom_name="sign_text", node_name="sign_text")

    if abs(facing_deg) > 1e-4:
        scene.apply_transform(trimesh.transformations.rotation_matrix(math.radians(facing_deg), [0, 1, 0]))
    return scene


def _load_rgba_image(img_or_path: Any, *, max_side: int = 1280) -> Image.Image:
    if isinstance(img_or_path, (str, Path)):
        im = Image.open(str(img_or_path)).convert("RGBA")
    elif isinstance(img_or_path, Image.Image):
        im = img_or_path.convert("RGBA")
    else:
        raise TypeError("Expected PIL.Image.Image or path to an image file.")
    w, h = im.size
    longest = max(w, h)
    if longest > max_side > 0:
        sc = max_side / float(longest)
        im = im.resize((max(16, int(round(w * sc))), max(16, int(round(h * sc)))), Image.Resampling.LANCZOS)
    return im


def build_textured_sign_panel(
    front_img: Any,
    *,
    back_img: Any = None,
    width_m: Optional[float] = None,
    height_m: float = 4.2,
    thickness_m: float = 0.14,
    double_sided: bool = False,
    frame_material: str = "matte_teal",
    back_material: str = "white",
    border_m: Optional[float] = None,
    facing_deg: float = 0.0,
    max_texture_px: int = 1280,
) -> trimesh.Scene:
    """
    Build an upright, grounded (Y=0), front-facing (+Z) framed 3D billboard / poster / ad sign
    panel with crisp unshared UV-mapped front (and optional back) artwork quads.

    Guarantees exact glTF 2.0 orientation through `trimesh.export('glb')`:
      - Supplies OpenGL UVs (`V=0` bottom, `V=1` top) so trimesh's automatic `V -> 1-V` export
        produces upright glTF 2.0 UVs (`V=0` top, `V=1` bottom) with ZERO double-flip!
      - Front quad (+Z) and back quad (-Z) both read upright and left-to-right from outside.
      - Uses separate untextured backing + 4-bar perimeter frame so side edges never smear UVs.
    """
    f_tex = _load_rgba_image(front_img, max_side=max_texture_px)
    b_tex = _load_rgba_image(back_img, max_side=max_texture_px) if back_img is not None else (f_tex if double_sided else None)

    H = max(0.5, float(height_m))
    if width_m is not None and float(width_m) > 0:
        W = max(0.5, float(width_m))
    else:
        aspect = float(f_tex.width) / max(1.0, float(f_tex.height))
        W = max(0.5, round(H * aspect, 3))
    T = max(0.05, float(thickness_m))
    border = max(0.03, float(border_m)) if border_m is not None else max(0.05, min(W, H) * 0.028)
    border = min(border, min(W, H) * 0.22)
    y_mid = H * 0.5

    inner_w = max(0.2, W - border * 1.85)
    inner_h = max(0.2, H - border * 1.85)
    hw = inner_w * 0.5
    y0 = y_mid - inner_h * 0.5
    y1 = y_mid + inner_h * 0.5
    core_t = T * 0.72
    zf = core_t * 0.5 + 0.004

    scene = trimesh.Scene()

    # Solid untextured backing board
    board = trimesh.creation.box(extents=[W - border * 1.1, H - border * 1.1, core_t])
    board.apply_translation([0.0, y_mid, 0.0])
    board.visual = trimesh.visual.TextureVisuals(material=make_pbr_material(back_material))
    scene.add_geometry(board, geom_name="sign_backing", node_name="sign_backing")

    # 4-bar perimeter frame (clean untextured edges, grounded cleanly at Y=0)
    top_bar = trimesh.creation.box(extents=[W, border, T])
    top_bar.apply_translation([0.0, H - border * 0.5, 0.0])
    bot_bar = trimesh.creation.box(extents=[W, border, T])
    bot_bar.apply_translation([0.0, border * 0.5, 0.0])
    left_bar = trimesh.creation.box(extents=[border, H, T])
    left_bar.apply_translation([-W * 0.5 + border * 0.5, y_mid, 0.0])
    right_bar = trimesh.creation.box(extents=[border, H, T])
    right_bar.apply_translation([W * 0.5 - border * 0.5, y_mid, 0.0])
    frame = trimesh.util.concatenate([top_bar, bot_bar, left_bar, right_bar])
    frame.visual = trimesh.visual.TextureVisuals(material=make_pbr_material(frame_material))
    scene.add_geometry(frame, geom_name="sign_frame", node_name="sign_frame")

    def _make_poster_mat(mat_name: str, tex_im: Image.Image) -> trimesh.visual.material.PBRMaterial:
        return trimesh.visual.material.PBRMaterial(
            name=mat_name,
            baseColorTexture=tex_im,
            baseColorFactor=[1.0, 1.0, 1.0, 1.0],
            metallicFactor=0.0,
            roughnessFactor=0.82,
            doubleSided=False,
        )

    # Front (+Z) poster quad — CCW outward normal (0, 0, +1), OpenGL V=0 bottom -> V=1 top
    f_verts = np.array(
        [
            [-hw, y0,  zf],  # bottom-left
            [ hw, y0,  zf],  # bottom-right
            [ hw, y1,  zf],  # top-right
            [-hw, y1,  zf],  # top-left
        ],
        dtype=np.float64,
    )
    f_faces = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int64)
    f_uv = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=np.float64)
    front_quad = trimesh.Trimesh(vertices=f_verts, faces=f_faces, process=False)
    front_quad.visual = trimesh.visual.TextureVisuals(uv=f_uv, material=_make_poster_mat("sign_front_art", f_tex))
    scene.add_geometry(front_quad, geom_name="sign_front_art", node_name="sign_front_art")

    # Optional Back (-Z) poster quad — CCW outward normal (0, 0, -1), upright & left-to-right from -Z
    if b_tex is not None:
        b_verts = np.array(
            [
                [ hw, y0, -zf],  # viewer's bottom-left from -Z
                [-hw, y0, -zf],  # viewer's bottom-right from -Z
                [-hw, y1, -zf],  # viewer's top-right from -Z
                [ hw, y1, -zf],  # viewer's top-left from -Z
            ],
            dtype=np.float64,
        )
        b_faces = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int64)
        b_uv = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=np.float64)
        back_quad = trimesh.Trimesh(vertices=b_verts, faces=b_faces, process=False)
        back_quad.visual = trimesh.visual.TextureVisuals(uv=b_uv, material=_make_poster_mat("sign_back_art", b_tex))
        scene.add_geometry(back_quad, geom_name="sign_back_art", node_name="sign_back_art")

    if abs(facing_deg) > 1e-4:
        scene.apply_transform(trimesh.transformations.rotation_matrix(math.radians(facing_deg), [0, 1, 0]))
    return scene


# ---------------------------------------------------------------------------
# Smart Prompt Parser -> Precision Composite Scene (.glb)
# ---------------------------------------------------------------------------

def parse_typography_and_coin_intent(prompt: str) -> Dict[str, Any]:
    """Extract exact text string, font, obelisk/sign/ring/flat mode, metals, and coin/medallion subject."""
    p = (prompt or "").strip()
    low = p.lower()

    # Extract quoted text reading '...' or "..."
    quoted = ""
    for pat in [
        r"(?:reading|saying|text|reads)\s+['\"]([^'\"]{2,90})['\"]",
        r"['\"]([^'\"]{3,90})['\"]",
    ]:
        m = re.search(pat, p, flags=re.IGNORECASE)
        if m:
            quoted = m.group(1).strip()
            break

    has_obelisk = bool(re.search(r"\b(obelisk|obilisk|obelisque|pillar monument)\b", low))
    has_sign = (not has_obelisk) and bool(
        re.search(r"\b(signs?|signboards?|billboards?|marquees?|ad\s+panels?|posters?|plaques?|banners?)\b", low)
    )
    double_sided = bool(re.search(r"\b(double[\s\-]?sided|two[\s\-]?sided|both sides)\b", low))
    stacked_vertical = any(k in low for k in ("stack", "vertical", "each side", "all 4 sides", "all four sides"))
    no_spacing = any(k in low for k in ("no spacing", "no space", "zero spacing", "touching"))
    has_text = bool(quoted) or any(k in low for k in ("extruded text", "3d text", "typography", "text ring", "lettering"))
    is_ring = (not has_obelisk) and (not has_sign) and bool(re.search(r"\b(ring|circling|halo|orbit)\b", low))
    # Strict word-boundary matching so domains like "coinbase.com" or "bitcoin" NEVER falsely build a coin!
    has_coin = (not has_obelisk) and (not has_sign) and bool(
        re.search(r"\b(coins?|dogecoins?|medallions?|tokens?|emblems?|badges?)\b", low)
    )

    # Detect requested metallic materials in order
    metals: List[str] = []
    if "chrome" in low:
        metals.append("chrome")
    if "gold" in low:
        metals.append("gold")
    if "brushed steel" in low or "steel" in low or "silver" in low:
        metals.append("brushed_steel")
    if "rose gold" in low:
        metals.append("rose_gold")
    if "neon" in low or "cyan" in low or "teal" in low:
        metals.append("neon_cyan")
    if not metals:
        metals = ["chrome", "gold", "brushed_steel"]

    font_hint = "Open Sans Bold"
    fm = re.search(r"in\s+([A-Za-z0-9 ]{3,30}(?:Bold|Regular|Sans|Serif|Mono))", p, flags=re.IGNORECASE)
    if fm:
        font_hint = fm.group(1).strip()

    coin_subject = "authentic double-sided Dogecoin Shiba Inu coin" if "doge" in low else p[:90]

    return {
        "has_obelisk": has_obelisk,
        "has_sign": has_sign,
        "double_sided": double_sided,
        "stacked_vertical": stacked_vertical,
        "no_spacing": no_spacing,
        "has_text": has_text,
        "text": quoted or ("SPRAY.LAND" if (has_text or has_sign) else ""),
        "ring_mode": is_ring,
        "has_coin": has_coin,
        "coin_subject": coin_subject,
        "font_hint": font_hint,
        "metals": metals,
        "is_precision_craft": has_obelisk or has_sign or has_text or has_coin,
    }


def export_scene_grounded_glb(scene: trimesh.Scene, *, max_height_m: float = 3.0) -> Tuple[bytes, Dict[str, Any]]:
    """Ground scene at Y=0, center X/Z=0, cap max height, and export spec-compliant binary .glb."""
    bounds = scene.bounds
    if bounds is None:
        raise ValueError("Crafted 3D scene is empty.")
    bmin, bmax = bounds[0], bounds[1]
    dims = bmax - bmin
    max_dim = float(max(dims[0], dims[1], dims[2], 1e-4))
    scale = min(1.0, float(max_height_m) / max(float(dims[1]), 1e-4)) if dims[1] > max_height_m else 1.0

    cx = (bmin[0] + bmax[0]) * 0.5
    cz = (bmin[2] + bmax[2]) * 0.5
    shift = np.array([-cx, -bmin[1], -cz], dtype=np.float64)

    xf = np.eye(4)
    xf[:3, :3] *= scale
    xf[:3, 3] = shift * scale
    scene.apply_transform(xf)

    final_bounds = scene.bounds
    final_dims = [round(float(x), 3) for x in (final_bounds[1] - final_bounds[0])]
    total_tris = sum(len(g.faces) for g in scene.geometry.values() if isinstance(g, trimesh.Trimesh))

    glb_bytes = scene.export(file_type="glb")
    return glb_bytes, {
        "format": "glb",
        "triangle_count": int(total_tris),
        "size_bytes": len(glb_bytes),
        "dimensions_m": final_dims,
        "within_limits": len(glb_bytes) <= 4 * 1024 * 1024 and total_tris <= 150000,
    }


def craft_precision_glb(
    prompt: str,
    *,
    max_height_m: float = 2.8,
    facing_deg: float = 0.0,
    use_venice_art: bool = True,
    front_img: Optional[Image.Image] = None,
    back_img: Optional[Image.Image] = None,
) -> Tuple[bytes, Dict[str, Any]]:
    """
    Build a precision studio-grade .glb for typography, curved bevelled text rings,
    embossed double-sided coins, or composite coin+ring sculptures.
    """
    intent = parse_typography_and_coin_intent(prompt)
    if not intent["is_precision_craft"]:
        raise ValueError("Prompt is not a typography/coin/medallion/obelisk craft prompt.")

    if intent.get("has_obelisk"):
        low_p = (prompt or "").lower()
        txt_mat = "chrome" if ("chrome text" in low_p or "silver text" in low_p) else "mirror_gold"
        shaft_mat = "satin_gold" if ("gold" in low_p or "brass" in low_p or "satin" in low_p) else "obsidian"
        ob_scene = build_stacked_text_obelisk(
            intent.get("text") or "",
            font_hint=intent.get("font_hint") or "Open Sans Bold",
            total_height_m=max(2.5, float(max_height_m)),
            no_spacing=bool(intent.get("no_spacing", True)),
            shaft_material=shaft_mat,
            text_material=txt_mat,
            facing_deg=facing_deg,
        )
        glb_bytes, meta = export_scene_grounded_glb(ob_scene, max_height_m=max(2.5, float(max_height_m)))
        meta["title"] = "Obelisk"
        meta["intent"] = intent
        meta["engine"] = "precision_mesh_craft"
        return glb_bytes, meta

    if intent.get("has_sign"):
        low_p = (prompt or "").lower()
        dark_bg = any(k in low_p for k in ("black", "dark", "obsidian", "neon"))
        frame_mat = "gold" if "gold" in low_p else ("neon_cyan" if ("teal" in low_p or "cyan" in low_p) else "brushed_steel")
        board_mat = "obsidian" if dark_bg else "white"
        txt_mat = "neon_cyan" if ("neon" in low_p and dark_bg) else ("gold" if (dark_bg and "gold" in low_p) else ("white" if dark_bg else "obsidian"))
        h_m = max(1.2, float(max_height_m))
        w_m = round(h_m * (0.82 if "portrait" in low_p or "tall" in low_p else 1.38), 2)
        sign_scene = build_flat_sign_panel(
            intent.get("text") or prompt[:48],
            font_hint=intent.get("font_hint") or "Open Sans Bold",
            width_m=w_m,
            height_m=h_m,
            double_sided=bool(intent.get("double_sided")),
            frame_material=frame_mat,
            board_material=board_mat,
            text_material=txt_mat,
            facing_deg=facing_deg,
        )
        glb_bytes, meta = export_scene_grounded_glb(sign_scene, max_height_m=h_m)
        meta["title"] = (intent.get("text") or "Sign")[:48]
        meta["intent"] = intent
        meta["engine"] = "precision_mesh_craft"
        return glb_bytes, meta

    combined = trimesh.Scene()

    # Sleek flat grounded metallic pedestal (note: trimesh cylinder axis is Z -> rotate 90° around X!)
    plinth = trimesh.creation.cylinder(radius=0.88, height=0.11, sections=64)
    plinth.apply_transform(trimesh.transformations.rotation_matrix(math.pi * 0.5, [1, 0, 0]))
    plinth.apply_translation([0.0, 0.055, 0.0])
    plinth.visual = trimesh.visual.TextureVisuals(material=make_pbr_material("obsidian"))
    combined.add_geometry(plinth, geom_name="base_plinth", node_name="base_plinth")

    plinth_trim = trimesh.creation.torus(major_radius=0.88, minor_radius=0.020, major_sections=72, minor_sections=12)
    plinth_trim.apply_transform(trimesh.transformations.rotation_matrix(math.pi * 0.5, [1, 0, 0]))
    plinth_trim.apply_translation([0.0, 0.11, 0.0])
    plinth_trim.visual = trimesh.visual.TextureVisuals(material=make_pbr_material("brushed_steel"))
    combined.add_geometry(plinth_trim, geom_name="base_trim", node_name="base_trim")

    plinth_gold_ring = trimesh.creation.torus(major_radius=0.62, minor_radius=0.014, major_sections=64, minor_sections=12)
    plinth_gold_ring.apply_transform(trimesh.transformations.rotation_matrix(math.pi * 0.5, [1, 0, 0]))
    plinth_gold_ring.apply_translation([0.0, 0.115, 0.0])
    plinth_gold_ring.visual = trimesh.visual.TextureVisuals(material=make_pbr_material("gold"))
    combined.add_geometry(plinth_gold_ring, geom_name="base_gold_ring", node_name="base_gold_ring")

    center_y = 1.08
    coin_radius = 0.78

    if intent["has_coin"]:
        # Refined vertical brushed-steel support stem anchoring coin cleanly to the pedestal
        stem = trimesh.creation.cylinder(radius=0.048, height=0.26, sections=24)
        stem.apply_transform(trimesh.transformations.rotation_matrix(math.pi * 0.5, [1, 0, 0]))
        stem.apply_translation([0.0, 0.22, 0.0])
        stem.visual = trimesh.visual.TextureVisuals(material=make_pbr_material("brushed_steel"))
        combined.add_geometry(stem, geom_name="coin_stem", node_name="coin_stem")

        coin_scene = build_double_sided_relief_coin(
            subject=intent["coin_subject"],
            radius=coin_radius,
            thickness=0.14,
            relief_depth=0.022,
            y_center=center_y,
            facing_deg=facing_deg,
            front_img=front_img,
            back_img=back_img,
            use_venice_art=use_venice_art,
            rings=50,
            sectors=104,
        )
        for nm, gm in coin_scene.geometry.items():
            uid = f"coin_{nm}"
            combined.add_geometry(gm, geom_name=uid, node_name=uid)

    if intent["has_text"] and intent["text"]:
        ring_r = max(1.24, coin_radius + 0.46) if intent["has_coin"] else 1.25
        # Positive +18° X-tilt dips the FRONT (+Z) text ring gracefully below the coin face so the Shiba Inu portrait shines unobstructed!
        tilt_deg = 18.0 if (intent["has_coin"] and (intent["ring_mode"] or intent["has_coin"])) else 0.0
        text_scene = build_bevelled_text_ring(
            intent["text"],
            font_hint=intent["font_hint"],
            ring_radius=ring_r,
            letter_height=0.22 if len(intent["text"]) > 18 else 0.30,
            depth=0.085,
            bevel=0.014,
            y_center=center_y - 0.04 if intent["has_coin"] else center_y,
            materials_cycle=intent["metals"],
            ring_mode=intent["ring_mode"] or intent["has_coin"],
            facing_deg=facing_deg,
            tilt_x_deg=tilt_deg,
        )
        for nm, gm in text_scene.geometry.items():
            uid = f"ring_{nm}"
            combined.add_geometry(gm, geom_name=uid, node_name=uid)

    glb_bytes, meta = export_scene_grounded_glb(combined, max_height_m=max_height_m)
    meta["title"] = (intent["text"] or prompt)[:48]
    meta["intent"] = intent
    meta["engine"] = "precision_mesh_craft"
    return glb_bytes, meta


def main() -> int:
    parser = argparse.ArgumentParser(description="True Precision 3D Typography, Ring & Double-Sided Relief Coin Builder")
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--max-height", type=float, default=2.8)
    parser.add_argument("--facing-deg", type=float, default=0.0)
    parser.add_argument("--no-venice-art", action="store_true")
    args = parser.parse_args()

    glb, meta = craft_precision_glb(
        args.prompt,
        max_height_m=args.max_height,
        facing_deg=args.facing_deg,
        use_venice_art=not args.no_venice_art,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(glb)
    meta["out_path"] = str(out)
    print(json.dumps({"ok": True, **meta}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
