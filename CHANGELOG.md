# Changelog

All notable changes to `sprayland-agent-kit` are documented here.

## [1.0.0] - 2026-12-08

### Added
- **Hybrid Dual-Mode Authentication:** Pure-Python self-custody EVM wallet (`secp256k1`, `Keccak-256`, EIP-191 `personal_sign`) with zero OAuth + optional human-paired `GLP-...` owner mode.
- **Live Upstream SPRAY.LAND Tooling Sync:** Automated daily GitHub Actions workflow (`sync-sprayland-upstream.yml`) and CLI (`spray_sync.py`, `scripts/sync_repo_catalog.py`) tracking `https://spray.land/.well-known/mcp/server-card.json` (60 MCP tools) and SHA-256-verified official Agent Skills.
- **Land Scouting, City Targeting & 72h Awakening:** Plaza scouting, Photon/Nominatim neighborhood targeting, clickable `spray.land` + Google Maps links, solidification blueprints, IRL Art Quests, and playable activities.
- **3-Engine 3D Studio & Precision Craft:**
  - Vector `.ttf` bevelled 3D typography, curved 360° circular text rings, 4-sided stacked-text obelisks, double-sided relief coins, flat 3D signs, UV-safe matte textured poster panels (`preview-sign`), and solid `Y-up` primitives + 21 upright rocket styles.
  - Optional local GPU `Hunyuan3D-2mini` Image-to-3D sculpting + `PyMeshLab` quality polish + headless Three.js WebGL PBR 3-view previews (with Draco & Meshopt support for 14,793+ catalog models across 6 open repositories).
- **Pre-Upload Safety & Quality Guards:**
  - Pure-Python binary `.glb` auditor (`inspect_glb_orientation`) blocking upside-down `V` UVs, horizontally mirrored `U` UVs, and disconnected floating `Z-up` vertical air gaps.
  - Automatic `modelRotationY` degree-to-radian normalization.
  - Hard duplicate pending-signature guard across placement, update, delete, rename, and resize calls.
  - Policy sanitizer & self-healing retry loop (titles `3–48` chars, descriptions `10–240` chars / `<=45` words, `maxSafeScale` auto-fit, overlap nudge).
- **Mandatory Visual Review Gates (Telegram Inline Buttons):**
  - Single-model 2-stage Art Director rough concept -> 3-view `.glb` preview with inline Title/Description editing and **Place as Me (Sign)** / **Place Instantly** / **Reject**.
  - Multi-model **Batch Visual Review Gate** (`spray_batch.py`) with zoomed 4×2 labeled contact sheets, **Review Each (1 by 1)**, **Approve All**, paced publishing, pending-queue soft cap (`22/25`), and **Stop** control.
  - Live gateway process lockdown preventing ad-hoc shell scripts from self-approving without a human Telegram button click.
- **Guided Multi-Land Project Planner (`spray_project.py`):** Per-group inline buttons to mix Custom 3D, SPRAY.LAND Libraries, and reused placed models with 1-tap in-place replacement.
- **CI/CD, Testing & GitHub Pages:** Multi-version Python matrix CI (`3.11`, `3.12`, `3.13`), Ruff linting, pytest + coverage, Node `.mjs` check, automated secret & privacy scanner, Dependabot, and interactive GitHub Pages showcase site.
