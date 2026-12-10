#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

import spray_batch as sb
import spray_cli as sc
import spray_director as sd
import spray_http as sh
import spray_mesh_craft as smc
import spray_models3d as sm
import spray_notify as sn


class _DummyTgApp:
    bot = object()

    def add_handler(self, *_a, **_kw) -> None:
        pass


def _write_sample_rocket(path: Path, idx: int = 0) -> Path:
    _name, c1, c2, h, nose, fins, rings, extras = smc.ROCKET_RING_SPECS[idx % len(smc.ROCKET_RING_SPECS)]
    scene = smc.build_upright_rocket(
        body_color=c1,
        trim_color=c2,
        height_m=h,
        nose_style=nose,
        fin_count=fins,
        ring_count=rings,
        extras=extras,
    )
    glb_bytes, _meta = smc.export_scene_grounded_glb(scene, max_height_m=h)
    path.write_bytes(glb_bytes)
    return path


class TestPreviewBeforePlaceGate(unittest.TestCase):
    def test_single_preview_records_delivery_and_blocks_no_tg_or_agent_self_place(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            glb = _write_sample_rocket(sdir / "r0.glb", 0)

            # 1) --no-tg persists preview_delivered=False and warns loudly
            with patch.object(sm, "call_studio_render_preview", return_value=None):
                no_tg = sm.stage_local_glb_preview(
                    glb_path_in=glb,
                    parcel_id="GLAND-DEMO1001",
                    title="Test Figure",
                    description="Glossy figure staged without sending Telegram photo.",
                    send_tg=False,
                    state_dir=sdir,
                )
            self.assertTrue(no_tg["ok"])
            self.assertFalse(no_tg["telegram_sent"])
            self.assertFalse(no_tg["preview_delivered"])
            self.assertIn("NOT sent", no_tg["warning"])
            draft_no_tg = sm.load_draft(no_tg["draft"]["draft_id"], sdir)
            self.assertIsNotNone(draft_no_tg)
            self.assertFalse(draft_no_tg["preview_delivered"])

            # CLI stdout sanitizer must redact confirm_token
            sanitized = sm._sanitize_cli_output(no_tg)
            self.assertNotIn("confirm_token", sanitized["draft"])
            self.assertTrue(sanitized["draft"]["confirm_token_redacted"])

            # Blocked inside Hermes terminal (HERMES_AGENT=true) and execute_code kernel (HERMES_KERNEL_SENTINEL / HERMES_RPC_SOCKET)
            for env_patch in (
                {"HERMES_AGENT": "true"},
                {"HERMES_KERNEL_SENTINEL": "sentinel_123"},
                {"HERMES_RPC_SOCKET": "/tmp/hermes_rpc.sock"},
            ):
                with patch.dict(os.environ, env_patch, clear=False), patch.dict(sys.modules, {"gateway.run": None}):
                    res = sm.approve_and_place_draft(
                        draft_id=draft_no_tg["draft_id"],
                        confirm_token=draft_no_tg["confirm_token"],
                        mode="agent",
                        state_dir=sdir,
                    )
                self.assertFalse(res["ok"], f"Expected block for {env_patch}: {res}")
                self.assertIn("preview image", res["error"].lower())

            # Blocked even when HERMES_* env vars are stripped if targeting the default state dir with TELEGRAM_BOT_TOKEN set
            clean_env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_") and k != "AI_AGENT"}
            clean_env["SPRAYLAND_STATE_DIR"] = str(sdir)
            clean_env["TELEGRAM_BOT_TOKEN"] = "123456:fake-test-token"
            with patch.dict(os.environ, clean_env, clear=True):
                res_stripped = sm.approve_and_place_draft(
                    draft_id=draft_no_tg["draft_id"],
                    confirm_token=draft_no_tg["confirm_token"],
                    mode="agent",
                    state_dir=sdir,
                )
            self.assertFalse(res_stripped["ok"])
            self.assertIn("preview image", res_stripped["error"].lower())

            # 2) Failed sendPhoto MUST return ok=False and record preview_delivered=False
            with (
                patch.object(sm, "call_studio_render_preview", return_value=None),
                patch.object(sm, "send_photo", return_value={"ok": False, "error": "ConnectTimeout"}),
            ):
                failed = sm.stage_local_glb_preview(
                    glb_path_in=glb,
                    parcel_id="GLAND-DEMO1001",
                    title="Test Figure",
                    description="Glossy figure whose upload timed out.",
                    send_tg=True,
                    state_dir=sdir,
                )
            self.assertFalse(failed["ok"])
            self.assertFalse(failed["telegram_sent"])
            self.assertFalse(failed["preview_delivered"])
            self.assertIn("ConnectTimeout", failed["error"])

            # 3) Delivered sendPhoto stores message_id, STILL blocks agent self-approval, and allows live inline button click
            with (
                patch.object(sm, "call_studio_render_preview", return_value=None),
                patch.object(sm, "send_photo", return_value={"ok": True, "result": {"message_id": 4242}}),
            ):
                sent = sm.stage_local_glb_preview(
                    glb_path_in=glb,
                    parcel_id="GLAND-DEMO1001",
                    title="Test Figure",
                    description="Glossy figure delivered to Telegram first.",
                    send_tg=True,
                    state_dir=sdir,
                )
            self.assertTrue(sent["ok"])
            self.assertTrue(sent["telegram_sent"])
            self.assertTrue(sent["preview_delivered"])
            self.assertEqual(sent["preview_tg_message_id"], 4242)
            draft_sent = sm.load_draft(sent["draft"]["draft_id"], sdir)

            with patch.dict(os.environ, {"HERMES_KERNEL_SENTINEL": "s1"}, clear=False):
                blocked_self = sm.approve_and_place_draft(
                    draft_id=draft_sent["draft_id"],
                    confirm_token=draft_sent["confirm_token"],
                    mode="agent",
                    state_dir=sdir,
                )
            self.assertFalse(blocked_self["ok"])
            self.assertIn("cannot be placed automatically", blocked_self["error"].lower())

            # Inside live gateway inline-button context -> allowed!
            gw_env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_KERNEL_", "HERMES_RPC_"))}
            gw_env["HERMES_AGENT"] = "true"
            fake_gw = types.ModuleType("gateway.run")
            with (
                patch.dict(os.environ, gw_env, clear=True),
                patch.dict(sys.modules, {"gateway.run": fake_gw}),
                patch("spray_http.call_mcp_tool", return_value={"ok": True, "data": {"sculptureId": "sc_live_1"}}),
            ):
                secret = sm.register_inline_ui_gate(_DummyTgApp())
                with sm.human_inline_button_context(secret):
                    placed = sm.approve_and_place_draft(
                        draft_id=draft_sent["draft_id"],
                        confirm_token=draft_sent["confirm_token"],
                        mode="agent",
                        state_dir=sdir,
                    )
            self.assertTrue(placed["ok"], placed)

    def test_direct_mcp_placement_blocked_in_agent_shell_and_cli(self) -> None:
        with patch.dict(os.environ, {"HERMES_KERNEL_SENTINEL": "k1"}, clear=False):
            for tool, args in (
                ("load_3d_model_on_land", {"parcelId": "GLAND-DEMO1", "title": "X"}),
                ("put_sculpture_on_land", {"parcelId": "GLAND-DEMO1", "title": "X"}),
                ("batch_build_land", {"parcelId": "GLAND-DEMO1", "items": [{"title": "X"}]}),
            ):
                r = sh.call_mcp_tool(tool, args)
                self.assertFalse(r["ok"], f"Expected {tool} to be blocked")
                self.assertEqual(r.get("blocked"), "preview_review_required")

        with patch.object(sm, "is_telegram_preview_gated", return_value=True):
            rc = sc.cmd_mcp_call("load_3d_model_on_land", '{"parcelId":"GLAND-DEMO1","title":"X"}')
        self.assertFalse(rc["ok"])
        self.assertEqual(rc.get("blocked"), "preview_review_required")

    def test_batch_never_sends_buttons_if_sheet_photo_fails_and_supports_multi_land(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            glb = _write_sample_rocket(sdir / "r1.glb", 1)
            items = [
                {"glb_path": str(glb), "title": "Station One", "parcel_id": "GLAND-DEMO2001", "land_name": "North Station"},
                {"glb_path": str(glb), "title": "Station Two", "parcel_id": "GLAND-DEMO2002", "land_name": "South Station"},
            ]

            # Photo failure -> send_telegram MUST NOT be called!
            with (
                patch.object(sb, "send_photo", return_value={"ok": False, "error": "Network unreachable"}),
                patch.object(sb, "send_telegram") as mock_tg,
            ):
                fail_batch = sb.create_review_batch(
                    parcel_id="GLAND-DEMO2001",
                    land_name="Transit Line",
                    batch_title="Station Drop",
                    items=items,
                    render_pbr=False,
                    send_tg=True,
                    state_dir=sdir,
                )
            self.assertFalse(fail_batch["ok"])
            self.assertFalse(fail_batch["preview_delivered"])
            mock_tg.assert_not_called()

            # Photo succeeds -> send_photo strictly precedes send_telegram, and child drafts get per-item parcels + receipts
            order: list[str] = []

            def _ok_photo(*_a, **_kw):
                order.append("photo")
                return {"ok": True, "result": {"message_id": 777}}

            def _ok_msg(*_a, **_kw):
                order.append("buttons")
                return {"ok": True, "result": {"message_id": 778}}

            with patch.object(sb, "send_photo", side_effect=_ok_photo), patch.object(sb, "send_telegram", side_effect=_ok_msg):
                ok_batch = sb.create_review_batch(
                    parcel_id="GLAND-DEMO2001",
                    land_name="Transit Line",
                    batch_title="Station Drop",
                    items=items,
                    render_pbr=False,
                    send_tg=True,
                    state_dir=sdir,
                )
            self.assertTrue(ok_batch["ok"], ok_batch)
            self.assertTrue(ok_batch["preview_delivered"])
            self.assertEqual(order, ["photo", "buttons"])
            d0 = sm.load_draft(ok_batch["batch"]["items"][0]["draft_id"], sdir)
            d1 = sm.load_draft(ok_batch["batch"]["items"][1]["draft_id"], sdir)
            self.assertEqual(d0["parcel_id"], "GLAND-DEMO2001")
            self.assertEqual(d1["parcel_id"], "GLAND-DEMO2002")
            self.assertTrue(d0["preview_delivered"])
            self.assertEqual(d0["preview_tg_message_id"], 777)

            # Reject and stop remain usable even on failed-delivery batches under Telegram gate
            with patch.dict(os.environ, {"HERMES_AGENT": "true"}, clear=False):
                rej = sb.reject_all_batch(fail_batch["batch_id"], state_dir=sdir)
            self.assertTrue(rej["ok"])

    def test_send_photo_then_message_and_director_delivery_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "preview.png"
            p.write_bytes(b"\x89PNG\r\n\x1a\n")

            with (
                patch.object(sn, "send_photo", return_value={"ok": False, "error": "timeout"}),
                patch.object(sn, "send_telegram") as mock_msg,
            ):
                r_fail = sn.send_photo_then_message([(p, "Preview")], "Approve?")
            self.assertFalse(r_fail["ok"])
            self.assertFalse(r_fail["message_sent"])
            mock_msg.assert_not_called()

            seq: list[str] = []
            with (
                patch.object(sn, "send_photo", side_effect=lambda *_a, **_k: (seq.append("photo"), {"ok": True, "result": {"message_id": 11}})[1]),
                patch.object(sn, "send_telegram", side_effect=lambda *_a, **_k: (seq.append("msg"), {"ok": True, "result": {"message_id": 12}})[1]),
            ):
                r_ok = sn.send_photo_then_message([(p, "Preview")], "Approve?")
            self.assertTrue(r_ok["ok"])
            self.assertEqual(seq, ["photo", "msg"])
            self.assertEqual(r_ok["photo_message_ids"], [11])

            # Director rough concept fails cleanly if sendPhoto fails
            with patch.object(sd, "send_photo", return_value={"ok": False, "error": "502 Bad Gateway"}):
                c_fail = sd.create_concept_preview(
                    parcel_id="GLAND-DEMO3001",
                    idea="glossy mascot statue",
                    theme="retro toy",
                    offline=True,
                    send_tg=True,
                    state_dir=Path(td),
                )
            self.assertFalse(c_fail["ok"])
            self.assertFalse(c_fail["preview_delivered"])
            self.assertIn("502 Bad Gateway", c_fail["error"])


if __name__ == "__main__":
    unittest.main()
