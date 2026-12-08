#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

from spray_confirm import verify_and_consume
from spray_crypto import redact_secrets
from spray_glb_gen import build_glb_from_blueprint, fallback_blueprint_for_prompt, sanitize_voxels
from spray_models3d import list_pending_drafts, reject_draft, stage_custom_generated_preview
from spray_preview import parse_glb_triangles, render_preview_png, voxels_to_triangles


class TestPreviewAndGlbGen(unittest.TestCase):
    def test_custom_glb_build_parse_and_render_png(self) -> None:
        bp = fallback_blueprint_for_prompt("neon cyber torii portal gate", max_height_m=3.2)
        glb, meta = build_glb_from_blueprint(bp)
        self.assertEqual(glb[:4], b"glTF")
        self.assertTrue(meta["within_limits"])
        self.assertGreater(meta["triangle_count"], 50)

        mesh = parse_glb_triangles(glb, scale=1.0, rotation_y_deg=15.0)
        self.assertGreater(mesh["raw_triangle_count"], 50)

        with tempfile.TemporaryDirectory() as td:
            out_png = Path(td) / "preview.png"
            r = render_preview_png(mesh, out_png, title="Neon Portal Gate", source_badge="Custom GLB", parcel_id="GLAND-TEST")
            self.assertTrue(r["ok"])
            self.assertTrue(out_png.exists())
            self.assertGreater(out_png.stat().st_size, 4000)

    def test_voxel_sanitization_and_preview(self) -> None:
        raw = [
            {"x": 0.049, "y": -0.2, "z": 0.051, "color": "#00f5d4", "material": "neon"},
            {"x": 0.05, "y": 0.0, "z": 0.05, "color": "#00f5d4", "material": "neon"},  # duplicate snapped coord
            {"x": 0.1, "y": 0.05, "z": 0.0, "color": "#ff3e7f", "material": "invalid_mat"},
        ]
        clean = sanitize_voxels(raw)
        self.assertEqual(len(clean), 2)
        self.assertEqual(clean[0]["y"], 0.0)
        self.assertEqual(clean[1]["material"], "matte")

        mesh = voxels_to_triangles(clean)
        with tempfile.TemporaryDirectory() as td:
            out_png = Path(td) / "vox.png"
            r = render_preview_png(mesh, out_png, title="Voxel Test", source_badge="4x Voxel")
            self.assertTrue(r["ok"])
            self.assertTrue(out_png.exists())

    def test_custom_preview_approval_and_reject_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            staged = stage_custom_generated_preview(
                prompt="glow crystal mushroom fountain",
                parcel_id="GLAND-UNITTEST",
                offline=True,
                send_tg=False,
                state_dir=sdir,
            )
            self.assertTrue(staged["ok"])
            draft = staged["draft"]
            self.assertTrue(Path(draft["preview_path"]).exists())
            self.assertTrue(Path(draft["glb_path"]).exists())
            self.assertTrue(draft["confirm_token"].startswith("spl1_"))
            self.assertEqual(len(list_pending_drafts(sdir)), 1)

            # Tampered parameter fails HMAC verification!
            bad_params = dict(draft["place_params"])
            bad_params["modelScale"] = 99.0
            ok_bad, _reason, _ = verify_and_consume(
                draft["confirm_token"], "place_3d_model", "GLAND-UNITTEST", bad_params, state_dir=sdir
            )
            self.assertFalse(ok_bad)

            # Valid token passes once and rejects replay!
            ok_good, _r2, _ = verify_and_consume(
                draft["confirm_token"], "place_3d_model", "GLAND-UNITTEST", draft["place_params"], state_dir=sdir
            )
            self.assertTrue(ok_good)
            ok_replay, _r3, _ = verify_and_consume(
                draft["confirm_token"], "place_3d_model", "GLAND-UNITTEST", draft["place_params"], state_dir=sdir
            )
            self.assertFalse(ok_replay)

            rj = reject_draft(draft["draft_id"], state_dir=sdir)
            self.assertTrue(rj["ok"])
            self.assertEqual(len(list_pending_drafts(sdir)), 0)

    def test_precision_typography_ring_and_coin_offline(self) -> None:
        from spray_mesh_craft import craft_precision_glb, parse_typography_and_coin_intent

        prompt = (
            "3D extruded text reading 'SUCH PREMIUM PROPERTY. WOW!' in Open Sans Bold, "
            "smooth bevelled corners, chrome, brushed steel, gold, text ring circling a double-sided Dogecoin"
        )
        intent = parse_typography_and_coin_intent(prompt)
        self.assertTrue(intent["is_precision_craft"])
        self.assertTrue(intent["has_text"])
        self.assertTrue(intent["has_coin"])
        self.assertTrue(intent["ring_mode"])
        self.assertEqual(intent["text"], "SUCH PREMIUM PROPERTY. WOW!")

        glb, meta = craft_precision_glb(prompt, use_venice_art=False)
        self.assertEqual(glb[:4], b"glTF")
        self.assertTrue(meta["within_limits"])
        self.assertGreater(meta["triangle_count"], 5000)

    def test_no_silent_placeholder_monolith_when_studio_offline(self) -> None:
        import os
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"SPRAYLAND_STUDIO_URL": "http://127.0.0.1:19999", "SPRAYLAND_STUDIO_TOKEN": ""}):
                res = stage_custom_generated_preview(
                    prompt="ornate marble dragon fountain with glowing wings",
                    parcel_id="GLAND-UNITTEST",
                    offline=False,
                    send_tg=False,
                    state_dir=Path(td),
                )
            self.assertFalse(res["ok"])
            self.assertIn("offline", res["error"].lower())

    def test_studio_token_redaction(self) -> None:
        raw = "Authorization: Bearer spst_TEST_1234567890abcdefghij"
        self.assertNotIn("spst_TEST_123456", redact_secrets(raw))
        self.assertIn("[REDACTED]", redact_secrets(raw))

    def test_profile_config_enables_sprayland_inline_and_preview_ttl(self) -> None:
        from spray_confirm import PREVIEW_TOKEN_TTL_S

        self.assertGreaterEqual(PREVIEW_TOKEN_TTL_S, 7 * 86400)
        cfg_txt = (Path(__file__).resolve().parent.parent / "config" / "config.template.yaml").read_text(encoding="utf-8")
        self.assertIn("sprayland-inline", cfg_txt)


if __name__ == "__main__":
    unittest.main()
