# Changelog

All notable changes to `sprayland-agent-kit` are documented here.

## [1.0.5] - 2026-12-15

### Fixed & Updated
- **Perpendicular `dz` Overlap Clearance (`spray_validate.py`):** Upgraded `_self_heal_args_from_error()` and `submit_mcp_with_self_heal()` (`max_retries=6`) to track the base anchor origin and step laterally along perpendicular `±dz` (`±2.8m`, `±6.0m`, then diagonals) whenever inward `dx` still intersects a wide span (such as a banner or prop ring).
- **Resilient Boot Auto-Resume Readiness Loop (`sprayland-inline`):** Replaced the single fixed startup delay with a 16-step readiness wait loop (3s initial + 2.5s retry interval, up to ~40s) so multi-bot gateway restarts never race slow Telegram polling initialization.
- **SPRAY.LAND Upstream Tool Catalog Sync (#8):** Updated `docs/TOOLS.md` and `docs/data/sprayland-catalog.json` to **68 MCP tools** (+4 new analytics & recommendation tools: `query_activity_analytics`, `query_land_objects_analytics`, `query_lands_analytics`, `recommend_land_spots`) and 5 SHA-256-verified official skills.
- **Tests:** Expanded `tests/test_preview_before_place_gate.py` to **53/53 passing**.

## [1.0.4] - 2026-12-15

### Added & Improved
- **Live Telegram Pop-Up Status Pill (`spray_batch.py`, `sprayland-inline`):** Added native Telegram Bot API 9.5 floating streaming status pills (`send_message_draft` + 4.5s keepalive heartbeat + `typing` indicator) across batch publishing, single-model placements, and 3D concept/model builds, updating on every phase (`starting`, `claiming`, `placing`, 3s pacing countdown, `retrying`, `done_item`, `failed_item`) with a visual progress bar and ETA, then cleanly dismissing via the final result card.
- **Interactive `📊 Live Status` Toast Pill (`spl:btinfo:<batch_id>`):** Added a 1-tap `📊 Live Status` button next to `🛑 Stop Publishing` (and upgraded duplicate `btgo` taps) so Telegram displays a native pop-up toast with live placed count, active model name, remaining count, and ETA.
- **Seamless Midpoint Batch Resume (`spray_batch.py`, `spray_resume.py`, `sprayland-inline`):** Interrupted or paused batches automatically skip already `placed`/`submitted` items, display full-batch coordinates (e.g., `#2 of 23 · 1 already placed`), persist `live_state` + `chat_id`, surface 1-tap `format_batch_resume_card()` cards on offline catch-up, and auto-resume interrupted mid-flight batches on gateway restart.
- **Tests:** Expanded `tests/test_preview_before_place_gate.py` to **52/52 passing**.

## [1.0.3] - 2026-12-15

### Fixed & Improved
- **Fixed `KeyError: 'y'` on Overlap Nudge (`spray_validate.py`):** `_self_heal_args_from_error()` now supports both `dx/dy/dz` and `x/y/z` `anchorOffset` schemas cleanly, nudges edge models inward toward parcel center first, and wraps internal retry heuristics defensively so a nudge can never crash a placement.
- **Plain-English Error Reporting & Recovery Options (`spray_validate.py`, `spray_batch.py`, `sprayland-inline`):** Added `format_user_error()` and `build_batch_error_recovery_card()` so raw exceptions (like `'y'` or `KeyError`) never reach Telegram — every error explains what happened in everyday English, shows saved progress, and attaches actionable recovery buttons (`▶️ Retry & Continue`, `⏭️ Skip Failed`, `🔍 Inspect Failed`, alternate placement mode `⚡ Try Instant` / `✅ Try Sign as Me`, `📋 Summary`, and `🔗 Open Land`).
- **Per-Item Batch Failure Isolation (`spray_batch.py`):** Unexpected per-item errors no longer abort an entire batch or leave it stuck in `"publishing"` status; remaining approved models continue placing (pausing cleanly after 3 consecutive failures) and `skip_failed_items()` / `spl:btsf` + `spl:btfl` callbacks let users skip or inspect problem items in 1 tap.
- **Tests:** Expanded `tests/test_preview_before_place_gate.py` to **51/51 passing**.

## [1.0.2] - 2026-12-12

### Added
- **One-Tap Batch Self-Sign & Sequential Auto-Claim (`spray_batch.py`):** Added optional per-item `"claim"` support (`parcelId`, `lat`, `lng`, `customName`, `description`, `volume`) so multi-land batches claim each land right before placing its approved model (handling sequential Desktop starter-slot unlocks with automatic `429` retry, `409` already-claimed skip, and dynamic returned `parcelId` re-binding).
- **Direct 1-Tap `⚡ Approve & Place All (N)` Button:** Placed a direct 1-tap agent self-sign button (`spl:btgo:<bid>:a:all`) on Row 1 of the batch hub card so users approve an entire multi-model / multi-land batch once with zero per-model permission prompts, plus per-land labels on contact sheets and clickable live links in the final summary.
- **Automatic Batch Burst Detection (`spray_models3d.py`):** Detects when 2+ separate single previews are staged within 15 minutes and emits `batch_detected: true` + `batch_hint` steering agents straight to `spray_batch.py create`.
- **Regression Tests:** Expanded `tests/test_preview_before_place_gate.py` to 50 passing tests covering burst detection, 1-tap hub buttons, sequential auto-claim (`429` retry + `409` skip + dynamic `parcelId`), and multi-land summary links.

## [1.0.1] - 2026-12-09

### Security & Reliability
- **Mandatory Telegram Preview Delivery Receipts (`spray_models3d.py`, `spray_director.py`):** Persist `preview_delivered`, `preview_tg_message_id`, `preview_sent_at`, and `preview_tg_error` on every staged draft and rough concept; fail loudly (`ok: false`) if `sendPhoto` fails when `send_tg=True`.
- **Hard Self-Placement & Bypass Lock (`spray_models3d.py`, `spray_http.py`, `spray_cli.py`):** Detect Hermes kernel/RPC subprocess markers (`HERMES_KERNEL_*`, `HERMES_RPC_*`) and `sys.modules.get("gateway.run") is not None`; enforce Telegram visual preview gating on the live default state directory whenever `TELEGRAM_BOT_TOKEN` is configured; block unpreviewed `approve-place`, agent self-approval, and direct `load_3d_model_on_land` / `put_sculpture_on_land` / non-empty `batch_build_land` calls outside live human Telegram button taps.
- **CLI Token Redaction:** Strip raw `confirm_token` strings from CLI stdout JSON (`confirm_token_redacted: true`) and `pending --card` output whenever Telegram button gating is active.
- **Ordered Batch Previews & Multi-Land Support (`spray_batch.py`):** Abort `create_review_batch()` without sending Review/Approve buttons if any contact-sheet photo fails to upload; stamp delivery receipts onto child drafts; support optional per-item `parcel_id` and `land_name` for multi-land rollouts inside a single review batch.
- **Verified-TLS IPv4 Failover & Ordered Delivery (`spray_notify.py`):** Fall back to resolved IPv4 addresses with full TLS SNI and hostname certificate validation if dual-stack `api.telegram.org` stalls; record compact photo delivery receipts in `~/.sprayland/photo_receipts.jsonl`; add `send_photo_then_message()`.
- **Regression Coverage:** Added `tests/test_preview_before_place_gate.py` (49/49 passing tests).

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
