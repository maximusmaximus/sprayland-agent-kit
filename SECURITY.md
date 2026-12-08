# Security Policy

## Reporting a Vulnerability

If you discover a security issue, secret leak, or approval-gate bypass in `sprayland-agent-kit`, please **do not** open a public issue with exploit details. Instead, use GitHub's **Private Vulnerability Reporting** ("Security" tab -> "Report a vulnerability") on this repository.

## Security Architecture

- **Local-Only Key Material (`0700` / `0600`):** Self-custody EVM agent wallets (`wallet.json`), HMAC approval secrets (`confirm_secret.hex`), and optional human pairing codes (`owner_pairing.json`) are stored strictly outside the repository under `~/.sprayland/` (configurable via `SPRAYLAND_STATE_DIR`).
- **Zero-Trust Human Approval Gates:**
  - Single 3D placements require single-use HMAC-signed `spl1_...` tokens bound to parcel ID, placement parameters, and `.glb` SHA-256 hash.
  - Multi-model batches require interactive Telegram inline buttons (**Review Each (1 by 1)** or **Approve All**).
  - Ad-hoc agent subprocesses cannot self-mint tokens, refresh expired tokens, or call `force_resubmit=True` outside the live Telegram gateway callback loop.
- **Automated Binary `.glb` Auditing:** Every uploaded `.glb` is parsed in pure Python before hitting the network to block upside-down/mirrored UV textures and disconnected floating parts, while normalizing `modelRotationY` into radians.
- **Duplicate Pending-Signature Guard:** Prevents iterative scripts from flooding a land owner's SPRAY.LAND approvals queue.
- **Automated Secret & Privacy Scanning:** `tests/secret_scan.py` runs in CI on every push and pull request to block committed API keys, bot tokens, private keys, pairing codes, Tailscale hostnames, and personal machine paths.
- **SHA-256 Verified Upstream Skill Sync:** Official skills fetched from `https://spray.land/.well-known/agent-skills/index.json` are strictly verified against their published SHA-256 digests before activation.
