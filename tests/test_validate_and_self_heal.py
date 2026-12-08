#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

from spray_models3d import approve_and_place_draft, load_draft, stage_custom_generated_preview
from spray_validate import (
    DESC_MAX,
    DESC_MAX_WORDS,
    TITLE_MAX,
    sanitize_description,
    sanitize_land_name,
    sanitize_mcp_submission_args,
    sanitize_title,
    submit_mcp_with_self_heal,
)


class TestValidateAndSelfHeal(unittest.TestCase):
    def test_sanitizers_enforce_exact_sprayland_policy(self) -> None:
        long_desc = (
            "Custom 3D model generated for SPRAY.LAND: 3D extruded text reading 'SUCH PREMIUM PROPERTY. WOW!' "
            "in Open Sans Bold, smooth bevelled corners, various reflective polished metals (chrome, brushed steel, gold), "
            "text ring circling around a highly detailed authentic double-sided Dogecoin facing traffic https://spam.example.com"
        )
        clean_d = sanitize_description(long_desc)
        self.assertLessEqual(len(clean_d), DESC_MAX)
        self.assertGreaterEqual(len(clean_d), 10)
        self.assertLessEqual(len(clean_d.split()), DESC_MAX_WORDS)
        self.assertNotIn("https://", clean_d.lower())
        self.assertNotIn("example.com", clean_d.lower())

        long_title = "Official\nSuper Long Title Reading SUCH PREMIUM PROPERTY WOW Beyond Forty Eight Chars"
        clean_t = sanitize_title(long_title)
        self.assertNotIn("\n", clean_t)
        self.assertLessEqual(len(clean_t), TITLE_MAX)
        self.assertGreaterEqual(len(clean_t), 3)

        bad_land = "Official SPRAY.LAND Admin Plaza"
        clean_land = sanitize_land_name(bad_land)
        self.assertNotIn("spray", clean_land.lower())
        self.assertFalse(clean_land.lower().startswith("official"))
        self.assertLessEqual(len(clean_land), 48)

    def test_self_heal_catches_description_length_and_409_scale_and_overlap(self) -> None:
        calls = []

        def fake_mcp(tool, args, **_kwargs):
            calls.append(dict(args))
            if len(calls) == 1:
                # Simulate backend rejecting even stricter 120-char rule
                return {"ok": False, "http_status": 400, "error": "Description must be 120 characters or fewer."}
            if len(calls) == 2:
                # Simulate 409 parcel bounds error returning maxSafeScale
                return {"ok": False, "http_status": 409, "error": "Model exceeds bounds", "data": {"maxSafeScale": 0.65}}
            if len(calls) == 3:
                # Simulate 409 overlap error
                return {"ok": False, "http_status": 409, "error": "Placement overlaps existing artwork."}
            return {"ok": True, "data": {"sculptureId": "sc_healed_123"}}

        res = submit_mcp_with_self_heal(
            "load_3d_model_on_land",
            {
                "parcelId": "GLAND-TEST",
                "title": "SUCH PREMIUM PROPERTY. WOW!",
                "description": "A " + ("very detailed golden dogecoin monument " * 5),
                "modelScale": 1.0,
                "anchorOffset": {"x": 0.0, "y": 0.0, "z": 0.0},
            },
            call_fn=fake_mcp,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(len(calls), 4)
        self.assertLessEqual(len(calls[1]["description"]), 120)
        self.assertAlmostEqual(calls[2]["modelScale"], round(0.65 * 0.96, 3), places=3)
        self.assertNotEqual((calls[3]["anchorOffset"]["x"], calls[3]["anchorOffset"]["z"]), (0.0, 0.0))
        self.assertTrue(res.get("auto_adjustments"))

    def test_failed_placement_does_not_burn_token_and_retry_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            staged = stage_custom_generated_preview(
                prompt="neon cyber torii gate with very long description " + ("detail " * 40),
                parcel_id="GLAND-RETRY",
                offline=True,
                send_tg=False,
                state_dir=sdir,
            )
            self.assertTrue(staged["ok"])
            draft = staged["draft"]
            # Pre-flight sanitizer already capped description <= 240 chars and <= 45 words
            self.assertLessEqual(len(draft["place_params"]["description"]), DESC_MAX)
            self.assertLessEqual(len(draft["place_params"]["description"].split()), DESC_MAX_WORDS)

            # First placement fails due to transient 503 — draft & token must stay reusable!
            with patch("spray_http.call_mcp_tool", return_value={"ok": False, "http_status": 503, "error": "Temporary outage"}):
                r1 = approve_and_place_draft(
                    draft_id=draft["draft_id"],
                    confirm_token=draft["confirm_token"],
                    state_dir=sdir,
                )
            self.assertFalse(r1["ok"])
            self.assertEqual(load_draft(draft["draft_id"], sdir)["status"], "awaiting_approval")

            # Second placement with the SAME token succeeds cleanly!
            with patch("spray_http.call_mcp_tool", return_value={"ok": True, "data": {"sculptureId": "sc_ok_1"}}):
                r2 = approve_and_place_draft(
                    draft_id=draft["draft_id"],
                    confirm_token=draft["confirm_token"],
                    state_dir=sdir,
                )
            self.assertTrue(r2["ok"])
            self.assertEqual(load_draft(draft["draft_id"], sdir)["status"], "placed")

            # Replay after placement is strictly rejected!
            with patch("spray_http.call_mcp_tool", return_value={"ok": True, "data": {"sculptureId": "sc_ok_2"}}):
                r3 = approve_and_place_draft(
                    draft_id=draft["draft_id"],
                    confirm_token=draft["confirm_token"],
                    state_dir=sdir,
                )
            self.assertFalse(r3["ok"])

    def test_pending_mobile_signature_prompts_confirm_on_other_device(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            staged = stage_custom_generated_preview(
                prompt="coastal lighthouse monument",
                parcel_id="GLAND-DEMO0003",
                title="Lighthouse Beacon",
                description="Weathered stone lighthouse glowing warm amber along the pier.",
                offline=True,
                send_tg=False,
                state_dir=sdir,
            )
            self.assertTrue(staged["ok"])
            draft = staged["draft"]
            pending_resp = {
                "ok": True,
                "data": {
                    "status": "pending_mobile_signature",
                    "requiresMobileSignature": True,
                    "request": {
                        "id": "sigreq_394428fc-8573-403f-bd6e-b822992a5861",
                        "action": "create_sculpture",
                    },
                },
            }
            with patch("spray_http.call_mcp_tool", return_value=pending_resp):
                res = approve_and_place_draft(
                    draft_id=draft["draft_id"],
                    confirm_token=draft["confirm_token"],
                    state_dir=sdir,
                )
            self.assertTrue(res["ok"])
            self.assertTrue(res["requiresConfirmation"])
            self.assertEqual(load_draft(draft["draft_id"], sdir)["status"], "pending_confirmation")
            self.assertIn("Confirm on Your Other Device", res["card"])
            self.assertIn("confirm the transaction", res["card"].lower())
            self.assertNotIn("sigreq_", res["card"])
            self.assertNotIn("create_sculpture", res["card"])
            self.assertNotIn("`", res["card"])

            # Re-tapping inline Approve while STILL pending on SPRAY.LAND must NOT throw a raw status error!
            def _still_pending(tool, args, **kw):
                if tool == "list_pending_signatures":
                    return {
                        "ok": True,
                        "data": {
                            "requests": [
                                {"id": "sigreq_394428fc-8573-403f-bd6e-b822992a5861", "status": "pending", "expiresAt": "2099-01-01T00:00:00Z"},
                            ]
                        },
                    }
                return {"ok": True, "data": {}}

            from types import SimpleNamespace
            from spray_models3d import human_inline_button_context, register_inline_ui_gate

            gate_tok = register_inline_ui_gate(SimpleNamespace(add_handler=lambda *a, **k: None, bot=object()))
            with patch("spray_models3d.call_mcp_tool", side_effect=_still_pending), \
                 human_inline_button_context(gate_tok):
                re_tap = approve_and_place_draft(
                    draft_id=draft["draft_id"],
                    confirm_token=draft["confirm_token"],
                    mode="hybrid",
                    allow_inline_refresh=True,
                    state_dir=sdir,
                )
            self.assertTrue(re_tap["ok"])
            self.assertTrue(re_tap["alreadyPending"])
            self.assertIn("Already Submitted", re_tap["card"])
            self.assertNotIn("drf_", re_tap["card"])
            self.assertNotIn("pending_confirmation", re_tap["card"])

            # Tapping 'Place Instantly' (mode="agent") on a pending_confirmation draft executes live immediately!
            exec_resp = {
                "ok": True,
                "data": {
                    "status": "executed_by_agent",
                    "request": {"id": "sigreq_direct", "status": "executed", "result": {"sculpture": {"id": "sc_live_1"}}},
                },
            }
            with patch("spray_http.call_mcp_tool", return_value=exec_resp), \
                 human_inline_button_context(gate_tok):
                instant = approve_and_place_draft(
                    draft_id=draft["draft_id"],
                    confirm_token=draft["confirm_token"],
                    mode="agent",
                    allow_inline_refresh=True,
                    state_dir=sdir,
                )
            self.assertTrue(instant["ok"])
            self.assertFalse(instant["requiresConfirmation"])
            self.assertEqual(load_draft(draft["draft_id"], sdir)["status"], "placed")
            self.assertIn("Placed Live", instant["card"])

    def test_expired_pending_draft_auto_resubmits_on_inline_tap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            staged = stage_custom_generated_preview(
                prompt="golden obelisk monument",
                parcel_id="GLAND-DEMO0003",
                title="Obelisk",
                description="Golden obelisk standing tall at the center of Times Square.",
                offline=True,
                send_tg=False,
                state_dir=sdir,
            )
            draft = staged["draft"]
            first_pending = {
                "ok": True,
                "data": {
                    "status": "pending_mobile_signature",
                    "requiresMobileSignature": True,
                    "request": {"id": "sigreq_old_expired", "status": "pending"},
                },
            }
            with patch("spray_http.call_mcp_tool", return_value=first_pending):
                r1 = approve_and_place_draft(draft_id=draft["draft_id"], confirm_token=draft["confirm_token"], state_dir=sdir)
            self.assertTrue(r1["ok"])
            self.assertEqual(load_draft(draft["draft_id"], sdir)["status"], "pending_confirmation")

            # Simulate old signature expired (not in list_pending_signatures, not yet on land) -> auto-resubmits fresh!
            def _expired_check(tool, args, **kw):
                if tool == "list_pending_signatures":
                    return {"ok": True, "data": {"requests": []}}
                if tool == "get_land":
                    return {"ok": True, "data": {"sculptures": []}}
                return {"ok": True, "data": {}}

            new_pending = {
                "ok": True,
                "data": {
                    "status": "pending_mobile_signature",
                    "requiresMobileSignature": True,
                    "request": {"id": "sigreq_brand_new", "status": "pending"},
                },
            }
            from types import SimpleNamespace
            from spray_models3d import human_inline_button_context, register_inline_ui_gate

            gate_tok = register_inline_ui_gate(SimpleNamespace(add_handler=lambda *a, **k: None, bot=object()))
            with patch("spray_models3d.call_mcp_tool", side_effect=_expired_check), \
                 patch("spray_http.call_mcp_tool", return_value=new_pending), \
                 human_inline_button_context(gate_tok):
                r2 = approve_and_place_draft(
                    draft_id=draft["draft_id"],
                    confirm_token=draft["confirm_token"],
                    mode="hybrid",
                    allow_inline_refresh=True,
                    state_dir=sdir,
                )
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["requiresConfirmation"])
            self.assertEqual(load_draft(draft["draft_id"], sdir)["placement_result"]["request"]["id"], "sigreq_brand_new")

    def test_duplicate_pending_signature_blocked_and_resubmit_allowed(self) -> None:
        import spray_http as sh

        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            # Simulate linked owner pairing
            (sdir / "owner_pairing.json").write_text(
                '{"pairingCode":"GLP-TEST-1111-2222-3333","label":"tester"}\n',
                encoding="utf-8",
            )
            posted_tools = []

            def _fake_http(method, url, headers=None, body=None, timeout=40.0):
                tname = ((body or {}).get("params") or {}).get("name")
                posted_tools.append(tname)
                if tname == "list_pending_signatures":
                    return (
                        200,
                        {
                            "result": {
                                "structuredContent": {
                                    "requests": [
                                        {
                                            "id": "sigreq_dup_1",
                                            "status": "pending",
                                            "action": "create_sculpture",
                                            "parcelId": "GLAND-DEMO0001",
                                            "summaryTitle": 'Place "Gallery Ad Sign"',
                                            "payload": {"title": "Gallery Ad Sign"},
                                        },
                                        {
                                            "id": "sigreq_vol_1",
                                            "status": "pending",
                                            "action": "update_land_volume",
                                            "parcelId": "GLAND-DEMO0001",
                                        },
                                    ]
                                }
                            }
                        },
                        {},
                    )
                return (200, {"result": {"structuredContent": {"ok": True, "status": "pending_mobile_signature"}}}, {})

            fake_pair = {"pairingCode": "GLP-TEST-1111-2222-3333", "label": "tester"}
            with patch.object(sh, "get_owner_pairing", return_value=fake_pair), \
                 patch.object(sh, "http_request_json", side_effect=_fake_http):
                # Same title blocked!
                b1 = sh.call_mcp_tool(
                    "load_3d_model_on_land",
                    {"parcelId": "GLAND-DEMO0001", "title": "Gallery Ad Sign"},
                    mode="hybrid",
                    state_dir=sdir,
                )
                self.assertFalse(b1["ok"])
                self.assertTrue(b1.get("duplicate_pending"))
                self.assertEqual(b1.get("http_status"), 409)

                # Slight iteration variant ("v2") ALSO blocked!
                b2 = sh.call_mcp_tool(
                    "load_3d_model_on_land",
                    {"parcelId": "GLAND-DEMO0001", "title": "Gallery Ad Sign v2"},
                    mode="owner",
                    state_dir=sdir,
                )
                self.assertFalse(b2["ok"])
                self.assertTrue(b2.get("duplicate_pending"))

                # Duplicate land resize on same land blocked!
                b3 = sh.call_mcp_tool(
                    "update_land_volume",
                    {"parcelId": "GLAND-DEMO0001", "widthMeters": 28},
                    mode="owner",
                    state_dir=sdir,
                )
                self.assertFalse(b3["ok"])
                self.assertTrue(b3.get("duplicate_pending"))

                # Genuinely different title on the same land IS allowed!
                ok_diff = sh.call_mcp_tool(
                    "load_3d_model_on_land",
                    {"parcelId": "GLAND-DEMO0001", "title": "Plaza Event Banner"},
                    mode="owner",
                    state_dir=sdir,
                )
                self.assertTrue(ok_diff["ok"])

                # Explicit allow_duplicate=True (human tapped Resubmit Fresh button) IS allowed!
                ok_force = sh.call_mcp_tool(
                    "load_3d_model_on_land",
                    {"parcelId": "GLAND-DEMO0001", "title": "Gallery Ad Sign"},
                    mode="owner",
                    state_dir=sdir,
                    allow_duplicate=True,
                )
                self.assertTrue(ok_force["ok"])

            self.assertEqual(posted_tools.count("load_3d_model_on_land"), 2)

    def test_ad_sign_with_coinbase_never_builds_coin(self) -> None:
        from spray_mesh_craft import craft_precision_glb, parse_typography_and_coin_intent

        prompt = "white teal framed ad sign reading 'AR ART GALLERY OPEN' buy now at coinbase.com"
        intent = parse_typography_and_coin_intent(prompt)
        self.assertTrue(intent["has_sign"])
        self.assertFalse(intent["has_coin"])
        self.assertFalse(intent["ring_mode"])

        glb, meta = craft_precision_glb(prompt, max_height_m=3.6, use_venice_art=False)
        self.assertEqual(glb[:4], b"glTF")
        self.assertTrue(meta["within_limits"])
        # Flat sign panel is much thinner in depth (Z) than width (X) & height (Y)!
        w, h, d = meta["dimensions_m"]
        self.assertGreater(w, d * 5.0)
        self.assertGreater(h, d * 5.0)

    def test_glb_orientation_auditor_catches_double_flipped_and_mirrored_signs(self) -> None:
        import base64
        import numpy as np
        import trimesh
        from PIL import Image
        import spray_http as sh
        from spray_mesh_craft import (
            build_double_sided_relief_coin,
            build_textured_sign_panel,
            export_scene_grounded_glb,
            make_pbr_material,
        )
        from spray_validate import inspect_glb_orientation

        tex = Image.new("RGBA", (64, 64), (250, 250, 251, 255))

        # 1. Exact reproduction of buggy build_ad.py double-flipped V (v = 1 - y before trimesh export!)
        W, H, D = 3.66, 4.68, 0.10
        bad_panel = trimesh.creation.box(extents=[W, H, D])
        bad_uv = np.zeros((len(bad_panel.vertices), 2))
        for i, (vx, vy, vz) in enumerate(bad_panel.vertices):
            u = (vx + W / 2) / W
            v = 1.0 - (vy + H / 2) / H  # BUG: double-flips on trimesh glTF export!
            if vz < 0:
                u = 1.0 - u
            bad_uv[i] = [u, v]
        bad_panel.visual = trimesh.visual.TextureVisuals(
            uv=bad_uv, material=make_pbr_material("white", texture=tex)
        )
        bad_glb = bad_panel.export(file_type="glb")
        audit_bad = inspect_glb_orientation(bad_glb)
        self.assertFalse(audit_bad["ok"])
        self.assertTrue(audit_bad["v_inverted"])

        # Hard gate in call_mcp_tool blocks upside-down GLB BEFORE any HTTP request!
        with patch.object(sh, "http_request_json") as mock_http:
            res = sh.call_mcp_tool(
                "load_3d_model_on_land",
                {
                    "parcelId": "GLAND-DEMO0001",
                    "title": "Gallery Ad Sign",
                    "modelFormat": "glb",
                    "modelBase64": base64.b64encode(bad_glb).decode("ascii"),
                },
                mode="agent",
                allow_duplicate=True,
            )
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("orientation_error"))
            self.assertEqual(res.get("http_status"), 422)
            mock_http.assert_not_called()

        # 2. Horizontally mirrored front quad (U reversed left-to-right) also flagged!
        verts = np.array([[-1.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 2.0, 0.0], [-1.0, 2.0, 0.0]])
        faces = np.array([[0, 1, 2], [0, 2, 3]])
        mir_uv = np.array([[1.0, 0.0], [0.0, 0.0], [0.0, 1.0], [1.0, 1.0]])
        mir_quad = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
        mir_quad.visual = trimesh.visual.TextureVisuals(
            uv=mir_uv, material=make_pbr_material("white", texture=tex)
        )
        audit_mir = inspect_glb_orientation(mir_quad.export(file_type="glb"))
        self.assertFalse(audit_mir["ok"])
        self.assertTrue(audit_mir["u_mirrored"])
        self.assertFalse(audit_mir["v_inverted"])

        # 3. Official build_textured_sign_panel (single- & double-sided) passes cleanly!
        good_scene_1 = build_textured_sign_panel(tex, width_m=3.66, height_m=4.68, double_sided=False)
        good_glb_1, _ = export_scene_grounded_glb(good_scene_1, max_height_m=4.68)
        a1 = inspect_glb_orientation(good_glb_1)
        self.assertTrue(a1["ok"], a1)
        self.assertFalse(a1["v_inverted"])
        self.assertFalse(a1["u_mirrored"])

        good_scene_2 = build_textured_sign_panel(tex, back_img=tex, width_m=3.66, height_m=4.68, double_sided=True)
        good_glb_2, _ = export_scene_grounded_glb(good_scene_2, max_height_m=4.68)
        a2 = inspect_glb_orientation(good_glb_2)
        self.assertTrue(a2["ok"], a2)
        self.assertFalse(a2["v_inverted"])
        self.assertFalse(a2["u_mirrored"])

        # 4. Double-sided relief coin passes cleanly!
        coin_sc = build_double_sided_relief_coin("gold token", front_img=tex, back_img=tex, use_venice_art=False, rings=10, sectors=24)
        coin_glb, _ = export_scene_grounded_glb(coin_sc, max_height_m=2.4)
        ac = inspect_glb_orientation(coin_glb)
        self.assertTrue(ac["ok"], ac)

    def test_fake_flat_preview_blocked_and_rotation_radians_normalized(self) -> None:
        import math
        from PIL import Image
        from spray_models3d import (
            _save_draft,
            approve_and_place_draft,
            stage_custom_generated_preview,
            stage_textured_sign_preview,
        )
        from spray_validate import normalize_model_rotation_y_rad, sanitize_mcp_submission_args

        # Degree values passed to modelRotationY are converted to radians; valid radians stay unchanged
        rad_180, conv = normalize_model_rotation_y_rad(180.0)
        self.assertTrue(conv)
        self.assertAlmostEqual(rad_180, math.pi, places=5)
        rad_ok, conv_ok = normalize_model_rotation_y_rad(1.5708)
        self.assertFalse(conv_ok)
        self.assertAlmostEqual(rad_ok, 1.5708, places=5)

        san, notes = sanitize_mcp_submission_args(
            "load_3d_model_on_land",
            {"title": "Gallery Ad Sign", "description": "Clean upright billboard sign on land.", "modelRotationY": 180.0},
        )
        self.assertAlmostEqual(san["modelRotationY"], math.pi, places=5)
        self.assertTrue(any("rad" in n for n in notes))

        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            # Precision custom sign with rotation_y=180 bakes facing_deg -> modelRotationY stays 0.0 (no double rotate!)
            st = stage_custom_generated_preview(
                prompt="white framed sign reading 'HELLO WORLD'",
                parcel_id="GLAND-DEMO0001",
                title="Hello Sign",
                rotation_y=180.0,
                offline=True,
                send_tg=False,
                state_dir=sdir,
            )
            self.assertTrue(st["ok"], st)
            self.assertEqual(st["draft"]["place_params"]["modelRotationY"], 0.0)

            # Tamper preview_engine to fake 2D "artwork_flat" -> approve_and_place_draft MUST block!
            draft = dict(st["draft"])
            draft["preview_engine"] = "artwork_flat"
            _save_draft(draft, sdir)
            blocked = approve_and_place_draft(
                draft_id=draft["draft_id"],
                confirm_token=draft["confirm_token"],
                mode="agent",
                state_dir=sdir,
            )
            self.assertFalse(blocked["ok"])
            self.assertIn("flat 2D", blocked["error"])

            # stage_textured_sign_preview builds upright framed sign with yaw in anchorOffset.yaw & modelRotationY=0.0
            img_p = sdir / "poster.png"
            Image.new("RGB", (200, 260), (245, 248, 250)).save(img_p)
            with patch("spray_models3d.call_studio_render_preview", return_value=None):
                ps = stage_textured_sign_preview(
                    front_image=img_p,
                    parcel_id="GLAND-DEMO0001",
                    title="Poster Sign",
                    width_m=3.66,
                    height_m=4.68,
                    double_sided=True,
                    yaw_deg=180.0,
                    offset=[0.0, 57.78, -0.13],
                    send_tg=False,
                    state_dir=sdir,
                )
            self.assertTrue(ps["ok"], ps)
            self.assertTrue(ps["orientation_audit"]["ok"])
            self.assertEqual(ps["draft"]["place_params"]["modelRotationY"], 0.0)
            self.assertEqual(ps["draft"]["place_params"]["anchorOffset"]["yaw"], 180.0)
            self.assertEqual(ps["draft"]["preview_engine"], "software_specular")

    def test_floating_disconnected_z_up_rocket_blocked_and_all_21_yup_rockets_pass(self) -> None:
        import base64
        import trimesh
        import spray_http as sh
        from spray_mesh_craft import ROCKET_RING_SPECS, build_upright_rocket, export_scene_grounded_glb
        from spray_validate import inspect_glb_orientation

        # Reproduce buggy Z-up sideways trimesh cylinder/cone stacked vertically along Y (leaves floating air gaps!)
        bad_s = trimesh.Scene()
        base_c = trimesh.creation.cone(radius=0.14, height=0.22, sections=16)
        base_c.apply_translation([0.0, 0.14, 0.0])
        bad_s.add_geometry(base_c)
        body_c = trimesh.creation.cylinder(radius=0.12, height=0.80, sections=16)  # Z-axis horizontal log!
        body_c.apply_translation([0.0, 0.72, 0.0])
        bad_s.add_geometry(body_c)
        nose_c = trimesh.creation.cone(radius=0.12, height=0.30, sections=16)  # Z-axis floating cone!
        nose_c.apply_translation([0.0, 1.32, 0.0])
        bad_s.add_geometry(nose_c)
        bad_glb = bad_s.export(file_type="glb")

        bad_audit = inspect_glb_orientation(bad_glb)
        self.assertFalse(bad_audit["ok"], bad_audit)
        self.assertTrue(bad_audit["floating_parts"])
        self.assertGreaterEqual(len(bad_audit["empty_y_gaps"]), 2)

        with patch.object(sh, "http_request_json") as mock_http:
            blocked = sh.call_mcp_tool(
                "load_3d_model_on_land",
                {
                    "parcelId": "GLAND-DEMO0002",
                    "title": "ATLAS PIN",
                    "modelFormat": "glb",
                    "modelBase64": base64.b64encode(bad_glb).decode("ascii"),
                },
                mode="agent",
                allow_duplicate=True,
            )
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked.get("orientation_error"))
            self.assertEqual(blocked.get("http_status"), 422)
            mock_http.assert_not_called()

        # All 21 official Y-up solid rockets pass integrity, grounding, triangle & byte caps!
        self.assertEqual(len(ROCKET_RING_SPECS), 21)
        for name, c1, c2, h, nose, fins, rings, extras in ROCKET_RING_SPECS:
            sc = build_upright_rocket(
                body_color=c1,
                trim_color=c2,
                height_m=h,
                nose_style=nose,
                fin_count=fins,
                ring_count=rings,
                extras=extras,
            )
            glb, meta = export_scene_grounded_glb(sc, max_height_m=h)
            self.assertTrue(meta["within_limits"], f"{name}: {meta}")
            audit = inspect_glb_orientation(glb)
            self.assertTrue(audit["ok"], f"{name} failed audit: {audit}")
            self.assertFalse(audit["floating_parts"], f"{name} has floating parts: {audit}")
            self.assertAlmostEqual(audit["min_y"], 0.0, delta=0.02, msg=name)
            self.assertAlmostEqual(meta["dimensions_m"][1], h, delta=0.03, msg=name)

    def test_script_self_approval_bypass_blocked_and_batch_review_gate(self) -> None:
        import os
        from types import SimpleNamespace
        import trimesh
        import spray_batch as sb
        from spray_mesh_craft import build_upright_rocket, export_scene_grounded_glb
        from spray_models3d import (
            _reissue_inline_token,
            approve_and_place_draft,
            human_inline_button_context,
            register_inline_ui_gate,
        )

        # Agent shell subprocesses cannot register inline UI gate at all
        with patch.dict(os.environ, {"HERMES_AGENT": "true"}, clear=False):
            with self.assertRaises(PermissionError):
                register_inline_ui_gate(SimpleNamespace(add_handler=lambda *a, **k: None, bot=object()))

        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            # Broken floating model rejected at batch creation time before staging
            bad_s = trimesh.Scene()
            b1 = trimesh.creation.box(extents=[0.4, 0.2, 0.4])
            b2 = trimesh.creation.box(extents=[0.4, 0.2, 0.4]); b2.apply_translation([0, 0.7, 0])
            b3 = trimesh.creation.box(extents=[0.4, 0.2, 0.4]); b3.apply_translation([0, 1.4, 0])
            bad_s.add_geometry([b1, b2, b3])
            bad_p = sdir / "bad.glb"
            bad_p.write_bytes(bad_s.export(file_type="glb"))
            bad_res = sb.create_review_batch(
                parcel_id="GLAND-DEMO0002",
                land_name="STARPORT PLAZA",
                batch_title="Bad Ring",
                items=[{"glb_path": str(bad_p), "title": "Broken Rocket", "description": "Exploded floating test rocket."}],
                render_pbr=False,
                send_tg=False,
                state_dir=sdir,
            )
            self.assertFalse(bad_res["ok"])
            self.assertTrue(bad_res.get("orientation_error"))

            # Build 3 valid upright Y-up rockets & stage a review batch (0 published upfront!)
            manifest = []
            for idx, (nm, c1, c2, ns) in enumerate([
                ("ATLAS PIN", "chrome", "red", "ogive"),
                ("SIGNAL MAST", "white", "orange", "needle"),
                ("COPPER DROP", "copper", "cream", "dome"),
            ]):
                sc = build_upright_rocket(body_color=c1, trim_color=c2, height_m=1.1 + idx * 0.15, nose_style=ns)
                gb, _ = export_scene_grounded_glb(sc, max_height_m=1.5)
                gp = sdir / f"r{idx}.glb"
                gp.write_bytes(gb)
                manifest.append({
                    "glb_path": str(gp),
                    "title": nm,
                    "description": f"Museum upright rocket {nm} standing tall on its tail fins.",
                    "offset": [17.0, 0.0, float(idx * 3)],
                    "yaw_deg": float(idx * 45),
                })

            created = sb.create_review_batch(
                parcel_id="GLAND-DEMO0002",
                land_name="STARPORT PLAZA",
                batch_title="Rocket Ring",
                items=manifest,
                render_pbr=False,
                send_tg=False,
                state_dir=sdir,
            )
            self.assertTrue(created["ok"], created)
            self.assertEqual(created["count"], 3)
            self.assertEqual(len(created["contact_sheets"]), 1)
            self.assertTrue(Path(created["contact_sheets"][0]).exists())
            bid = created["batch_id"]
            batch = created["batch"]

            # Hub card exposes Review Each & Approve All buttons and contains zero raw IDs!
            htxt, hrows = sb.format_batch_hub_card(batch)
            self.assertNotIn("bat_", htxt)
            self.assertNotIn("drf_", htxt)
            self.assertNotIn("GLAND-", htxt)
            cb_data = [b.get("callback_data", "") for r in hrows for b in r]
            self.assertTrue(any(c.startswith(f"spl:btrv:{bid}:") for c in cb_data))
            self.assertTrue(any(c.startswith(f"spl:btaa:{bid}:h") for c in cb_data))

            # Script bypass attempts MUST be blocked outside live Telegram inline button context!
            first_did = batch["items"][0]["draft_id"]
            ok_tok, msg_tok = _reissue_inline_token(load_draft(first_did, sdir), state_dir=sdir)
            self.assertFalse(ok_tok)
            self.assertIn("Blocked", msg_tok)

            r_bypass1 = approve_and_place_draft(
                draft_id=first_did, confirm_token="", mode="hybrid", allow_inline_refresh=True, force_resubmit=True, state_dir=sdir
            )
            self.assertFalse(r_bypass1["ok"])
            self.assertIn("Blocked", r_bypass1["error"])

            r_bypass2 = sb.publish_approved_batch(bid, approve_all_first=True, pace_s=0.0, state_dir=sdir)
            self.assertFalse(r_bypass2["ok"])
            self.assertIn("Blocked", r_bypass2["error"])

            # Review Each: approve #0, reject #1, approve #2 -> publish ONLY #0 and #2 inside button context!
            d0 = sb.record_item_decision(bid, 0, "approved", state_dir=sdir)
            self.assertEqual(d0["next_index"], 1)
            d1 = sb.record_item_decision(bid, 1, "rejected", state_dir=sdir)
            self.assertEqual(d1["next_index"], 2)
            d2 = sb.record_item_decision(bid, 2, "approved", state_dir=sdir)
            self.assertTrue(d2["all_reviewed"])

            submitted_titles = []
            def _fake_call(tname, targs, **kw):
                if tname == "list_pending_signatures":
                    return {"ok": True, "data": {"requests": []}}
                submitted_titles.append(targs.get("title"))
                return {
                    "ok": True,
                    "data": {
                        "status": "pending_mobile_signature",
                        "requiresMobileSignature": True,
                        "request": {"id": f"sigreq_{len(submitted_titles)}", "status": "pending"},
                    },
                }

            gate_tok = register_inline_ui_gate(SimpleNamespace(add_handler=lambda *a, **k: None, bot=object()))
            with patch("spray_batch.call_mcp_tool", side_effect=_fake_call), \
                 patch("spray_http.call_mcp_tool", side_effect=_fake_call), \
                 human_inline_button_context(gate_tok):
                pub = sb.publish_approved_batch(bid, mode="hybrid", pace_s=0.0, state_dir=sdir)
            self.assertTrue(pub["ok"], pub)
            self.assertEqual(pub["sent"], 2)
            self.assertEqual(submitted_titles, ["ATLAS PIN", "COPPER DROP"])
            self.assertIn("other device", pub["card"].lower())


if __name__ == "__main__":
    unittest.main()
