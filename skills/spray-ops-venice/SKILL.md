---
name: spray-ops-venice
description: Optional weekly Venice.ai uncensored-first model auto-routing, daily upstream SPRAY.LAND skill & MCP tool sync, safe restart, and offline auto-resume.
---

# Model Auto-Router, Daily Skill Sync & Restart-Resume Ops

## Commands
- Inspect Venice daily budget & active 5-role model routing:
  `python3 ~/sprayland-agent-kit/bin/spray_venice.py status --card`
- Pull latest live Venice models, auto-apply upgrades & notify Telegram if changed:
  `python3 ~/sprayland-agent-kit/bin/spray_venice.py refresh --notify --restart-if-changed`
- Daily upstream sync (SHA-256 verified skills from `spray.land/.well-known/agent-skills/index.json` + `/primitives.md` + `/llms-full.txt` + live MCP tools):
  `python3 ~/sprayland-agent-kit/bin/spray_sync.py sync --notify --card`
- Safe settings-preserving restart & offline resume:
  `bash ~/sprayland-agent-kit/bin/spray_restart_safe.sh --reason manual`
- Inspect or resume interrupted offline jobs:
  `python3 ~/sprayland-agent-kit/bin/spray_resume.py resume --notify`
