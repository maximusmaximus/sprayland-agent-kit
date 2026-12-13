---
name: spray-3d-models
description: Search all 6 connected SPRAY.LAND 3D repositories (14,793+ GLB models), generate custom specific 3D models from user prompts, render mandatory 3-view visual PNG previews to Telegram, and place ONLY after explicit user Approve/Edit/Reject confirmation.
---

# 3D Model Search, Custom Generator & Mandatory Preview Approval

## Connected 3D Repositories (14,793+ Verified `.glb` Models)
- `kenney` (`maximusmaximus/kenney`, 4,812 CC0)
- `quaternius` (`maximusmaximus/quaternius-showcase`, 1,545 CC0)
- `nasa` (`nasa/NASA-3D-Resources`, 233 Public Domain)
- `khronos` (`KhronosGroup/glTF-Sample-Assets`, 86 PBR)
- `pixels` (`maximusmaximus/pixels`, 6,194 Pixel Atlas)
- `xeroemoji` (`maximusmaximus/xeroemoji-pile`, 1,923 3D Emojis)

## 3-Engine Studio Architecture (ZERO Placeholder Fallbacks)
Custom 3D generation (`generate-custom`) routes automatically without ever substituting a fake cylinder/pyramid monolith:
1. **Local GPU 3D Studio (Tailscale):**
   - **Precision Mesh Craft:** True Open Sans Bold `.ttf` smooth-bevelled 3D typography, 360° circular text rings, chrome/brushed-steel/24k-gold PBR, and embossed double-sided 3D relief coins with Venice artwork.
   - **Local GPU Sculpting (`Hunyuan3D-2mini`):** Venice studio concept image -> local Local GPU 3D mesh reconstruction + auto-decimation `<= 4 MB` & `<= 150k tris`.
   - **Composite Studio:** Combines GPU-sculpted centerpiece + precision bevelled metallic text ring.
   - **Photorealistic Three.js WebGL PBR Previews:** Rendered in headless Chrome (`RoomEnvironment` + `ACESFilmic`) matching `https://spray.land` 1:1 (for BOTH custom models and catalog repo models!).
2. **24/7 Pi-Native Precision Fallback:** If GPU Studio Host is asleep, typography/ring/coin prompts still generate natively on Raspberry Pi via `spray_mesh_craft.py`.
3. **Honest Failure Rule:** If GPU Studio Host is asleep and the user asks for an organic/freeform sculpture, fail honestly and offer to search the 6 connected repos (14,793+ models) instead of faking a placeholder shape.

## Strict Visual Preview Rule (NON-NEGOTIABLE — HARD-ENFORCED IN CODE)
Never call `load_3d_model_on_land`, `put_sculpture_on_land`, `batch_build_land`, or `approve-place` from agent commands or scripts — they are hard-blocked outside live human Telegram button taps. Always:
1. Search (`search`), generate custom (`generate-custom`), or craft & visually inspect your local `.glb` via `vision_analyze`,
2. Send the rendered 3-view PNG preview photo to Telegram **WITHOUT `--no-tg`** (`preview-catalog`, `generate-custom`, `preview-glb`, or `preview-sign` for 1 model; `spray_batch.py create` for 2+ models across 1 or multiple lands using optional per-item `parcel_id` & `land_name`),
3. Confirm the tool JSON returned `"telegram_sent": true` (and a numeric `message_id` / `sheet_message_ids`). If photo delivery failed, do **NOT** say `"preview above"` or ask the user to approve or place it — retry delivery first!
4. **STOP immediately** once the preview photo + inline buttons are sent (`✅ Place as Me`, `⚡ Place Instantly`, `🔍 Review Each`, `✅ Approve All`, `❌ Reject`). Never place even a "first test copy" before the user reviews the image and taps a button! Always remind the user in plain English to **confirm queued owner transactions on their other device**.

## 2-Stage Studio Workflow (Always Ask -> Improve Idea & Rough Preview -> Polish 3D GLB)
1. **Ask What to Put on Land + Theme + Description (`spray_director.py ask`):** Never silently pick a random repo model. Let the user give a specific idea OR a general vibe and fill in the rest.
2. **Stage 1 — Improve Idea & Show Rough Studio Preview (`spray_director.py concept`):** Venice `architect_3d` upgrades the idea's sculptural silhouette, architectural detail, PBR materials, and grounded base, fills in a verified SPRAY.LAND Title (`3–48` chars) & Description (`10–240` chars), and sends a **Rough Studio Concept Preview Photo** with `🚀 Build Full 3D (.glb)`, `✏️ Edit Title / Desc`, and `✨ Improve Idea More` buttons.
3. **Stage 2 — Local GPU Sculpt + PyMeshLab Quality Polish + Three.js PBR `.glb` Preview (`spray_director.py build`):** Sculpts directly from the approved rough concept image, runs PyMeshLab Blender-grade mesh cleanup (floater removal, manifold repair, Taubin smoothing, normal-preserving quadric decimation), and renders a 3-view Three.js WebGL PBR preview (`DRACOLoader` + `MeshoptDecoder` enabled for all 14,793 catalog models too!).

