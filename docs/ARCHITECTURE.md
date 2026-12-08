# Architecture & Spatial Safety Standards

This guide documents the internal design, 3D coordinate standards, and security gates inside `sprayland-agent-kit`.

---

## 1. Module Overview

| Layer | Modules | Responsibility |
| --- | --- | --- |
| **Auth & Transport** | `bin/spray_crypto.py`, `bin/spray_http.py` | Pure-Python `secp256k1` + `Keccak-256` + EIP-191 agent wallet, dual-mode owner `GLP-...` headers, JSON-RPC 2.0 MCP client, duplicate pending-signature guard, pre-upload `.glb` orientation gate. |
| **Validation & Audit** | `bin/spray_validate.py` | Title (`3–48` chars), description (`10–240` chars / `<=45` words), land name sanitizer, 409 `maxSafeScale`/overlap self-healing retry, `modelRotationY` degree→radian normalization, pure-Python binary `.glb` UV & 48-slice floating-part auditor. |
| **3D Generation & Craft** | `bin/spray_mesh_craft.py`, `bin/spray_glb_gen.py`, `bin/spray_director.py` | Vector `.ttf` bevelled extrusion, 360° circular text rings, 4-sided stacked-text obelisks, flat 3D signs, UV-safe matte textured poster panels, double-sided relief coins, `Y-up` solid primitives & upright rockets, 2-stage Art Director rough concept flow. |
| **Visual Review Gates** | `bin/spray_models3d.py`, `bin/spray_batch.py`, `bin/spray_confirm.py`, `bin/spray_preview.py` | Single-use HMAC `spl1_...` tokens, single-model approval gate, multi-model **Review Each / Approve All** batch review hub with zoomed 4×2 contact sheets, live Telegram gateway capability gate, software specular fallback renderer. |
| **Spatial Land Ops** | `bin/spray_scout.py`, `bin/spray_target.py`, `bin/spray_solidify.py`, `bin/spray_project.py`, `bin/spray_alerts.py` | GPS scouting, Photon/Nominatim neighborhood targeting, 72h awakening timers & blueprints, guided multi-land project planner with 1-tap in-place model replacement, collapsed duplicate alerts. |
| **Runtime Ops** | `bin/spray_sync.py`, `bin/spray_venice.py`, `bin/spray_resume.py`, `bin/spray_watchdog.py`, `bin/spray_notify.py` | SHA-256 verified upstream skill sync, optional Venice.ai uncensored-first multi-role router & daily budget cap, crash-safe HMAC resume queue, quiet watchdog, Telegram reply keyboards & multipart photo uploader. |
| **Optional GPU Studio** | `studio/spray_3d_studio_server.py`, `studio/gpu_image_to_3d.py`, `studio/render_pbr_preview.mjs` | Bearer-authenticated FastAPI service hosting `Hunyuan3D-2mini` + `PyMeshLab` quality polish + headless Chromium Three.js `RoomEnvironment` PMREM / `ACESFilmic` 3-view PBR renderer with Draco & Meshopt decoders. |
| **Telegram Plugin** | `hermes_plugin/sprayland-inline/__init__.py` | Native Hermes `CallbackQueryHandler(pattern=r"^spl:")` binding inline buttons, Title/Description reply editor, `/target`, `/alerts`, and instant `GLP-...` pairing without LLM round-trip delay. |

---

## 2. Single & Batch Approval Flow

```mermaid
sequenceDiagram
    actor User as Creator (Telegram)
    participant Agent as Agent / Builder
    participant Audit as inspect_glb_orientation()
    participant Batch as spray_batch.py
    participant Plugin as sprayland-inline (Gateway)
    participant API as api.spray.land/api/mcp

    Agent->>Audit: Export binary .glb (Y-up, grounded Y=0)
    Audit-->>Agent: Check UV V-flip, U-mirror & 48-slice Y air gaps
    Agent->>Batch: Stage batch (send_tg=True, 0 published)
    Batch-->>User: Zoomed 4x2 contact sheets + [Review Each] [Approve All] [Reject All]
    User->>Plugin: Tap Review Each or Approve All
    Plugin->>Plugin: Enter human_inline_button_context(gate_secret)
    Plugin->>API: Paced load_3d_model_on_land (12s apart, soft cap 22/25)
    API-->>Plugin: pending_mobile_signature (hybrid) or executed_by_agent (instant)
    Plugin-->>User: Live progress + "Confirm on your other device" link
```

---

## 3. Binary `.glb` Coordinate & UV Standards

| Property | Standard | Why It Matters |
| --- | --- | --- |
| **Up Axis** | Right-handed **`+Y` up** | `trimesh.creation.cylinder()`, `.cone()`, and `.torus()` default to **`+Z` horizontal**. Use `y_cylinder`, `y_cone`, `y_frustum`, `y_torus`, `y_ogive_nose` from `spray_mesh_craft.py`. |
| **Front Axis** | Primary front **`+Z`** | Matches SPRAY.LAND's viewer camera and `render_pbr_preview.mjs` front (`+Z`) / back (`-Z`) / top (`+Y`) viewport labels. |
| **Grounding** | Bottom flush at **`Y = 0`** | Keep `anchorOffset.dy = 0.0` for ground placements (never lift by `height * 0.5`). |
| **Rotation Units** | `modelRotationY` = **radians**; `anchorOffset.yaw` = **degrees** | Keep `modelRotationY = 0.0` when rotation is baked into the mesh or set via `anchorOffset.yaw` so axis-aligned bounds stay tight. `normalize_model_rotation_y_rad` auto-converts accidental degree values (`|val| > 2π`). |
| **Texture UVs** | glTF 2.0 **`V=0` top, `V=1` bottom** | `trimesh` accepts OpenGL UVs (`V=0` bottom, `V=1` top) and automatically runs `v = 1 - v` on `.glb` export. Manually flipping `1 - y` before export double-flips artwork upside down. Use `build_textured_sign_panel` (`preview-sign`). |
| **Limits** | `<= 4 MB`, `<= 150,000` tris, `<= 8` PBR materials | Keeps models crisp across desktop browsers and mobile AR devices. |

---

## 4. How `inspect_glb_orientation()` Works (Pure Python)

`inspect_glb_orientation(glb_bytes)` parses the raw binary glTF 2.0 JSON + BIN chunks using only Python stdlib (`struct`, `json`, `math`), applying full node hierarchy transforms (including negative-determinant winding flips and `KHR_texture_transform`):

1. **Vertical & Horizontal UV Jacobian Check:** On upright vertical textured triangles (`|Ny| < 0.45`), projects edges onto face-local camera-right `R = up × N` and camera-up `U`, solving the exact 2×2 affine Jacobian `(dU/dx, dV/dy)`. Flags:
   - `v_inverted` when `dV/dy > 0` across ≥80% of a dominant face bucket (upside-down double-flip).
   - `u_mirrored` when `dU/dx < 0` across ≥80% of a dominant face bucket (backwards left-to-right).
2. **48-Bin Vertical Y-Slice Coverage Check:** Maps every uncompressed triangle's world-space `[y_min, y_max]` into 48 horizontal slices across total height. Flags `floating_parts = True` when ≥2 distinct horizontal air gaps (each ≥2 bins wide) cut completely through the model, or when a single interior gap ≥14% separates two substantial halves (≥10% each).

Draco-compressed catalog meshes are skipped gracefully so pre-verified library assets load cleanly.
