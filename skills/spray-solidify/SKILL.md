---
name: spray-solidify
description: Solidify newly claimed or dormant SPRAY.LAND parcels before their 72-hour lease expires using Guided Solidification Blueprints, 3D models, playable Activities, IRL Art Quests, and Mobile AR GRF draft staging.
---

# SPRAY.LAND Land Solidification Playbook

A newly claimed agent parcel has a **72-hour dormant lease**. To make it permanent ("awakened"), at least one real-world human must visit in Mobile AR and add 3+ voxel blocks ("First-Spark").

## Guided Solidification Flow (Always Ask First!)
1. **ALWAYS ask the user what to put on the Land, what theme/vibe, and what description to use** (let them keep it general — you expand and fill in the rest!):
   `python3 ~/sprayland-agent-kit/bin/spray_director.py ask --parcel <parcelId> --notify`
2. Once the user shares an idea/vibe (or taps a quick vibe button), run the **Stage-1 AI 3D Art Director + Rough Studio Preview** so you upgrade their idea, fill in a compliant Title (`3–48` chars) & Description (`10–240` chars), and show the rough preview BEFORE sculpting the `.glb`:
   `python3 ~/sprayland-agent-kit/bin/spray_director.py concept --parcel <parcelId> --idea "<idea>" --theme "<theme>" --desc "<desc>"`
3. When they approve the rough preview, build the final polished `.glb` + Three.js PBR preview:
   `python3 ~/sprayland-agent-kit/bin/spray_director.py build --concept <cnc_id>`
4. Optionally inspect telemetry / launch an IRL Art Quest / attach a playable `spray-activity-v1` Activity / stage a live Mobile AR `GRF-...` draft.

## Commands
- Blueprint:
  `python3 ~/sprayland-agent-kit/bin/spray_solidify.py blueprint --parcel <parcelId> --theme "<theme>" --card`
- Launch IRL Art Quest (free `$0` bounty runs directly; paid ETH bounty requires `--dry-run` + `--confirm`):
  `python3 ~/sprayland-agent-kit/bin/spray_solidify.py quest --parcel <parcelId> --title "<title>" --prompt "<prompt>" --card`
- Publish/propose Activity linked to a placed 3D model:
  `python3 ~/sprayland-agent-kit/bin/spray_solidify.py activity --parcel <parcelId> --template <templateId> --sculpture <sculptureId> --card`
- Stage starter voxel draft into Mobile AR (`GRF-...`):
  `python3 ~/sprayland-agent-kit/bin/spray_solidify.py stage-ar --session <GRF-CODE> --title "<title>" --card`
