---
name: spray-telegram-ux
description: Zero-chatter Telegram Kitchen Sink dashboard, mobile card formatting, inline clarify buttons, and quiet action-only alert discipline.
---

# Telegram Best Practices & Zero-Chatter UX

1. **Compact Mobile Cards:** Use `--card` output directly. Keep replies to 1–6 clean lines max. Never narrate internal commands or send verbose explanations unless asked.
2. **Image Delivered Before Reference / Question:** NEVER say `"preview above"` or call `clarify` asking about a visual unless `send_photo` (`preview-glb` / `preview-sign` / `preview-catalog` / `spray_batch.py create` / `spray_notify.py photo`) has ALREADY returned `"telegram_sent": true` (or `"ok": true` + `message_id`). When a preview script already sends inline Approve/Reject buttons, stop instead of repeating the question via `clarify`.
3. **Inline Buttons First:** For non-preview choices (which spot to claim, which Activity template to attach, or DAO Accept/Reject), invoke `clarify` so native inline buttons appear (never prefix the question with `❓`).
3. **Kitchen Sink Keyboard Discipline:** Do not call `spray-tg-buttons.sh` on normal read queries — the 8-button Kitchen Sink bar stays pinned automatically. Only switch presets (`scout`, `solidify`, `models3d`, `activities`, `dao`, `venice`, `system`, `approve-preview`, `kitchen-sink`) when entering or leaving a focused mode.
4. **Quiet Action-Only Background Alerts:** Watchdogs stay completely silent unless:
   - A watched dormant land crosses under **18h** or **6h** before 72h expiry (or awakens!),
   - A new pending signature or proposal arrives,
   - Weekly Venice models or daily upstream skills actually change, or
   - A Pi reboot/crash resumed interrupted work.
