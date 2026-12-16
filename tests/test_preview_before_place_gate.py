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

    def test_one_tap_batch_auto_claim_sequential_slots_and_burst_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            g0 = _write_sample_rocket(sdir / "c0.glb", 0)
            g1 = _write_sample_rocket(sdir / "c1.glb", 1)
            g2 = _write_sample_rocket(sdir / "c2.glb", 2)

            # 1) Staging 2 separate single previews within 15 min triggers batch_detected advisory
            with (
                patch.object(sm, "call_studio_render_preview", return_value=None),
                patch.object(sm, "send_photo", return_value={"ok": True, "result": {"message_id": 501}}),
            ):
                p1 = sm.stage_local_glb_preview(glb_path_in=g0, parcel_id="GLAND-DEMO4001", title="Solo One", send_tg=True, state_dir=sdir)
                p2 = sm.stage_local_glb_preview(glb_path_in=g1, parcel_id="GLAND-DEMO4002", title="Solo Two", send_tg=True, state_dir=sdir)
            self.assertTrue(p1["ok"])
            self.assertFalse(p1.get("batch_detected", False))
            self.assertTrue(p2["ok"])
            self.assertTrue(p2.get("batch_detected"))
            self.assertIn("spray_batch.py create", p2.get("batch_hint", ""))

            # 2) Multi-land batch with per-item `claim` specs (including a dynamic PENDING parcel, 429 retry, and 409 already-claimed)
            items = [
                {
                    "glb_path": str(g0),
                    "parcel_id": "GLAND-DEMO5001",
                    "land_name": "Alpha Plot",
                    "title": "Alpha Model",
                    "claim": {"lat": 37.751, "lng": -122.431, "customName": "Alpha Plot", "volume": {"widthMeters": 18, "depthMeters": 18, "heightMeters": 12}},
                },
                {
                    "glb_path": str(g1),
                    "parcel_id": "PENDING-2",
                    "land_name": "Beta Plot",
                    "title": "Beta Model",
                    "claim": {"lat": 37.752, "lng": -122.431, "customName": "Beta Plot", "volume": {"widthMeters": 18, "depthMeters": 18, "heightMeters": 12}},
                },
                {
                    "glb_path": str(g2),
                    "parcel_id": "GLAND-DEMO5003",
                    "land_name": "Gamma Plot",
                    "title": "Gamma Model",
                    "claim": {"lat": 37.753, "lng": -122.431, "customName": "Gamma Plot", "volume": {"widthMeters": 18, "depthMeters": 18, "heightMeters": 12}},
                },
            ]
            with (
                patch.object(sb, "send_photo", return_value={"ok": True, "result": {"message_id": 888}}),
                patch.object(sb, "send_telegram", return_value={"ok": True, "result": {"message_id": 889}}),
            ):
                created = sb.create_review_batch(
                    parcel_id="",
                    land_name="Multi-Land Line",
                    batch_title="Three-Land Drop",
                    items=items,
                    render_pbr=False,
                    send_tg=True,
                    state_dir=sdir,
                )
            self.assertTrue(created["ok"], created)
            bid = created["batch_id"]
            batch = created["batch"]

            # Hub card surfaces direct 1-tap `spl:btgo:<bid>:a:all` button + multi-land summary
            htxt, hrows = sb.format_batch_hub_card(batch)
            self.assertIn("3 lands (3 auto-claimed sequentially)", htxt)
            self.assertIn("One-tap self-sign", htxt)
            cbs = [b.get("callback_data", "") for r in hrows for b in r]
            self.assertIn(f"spl:btgo:{bid}:a:all", cbs)
            self.assertIn(f"spl:btaa:{bid}:h", cbs)
            self.assertTrue(any(c.startswith(f"spl:btrv:{bid}:") for c in cbs))

            # Execute 1-tap Approve & Place All in live gateway context: claim -> place -> claim(429->ok, dynamic pid) -> place -> claim(409) -> place
            events: list[str] = []
            beta_attempts = {"n": 0}

            def _fake_claim(tool, args, **kw):
                self.assertEqual(tool, "claim_land")
                cname = args.get("customName")
                if cname == "Alpha Plot":
                    events.append("claim:Alpha")
                    return {"ok": True, "data": {"claimed": True, "parcelId": "GLAND-DEMO5001"}}
                if cname == "Beta Plot":
                    beta_attempts["n"] += 1
                    events.append(f"claim:Beta:{beta_attempts['n']}")
                    if beta_attempts["n"] == 1:
                        return {"ok": False, "http_status": 429, "error": "Slot unlock propagating"}
                    return {"ok": True, "data": {"claimed": True, "parcelId": "GLAND-DEMO5002"}}
                events.append("claim:Gamma:409")
                return {"ok": False, "http_status": 409, "error": "Parcel already claimed"}

            def _fake_place(tool, args, **kw):
                self.assertIn(tool, ("load_3d_model_on_land", "put_sculpture_on_land"))
                events.append(f"place:{args['title']}@{args['parcelId']}")
                return {"ok": True, "data": {"status": "executed_by_agent", "sculptureId": f"sc_{args['parcelId']}"}}

            gw_env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_KERNEL_", "HERMES_RPC_"))}
            gw_env["HERMES_AGENT"] = "true"
            fake_gw = types.ModuleType("gateway.run")
            with (
                patch.dict(os.environ, gw_env, clear=True),
                patch.dict(sys.modules, {"gateway.run": fake_gw}),
                patch.object(sb, "call_mcp_tool", side_effect=_fake_claim),
                patch("spray_http.call_mcp_tool", side_effect=_fake_place),
            ):
                secret = sm.register_inline_ui_gate(_DummyTgApp())
                with sm.human_inline_button_context(secret):
                    pub = sb.publish_approved_batch(
                        bid,
                        mode="agent",
                        approve_all_first=True,
                        pace_s=0.0,
                        state_dir=sdir,
                    )
            self.assertTrue(pub["ok"], pub)
            self.assertEqual(pub["live"], 3)
            self.assertEqual(pub["claimed"], 2)  # Alpha + Beta newly claimed; Gamma already claimed (409)
            self.assertEqual(pub["failed"], 0)
            self.assertEqual(
                events,
                [
                    "claim:Alpha",
                    "place:Alpha Model@GLAND-DEMO5001",
                    "claim:Beta:1",
                    "claim:Beta:2",
                    "place:Beta Model@GLAND-DEMO5002",
                    "claim:Gamma:409",
                    "place:Gamma Model@GLAND-DEMO5003",
                ],
            )
            self.assertIn("https://spray.land/?land=GLAND-DEMO5001", pub["card"])
            self.assertIn("https://spray.land/?land=GLAND-DEMO5002", pub["card"])
            self.assertIn("https://spray.land/?land=GLAND-DEMO5003", pub["card"])

    def test_overlap_nudge_dx_dy_dz_no_keyerror_and_actionable_batch_error_recovery(self) -> None:
        import spray_validate as sv

        # 1) Overlap nudge with dx/dy/dz anchorOffset must NEVER throw KeyError('y') and should shift inward!
        calls: list[dict] = []

        def _fake_mcp(tool, args, **kw):
            calls.append(dict(args))
            if len(calls) == 1:
                return {"ok": False, "http_status": 409, "error": "Sculpture overlaps existing artwork"}
            return {"ok": True, "data": {"sculptureId": "sc_nudged_ok"}}

        res = sv.submit_mcp_with_self_heal(
            "load_3d_model_on_land",
            {
                "parcelId": "GLAND-DEMO6001",
                "title": "Edge Pillar",
                "description": "Tall corner pillar placed near the outer edge of the land.",
                "anchorOffset": {"dx": -56.0, "dy": 0.0, "dz": 0.0, "yaw": 0.0, "scale": 1.0},
            },
            call_fn=_fake_mcp,
            mode="agent",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(calls), 2)
        self.assertIn("dx", calls[1]["anchorOffset"])
        self.assertNotIn("x", calls[1]["anchorOffset"])
        self.assertAlmostEqual(calls[1]["anchorOffset"]["dx"], -54.2, places=2)  # Nudged inward from -56 toward 0!
        self.assertAlmostEqual(calls[1]["anchorOffset"]["dy"], 0.0, places=2)

        # 2) format_user_error never exposes raw "'y'" or KeyError to users
        info = sv.format_user_error(KeyError("y"), item_name="Edge Pillar")
        self.assertNotEqual(info["summary"].strip(), "'y'")
        self.assertNotIn("KeyError", info["summary"])
        self.assertIn("Edge Pillar", info["summary"])
        self.assertTrue(info["hint"])

        # 3) Unexpected per-item exception inside publish_approved_batch is caught cleanly, keeps placing rest,
        #    resets batch status (never stuck in 'publishing'), and provides concrete recovery buttons!
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            g0 = _write_sample_rocket(sdir / "e0.glb", 0)
            g1 = _write_sample_rocket(sdir / "e1.glb", 1)
            g2 = _write_sample_rocket(sdir / "e2.glb", 2)
            created = sb.create_review_batch(
                parcel_id="GLAND-DEMO6001",
                land_name="Ocean Plaza",
                batch_title="Plaza Trio",
                items=[
                    {"glb_path": str(g0), "title": "Pillar One"},
                    {"glb_path": str(g1), "title": "Pillar Two"},
                    {"glb_path": str(g2), "title": "Pillar Three"},
                ],
                render_pbr=False,
                send_tg=False,
                state_dir=sdir,
            )
            bid = created["batch_id"]

            def _boom_on_second(draft_id, **_kw):
                d = sm.load_draft(draft_id, sdir)
                t = (d.get("place_params") or {}).get("title")
                if t == "Pillar Two":
                    raise KeyError("y")
                return {"ok": True, "parcelId": "GLAND-DEMO6001", "requiresConfirmation": False}

            gw_env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_KERNEL_", "HERMES_RPC_"))}
            gw_env["HERMES_AGENT"] = "true"
            fake_gw = types.ModuleType("gateway.run")
            with (
                patch.dict(os.environ, gw_env, clear=True),
                patch.dict(sys.modules, {"gateway.run": fake_gw}),
                patch.object(sb, "approve_and_place_draft", side_effect=_boom_on_second),
            ):
                secret = sm.register_inline_ui_gate(_DummyTgApp())
                with sm.human_inline_button_context(secret):
                    pub = sb.publish_approved_batch(bid, mode="agent", approve_all_first=True, pace_s=0.0, state_dir=sdir)

            self.assertTrue(pub["ok"], pub)
            self.assertEqual(pub["live"], 2)  # Pillar One & Pillar Three still placed!
            self.assertEqual(pub["failed"], 1)
            self.assertEqual(pub["remaining"], 1)
            self.assertNotIn("'y'", pub["card"])
            self.assertIn("Pillar Two", pub["card"])
            self.assertIn("Options:", pub["card"])
            cbs = [b.get("callback_data", "") for r in pub["inline_rows"] for b in r]
            self.assertIn(f"spl:btgo:{bid}:a", cbs)
            self.assertIn(f"spl:btgo:{bid}:h", cbs)
            self.assertIn(f"spl:btfl:{bid}", cbs)
            self.assertIn(f"spl:btsm:{bid}", cbs)
            # Batch must NOT remain stuck in "publishing"
            b_after = sb.load_batch(bid, sdir)
            self.assertEqual(b_after["status"], "paused")
            self.assertEqual(sb.first_failed_index(b_after), 1)

            # Skip Failed marks Pillar Two skipped cleanly
            sk = sb.skip_failed_items(bid, state_dir=sdir)
            self.assertTrue(sk["ok"])
            self.assertEqual(sk["skipped"], 1)
            self.assertIsNone(sb.first_failed_index(sk["batch"]))

            # Fallback recovery card helper also includes plain-English diagnosis + recovery buttons
            rcard, rrows = sb.build_batch_error_recovery_card(b_after, KeyError("y"), mode="agent", item_name="Pillar Two")
            self.assertNotIn("'y'", rcard)
            self.assertIn("Options:", rcard)
            self.assertTrue(len(rrows) >= 2)

    def test_midpoint_resume_and_live_status_pill(self) -> None:
        """Interrupted/paused batches must resume right where they left off and push live pop-up pill status."""
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            g0 = _write_sample_rocket(sdir / "r0.glb", 0)
            g1 = _write_sample_rocket(sdir / "r1.glb", 1)
            g2 = _write_sample_rocket(sdir / "r2.glb", 2)
            created = sb.create_review_batch(
                parcel_id="GLAND-DEMO7001",
                land_name="Harbor Walk",
                batch_title="Harbor Lanterns",
                items=[
                    {"glb_path": str(g0), "title": "Lantern One"},
                    {"glb_path": str(g1), "title": "Lantern Two"},
                    {"glb_path": str(g2), "title": "Lantern Three"},
                ],
                render_pbr=False,
                send_tg=False,
                state_dir=sdir,
            )
            bid = created["batch_id"]
            b = sb.load_batch(bid, sdir)
            assert b is not None
            # Simulate an interrupted batch: item 0 already placed, items 1 & 2 approved, interrupted mid-publish
            b["items"][0]["decision"] = "placed"
            b["items"][1]["decision"] = "approved"
            b["items"][2]["decision"] = "approved"
            b["status"] = "publishing"
            b["publish_mode"] = "agent"
            sb.save_batch(b, sdir)

            resumable = sb.list_resumable_batches(state_dir=sdir)
            self.assertEqual(len(resumable), 1)
            entry = resumable[0]
            self.assertEqual(entry["batch_id"], bid)
            self.assertTrue(entry["was_interrupted"])
            self.assertEqual(entry["done"], 1)
            self.assertEqual(entry["remaining"], 2)
            self.assertEqual(entry["next_num"], 2)
            self.assertEqual(entry["next_title"], "Lantern Two")

            rcard, rrows = sb.format_batch_resume_card(b)
            self.assertIn("1/3", rcard)
            self.assertIn("#2 of 3 (Lantern Two)", rcard)
            rcbs = [btn.get("callback_data", "") for row in rrows for btn in row]
            self.assertIn(f"spl:btgo:{bid}:a", rcbs)
            self.assertIn(f"spl:btgo:{bid}:h", rcbs)

            placed_titles: list[str] = []
            pills: list[str] = []
            progress_updates: list[tuple[str, list]] = []

            def _fake_place(draft_id, **_kw):
                d = sm.load_draft(draft_id, sdir)
                placed_titles.append(str((d.get("place_params") or {}).get("title") or ""))
                return {"ok": True, "parcelId": "GLAND-DEMO7001", "requiresConfirmation": False}

            gw_env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_KERNEL_", "HERMES_RPC_"))}
            gw_env["HERMES_AGENT"] = "true"
            fake_gw = types.ModuleType("gateway.run")
            with (
                patch.dict(os.environ, gw_env, clear=True),
                patch.dict(sys.modules, {"gateway.run": fake_gw}),
                patch.object(sb, "approve_and_place_draft", side_effect=_fake_place),
            ):
                secret = sm.register_inline_ui_gate(_DummyTgApp())
                with sm.human_inline_button_context(secret):
                    pub = sb.publish_approved_batch(
                        bid,
                        mode="agent",
                        approve_all_first=False,
                        pace_s=0.0,
                        progress_cb=lambda txt, rows: progress_updates.append((txt, rows)),
                        pill_cb=lambda ptxt: pills.append(ptxt),
                        chat_id="999000111",
                        state_dir=sdir,
                    )

            self.assertTrue(pub["ok"], pub)
            # Item 0 MUST be skipped (never re-placed!)
            self.assertEqual(placed_titles, ["Lantern Two", "Lantern Three"])
            self.assertEqual(pub["already_done"], 1)
            self.assertEqual(pub["live"], 2)
            self.assertEqual(pub["total_done"], 3)
            self.assertEqual(pub["remaining"], 0)
            self.assertIn("Resumed cleanly after 1 already placed", pub["card"])
            self.assertIn("3/3 (100%)", pub["card"])

            # Live pop-up pill updates must reflect starting/placing/done with full-batch counts
            self.assertGreaterEqual(len(pills), 4)
            self.assertIn("Resuming from #2 of 3", pills[0])
            self.assertTrue(any("Placing #2 of 3: Lantern Two" in p for p in pills))
            self.assertTrue(any("Placing #3 of 3: Lantern Three" in p for p in pills))

            # Progress card rows must include Live Status toast pill button + Stop button
            self.assertTrue(progress_updates)
            live_cbs = [btn.get("callback_data", "") for row in progress_updates[0][1] for btn in row]
            self.assertIn(f"spl:btinfo:{bid}", live_cbs)
            self.assertIn(f"spl:btst:{bid}", live_cbs)

            # Completed batch persists chat_id & live_state, formats crisp toast <= 185 chars, and leaves resumable list
            done_b = sb.load_batch(bid, sdir)
            assert done_b is not None
            self.assertEqual(done_b["status"], "completed")
            self.assertEqual(done_b["chat_id"], "999000111")
            self.assertIsInstance(done_b.get("live_state"), dict)
            toast = sb.format_live_toast_text(done_b)
            self.assertLessEqual(len(toast), 185)
            self.assertIn("3/3", toast)
            self.assertEqual(sb.list_resumable_batches(state_dir=sdir), [])

    def test_overlap_nudger_steps_perpendicular_dz_around_wide_banner(self) -> None:
        """When inward dx still intersects a wide span (e.g. a banner), self-healer steps laterally in dz from base anchor."""
        import spray_validate as sv

        tried: list[tuple[float, float]] = []

        def _banner_collision(_tool, args, **_kw):
            anc = args.get("anchorOffset") or {}
            dx = float(anc.get("dx", 0.0))
            dz = float(anc.get("dz", 0.0))
            tried.append((dx, dz))
            # Banner spans X=[-56.3..+56.3], Z=[-0.6..+0.6]; pole has half-depth 1.5m -> collides whenever |dz| < 2.1m
            if abs(dx) <= 57.8 and abs(dz) < 2.1:
                return {"ok": False, "http_status": 409, "error": "Model overlaps existing sculpture."}
            return {"ok": True, "data": {"sculptureId": "sc_pole_cleared"}}

        res = sv.submit_mcp_with_self_heal(
            "load_3d_model_on_land",
            {
                "parcelId": "GLAND-DEMO7002",
                "title": "West Pole",
                "description": "Tall polished steel pole standing beside the west edge of the banner.",
                "anchorOffset": {"dx": -56.0, "dy": 0.0, "dz": 0.0, "yaw": 0.0, "scale": 1.0},
            },
            call_fn=_banner_collision,
            mode="agent",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(tried[0], (-56.0, 0.0))
        self.assertEqual(tried[1], (-54.2, 0.0))
        # Third attempt returns to original X=-56.0 and steps cleanly forward along dz=+2.8m to clear the banner!
        self.assertEqual(tried[2], (-56.0, 2.8))


if __name__ == "__main__":
    unittest.main()
