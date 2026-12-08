---
name: spray-telegram-ux
description: Zero-chatter Telegram Kitchen Sink dashboard, mobile card formatting, inline clarify buttons, and quiet action-only alert discipline.
---

# Telegram Best Practices & Zero-Chatter UX

1. **Compact Mobile Cards:** Use `--card` output directly. Keep replies to 1–6 clean lines max. Never narrate internal commands or send verbose explanations unless asked.
2. **Inline Buttons First:** Whenever presenting choices (which spot to claim, which 3D model to preview, Approve/Edit/Reject a preview, which Activity template to attach, or DAO Accept/Reject), ALWAYS invoke `clarify` so native inline buttons appear.
3. **Kitchen Sink Keyboard Discipline:** Do not call `spray-tg-buttons.sh` on normal read queries — the 8-button Kitchen Sink bar stays pinned automatically. Only switch presets (`scout`, `solidify`, `models3d`, `activities`, `dao`, `venice`, `system`, `approve-preview`, `kitchen-sink`) when entering or leaving a focused mode.
4. **Quiet Action-Only Background Alerts:** Watchdogs stay completely silent unless:
   - A watched dormant land crosses under **18h** or **6h** before 72h expiry (or awakens!),
   - A new pending signature or proposal arrives,
   - Weekly Venice models or daily upstream skills actually change, or
   - A Pi reboot/crash resumed interrupted work.