## Commands
- Ask user for idea, theme & description on a land:
  `python3 ~/sprayland-agent-kit/bin/spray_director.py ask --parcel "<parcelId>" --notify`
- Improve an idea & send Stage-1 Rough Studio Preview:
  `python3 ~/sprayland-agent-kit/bin/spray_director.py concept --parcel "<parcelId>" --idea "<idea>" --theme "<theme>" --desc "<desc>"`
- Edit Title and/or Description on a rough concept & refresh preview instantly:
  `python3 ~/sprayland-agent-kit/bin/spray_director.py edit --concept "<cnc_id>" --title "<title>" --desc "<desc>"`
- Iterate a rough concept for higher quality:
  `python3 ~/sprayland-agent-kit/bin/spray_director.py improve --concept "<cnc_id>" --feedback "<notes>"`
- Build final polished 3D `.glb` + Three.js PBR preview from approved rough concept:
  `python3 ~/sprayland-agent-kit/bin/spray_director.py build --concept "<cnc_id>"`
- Search 6 repos (with full Draco + Meshopt Three.js PBR previews!):
  `python3 ~/sprayland-agent-kit/bin/spray_models3d.py search --query "<query>" --source all --card`
- Preview a repo model & send PNG to Telegram:
  `python3 ~/sprayland-agent-kit/bin/spray_models3d.py preview-catalog --item "<catalogItemId>" --parcel "<parcelId>" --scale 1.0`
- Direct custom 3D `.glb` generation (skipping rough preview only when user already provided exact final spec):
  `python3 ~/sprayland-agent-kit/bin/spray_models3d.py generate-custom --prompt "<exact description>" --parcel "<parcelId>" --max-height 3.0`
- Build & preview a framed textured poster / billboard / ad sign (guaranteed upright glTF UVs, front + optional back, real 3-view 3D preview — NEVER hand-roll `trimesh` UV boxes or flat 2D `artwork_flat` previews!):
  `python3 ~/sprayland-agent-kit/bin/spray_models3d.py preview-sign --front "<front.png>" --parcel "<parcelId>" --title "<title>" --height 4.68 --width 3.66 --yaw 180 --offset "0,57.78,-0.13"`
- Audit UV orientation & render real 3-view 3D preview of any local `.glb` file before placing:
  `python3 ~/sprayland-agent-kit/bin/spray_models3d.py preview-glb --glb "<model.glb>" --parcel "<parcelId>" --title "<title>" --yaw 0`
- Stage a **multi-model or multi-land batch** (2+ models across 1 or many lands — ALWAYS use this instead of looping `preview-glb` one-by-one! Each item supports optional `parcel_id`, `land_name`, and `claim: {parcelId, lat, lng, customName, description, volume}` so sequential starter-slot claims + agent self-signed placements all run automatically after **ONE** tap on **`⚡ Approve & Place All`** — zero per-model permission prompts!):
  `python3 ~/sprayland-agent-kit/bin/spray_batch.py create --manifest "<items.json>" --title "<Batch Title>"`
- Reject & discard preview:
  `python3 ~/sprayland-agent-kit/bin/spray_models3d.py reject --draft "<draft_id>"`

## Orientation & Solid Assembly Standard (NEVER Ship Floating, Sideways, Flipped, or Unreviewed)
- **Axes & Grounding:** glTF 2.0 right-handed **`Y-up`**, bottom grounded flush at **`Y = 0`** (`dy = 0.0` in `anchorOffset` — never lift ground items by `h * 0.5`), primary front facing **`+Z`**.
- **Y-Up Primitives:** `trimesh.creation.cylinder()`, `.cone()`, and `.torus()` default to the horizontal `+Z` axis! Always use `y_cylinder`, `y_cone`, `y_frustum`, `y_torus`, `y_ogive_nose` (or `build_upright_rocket`) from `spray_mesh_craft.py`. `inspect_glb_orientation` automatically blocks models with disconnected floating vertical air gaps!
- **UVs:** `trimesh` expects OpenGL UVs (`V=0` bottom, `V=1` top) and flips `V -> 1-V` automatically when exporting `.glb` to glTF 2.0 (`V=0` top, `V=1` bottom). Always use `preview-sign` / `build_textured_sign_panel` for textured signs; `call_mcp_tool` automatically blocks upside-down or horizontally mirrored `.glb` uploads.
- **Rotation units:** `modelRotationY` is in **radians**; `anchorOffset.yaw` is in **degrees**. Always use `--yaw <degrees>` (keeping `modelRotationY = 0.0`) so models stay aligned with a tight bounding box.
- **No Auto-Publish Scripts:** Never self-mint tokens via `_reissue_inline_token` or call `approve_and_place_draft(..., allow_inline_refresh=True / force_resubmit=True)` from scripts — these are locked strictly to live human Telegram button clicks. Always use `spray_batch.py create` for multi-model builds so the user picks **Review Each** or **Approve All**.
