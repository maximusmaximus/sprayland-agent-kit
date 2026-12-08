---
name: spray-land-scout
description: Scout verified populated wide-open plazas starting in San Francisco outward, show ONLY real spray.land URLs for claimed lands (Google Maps for unclaimed spots), and send working inline Claim + Approve & Keep Going (Auto-Claim) buttons.
---

# SPRAY.LAND Wide-Open Plaza Scout & Inline 1-Tap / Auto-Claim

## Core Rules (Zero Assumptions)
1. **NEVER fabricate `https://spray.land/?lat=...&lng=...` URLs.** Unclaimed open spots CANNOT be visited on `spray.land` yet—show their Google Maps link and open `parcelId` (`status: "open"`). The instant a land is claimed, return its real verified `https://spray.land/?land=<parcelId>` URL!
2. **Default to SF-Outward Wide-Open Plazas with Working Inline Buttons:** Use `spray_scout.py scout --notify` so Telegram attaches live inline buttons (`✅ Claim This Spot`, `🚀 Approve & Keep Going`, `⏭️ Next Wide Area`, `🧭 View on Maps`, and `🔗 Pair My Account (GLP)`).
3. **User Account Pairing (`GLP-...`):** If the user pastes a `GLP-XXXX-XXXX-XXXX-XXXX` code, connect it immediately (`spray_cli.py pair-owner --code <GLP> --card`, which calls `POST /api/mcp/pairings/connect`) so claims and placements post under their personal account.

## Commands (Single Flat Command on Pi)
- **Target ANY city or part of a city for maximum high-traffic easy-access land (sends inline `🚀 Make Max Land Now` buttons):**
  `python3 ~/sprayland-agent-kit/bin/spray_target.py plan --area "<city or neighborhood>" --notify`
- Execute max-land claiming on an active target campaign:
  `python3 ~/sprayland-agent-kit/bin/spray_target.py run --campaign <camp_id> --max-claims 20 --notify`
- List active target campaigns:
  `python3 ~/sprayland-agent-kit/bin/spray_target.py list --card`
- Scout next verified wide-open plaza (SF -> Bay Area -> CA -> US -> Global) with inline buttons:
  `python3 ~/sprayland-agent-kit/bin/spray_scout.py scout --notify`
- Scout a specific city or landmark with inline buttons:
  `python3 ~/sprayland-agent-kit/bin/spray_scout.py scout --place "<city>" --notify`
- Claim a staged candidate spot directly:
  `python3 ~/sprayland-agent-kit/bin/spray_scout.py claim --candidate <c_id> --card`
- Approve & Keep Going (auto-claim outward across verified wide-open plazas):
  `python3 ~/sprayland-agent-kit/bin/spray_scout.py auto-claim --candidate <c_id> --max-claims 3 --card`
- Connect user's GLP pairing code:
  `python3 ~/sprayland-agent-kit/bin/spray_cli.py pair-owner --code <GLP-CODE> --card`
