---
name: spray-activities-dao
description: Operate SPRAY.LAND Open Primitives (Triggers, Surface Links, Cross-Land Object Transport, Physical Object Consensus Keys, 7 Activity Templates), Proposal Queues, Land DAOs, Land Chat, Deeds, and Marketplace across all 60+ MCP tools.
---

# SPRAY.LAND Open Primitives, Activities, Land DAO & Full 56-Tool Access

## Easy Model-to-Activity Wiring
After placing a previewed 3D model (`sculptureId`), immediately offer to bind interactive primitives to it:
- **Triggers (`create_trigger`):** `press_tap`, `move_drag`, `proximity_enter`, or `chat_command` (e.g. `/unlock`), optionally hidden (`isHidden: true`).
- **Surface Links (`create_link`):** `pull`, `send`, or `bidirectional` web/media/portal links attached to a Land or Sculpture face.
- **Cross-Land Transport (`propose_transport` / `execute_transport`):** Move a 3D Object to another Land (`featurePersistencePolicy: "keep_all"` default).
- **Physical Object Consensus Key (`register_consensus_key` / `get_consensus_status`):** 2+ distinct human cameras on-land within 120s.
- **Activities (`list_activity_templates` -> `validate_activity` -> `create_activity`):** Declarative `spray-activity-v1` games combining placed 3D models + primitives.

## Land DAO, Proposals, Chat & Marketplace
- List pending proposals:
  `python3 ~/sprayland-agent-kit/bin/spray_cli.py proposals --card`
- List pending signatures:
  `python3 ~/sprayland-agent-kit/bin/spray_cli.py pending-sigs --card`
- Universal call to ANY of SPRAY.LAND's 60+ MCP tools (auto-gates destructive/financial/DAO tools with `--dry-run` + `--confirm`):
  `python3 ~/sprayland-agent-kit/bin/spray_cli.py mcp-call <tool_name> --args-json '<json>' --mode hybrid`
