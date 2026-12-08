#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

from spray_mesh_craft import craft_precision_glb, parse_typography_and_coin_intent
import spray_project as sp


class TestProjectPlannerAndObelisk(unittest.TestCase):
    def test_stacked_text_golden_obelisk_precision_build(self) -> None:
        prompt = (
            "golden obelisk with text 'SPRAY LAND AR' along each side "
            "in Open Sans Bold and stack the letters with no spacing, more reflective text"
        )
        intent = parse_typography_and_coin_intent(prompt)
        self.assertTrue(intent["has_obelisk"])
        self.assertTrue(intent["is_precision_craft"])
        self.assertTrue(intent["no_spacing"])
        self.assertEqual(intent["text"], "SPRAY LAND AR")

        glb, meta = craft_precision_glb(prompt, max_height_m=12.0, use_venice_art=False)
        self.assertTrue(glb[:4] == b"glTF")
        self.assertTrue(meta["within_limits"])
        self.assertAlmostEqual(meta["dimensions_m"][1], 12.0, delta=0.1)
        self.assertLessEqual(meta["triangle_count"], 150000)
        self.assertLessEqual(meta["size_bytes"], 4 * 1024 * 1024)

    def test_times_square_diamond_spec_and_guided_buttons_plain_english(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            proj = sp.seed_times_square_project(offline=True, state_dir=sdir)
            self.assertEqual(proj["project_id"], "prj_ts_diamond")
            all_slots = [s for g in proj["groups"] for s in g["lands"]]
            self.assertEqual(len(all_slots), 20)
            # Every land must have a single-word name and a clean fitting description!
            for s in all_slots:
                self.assertEqual(len(s["name"].split()), 1, f"Expected single-word name, got {s['name']!r}")
                self.assertGreaterEqual(len(s["description"]), 20)
                self.assertLessEqual(len(s["description"]), 240)

            hub_txt, hub_rows = sp.build_project_hub_card("prj_ts_diamond", state_dir=sdir)
            self.assertNotIn("GLAND-", hub_txt)
            self.assertNotIn("prj_", hub_txt)
            self.assertNotIn("`", hub_txt)
            flat_cbs = [b.get("callback_data", "") for r in hub_rows for b in r]
            self.assertIn("spl:pjg:prj_ts_diamond:0", flat_cbs)
            self.assertIn("spl:pjg:prj_ts_diamond:1", flat_cbs)
            self.assertIn("spl:pjg:prj_ts_diamond:2", flat_cbs)
            self.assertIn("spl:pja:prj_ts_diamond:gen", flat_cbs)
            self.assertIn("spl:pja:prj_ts_diamond:lib", flat_cbs)
            self.assertIn("spl:pja:prj_ts_diamond:own", flat_cbs)

            # Group card exposes source choices (Custom 3D / Libraries / My Models) & variety (1 / 2 / Unique)
            g_txt, g_rows = sp.build_group_card("prj_ts_diamond", 2, state_dir=sdir)
            self.assertNotIn("GLAND-", g_txt)
            self.assertNotIn("`", g_txt)
            gcbs = [b.get("callback_data", "") for r in g_rows for b in r]
            self.assertIn("spl:pjsrc:prj_ts_diamond:2:gen", gcbs)
            self.assertIn("spl:pjsrc:prj_ts_diamond:2:lib", gcbs)
            self.assertIn("spl:pjsrc:prj_ts_diamond:2:own", gcbs)
            self.assertIn("spl:pjvar:prj_ts_diamond:2:one", gcbs)
            self.assertIn("spl:pjvar:prj_ts_diamond:2:two", gcbs)
            self.assertIn("spl:pjvar:prj_ts_diamond:2:unique", gcbs)

            # Verify every callback_data fits Telegram's strict 64-byte limit
            for cb in flat_cbs + gcbs:
                self.assertLessEqual(len(cb.encode("utf-8")), 64, f"callback_data too long: {cb}")

            # Verify library toggle supports variety_mode="two" (keeps max 2 picks)
            proj = sp.load_project("prj_ts_diamond", sdir)
            proj["groups"][2]["variety_mode"] = "two"
            proj["groups"][2]["cached_lib_results"] = [
                {"kind": "catalog", "catalogItemId": "kenney:t1", "title": "Pine Tree", "sourceLabel": "Kenney 3D"},
                {"kind": "catalog", "catalogItemId": "kenney:t2", "title": "Oak Tree", "sourceLabel": "Kenney 3D"},
                {"kind": "catalog", "catalogItemId": "kenney:t3", "title": "Redwood", "sourceLabel": "Kenney 3D"},
            ]
            sp.save_project(proj, sdir)
            sp.toggle_library_pick("prj_ts_diamond", 2, 0, state_dir=sdir)
            sp.toggle_library_pick("prj_ts_diamond", 2, 1, state_dir=sdir)
            sp.toggle_library_pick("prj_ts_diamond", 2, 2, state_dir=sdir)
            picks = sp.load_project("prj_ts_diamond", sdir)["groups"][2]["selected_models"]
            self.assertEqual([p["title"] for p in picks], ["Oak Tree", "Redwood"])

            # Pending custom keyword search lifecycle
            sp.set_pending_search("100000001", "prj_ts_diamond", 2, state_dir=sdir)
            self.assertEqual(sp.get_pending_search("100000001", state_dir=sdir)["group_idx"], 2)
            self.assertTrue(sp.clear_pending_search("100000001", state_dir=sdir))
            self.assertIsNone(sp.get_pending_search("100000001", state_dir=sdir))

    def test_submit_group_models_reminds_confirm_on_other_device(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            proj = sp.seed_times_square_project(offline=True, state_dir=sdir)
            # Mark 2 trees claimed & empty
            proj["groups"][2]["lands"][0]["claimed"] = True
            proj["groups"][2]["lands"][0]["parcelId"] = "GLAND-DEMO0201"
            proj["groups"][2]["lands"][1]["claimed"] = True
            proj["groups"][2]["lands"][1]["parcelId"] = "GLAND-DEMO0202"
            proj["groups"][2]["selected_models"] = [
                {"kind": "placed", "title": "Pine Tree", "modelUrl": "ipfs://QmTestTree", "modelFormat": "glb"},
            ]
            sp.save_project(proj, sdir)

            def _fake_mcp(tool, args, **kw):
                if tool == "validate_3d_model_url":
                    return {"ok": True, "data": {"dimensions": [2.0, 5.0, 2.0]}}
                return {
                    "ok": True,
                    "data": {"status": "pending_mobile_signature", "requiresMobileSignature": True},
                }

            with mock.patch.object(sp, "call_mcp_tool", side_effect=_fake_mcp), \
                 mock.patch.object(sp, "submit_mcp_with_self_heal", side_effect=_fake_mcp):
                res = sp.submit_group_models("prj_ts_diamond", 2, only_empty=True, pace_s=0.0, state_dir=sdir)

            self.assertTrue(res["ok"])
            self.assertTrue(res["requiresConfirmation"])
            self.assertEqual(len(res["submitted"]), 2)
            self.assertIn("other device", res["card"].lower())
            self.assertNotIn("GLAND-", res["card"])
            self.assertNotIn("`", res["card"])

    def test_replace_existing_crystals_in_place_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            proj = sp.seed_times_square_project(offline=True, state_dir=sdir)
            # Mark 2 inner crystals as already claimed with existing placed sculptures
            proj["groups"][1]["lands"][0]["claimed"] = True
            proj["groups"][1]["lands"][0]["parcelId"] = "GLAND-DEMO0203"
            proj["groups"][1]["lands"][0]["sculptureCount"] = 1
            proj["groups"][1]["lands"][1]["claimed"] = True
            proj["groups"][1]["lands"][1]["parcelId"] = "GLAND-DEMO0204"
            proj["groups"][1]["lands"][1]["sculptureCount"] = 1
            proj["groups"][1]["variety_mode"] = "one"
            proj["groups"][1]["selected_models"] = [
                {"kind": "catalog", "catalogItemId": "quaternius:CrystalHero", "title": "Glowing Crystal", "sourceLabel": "Quaternius"},
            ]
            sp.save_project(proj, sdir)

            # Group card must now show Replace Existing button!
            g_txt, g_rows = sp.build_group_card("prj_ts_diamond", 1, state_dir=sdir)
            gcbs = [b.get("callback_data", "") for r in g_rows for b in r]
            self.assertIn("spl:pjrpk:prj_ts_diamond:1", gcbs)
            self.assertNotIn("GLAND-", g_txt)
            self.assertNotIn("`", g_txt)

            # Confirmation screen must be plain English & carry spl:pjrep callback <= 64 bytes
            c_txt, c_rows = sp.build_replace_confirm_card("prj_ts_diamond", 1, state_dir=sdir)
            self.assertIn("Confirm Replace Existing", c_txt)
            self.assertIn("Quartz", c_txt)
            self.assertIn("other device", c_txt.lower())
            self.assertNotIn("GLAND-", c_txt)
            self.assertNotIn("`", c_txt)
            ccbs = [b.get("callback_data", "") for r in c_rows for b in r]
            self.assertIn("spl:pjrep:prj_ts_diamond:1", ccbs)
            for cb in ccbs:
                self.assertLessEqual(len(cb.encode("utf-8")), 64)

            deleted_ids = []

            def _fake_call(tool, args, **kw):
                if tool == "validate_3d_model_url":
                    return {"ok": True, "data": {"dimensions": [1.0, 2.0, 1.0]}}
                if tool == "get_land":
                    pid = args["parcelId"]
                    return {"ok": True, "data": {"sculptures": [{"id": f"sc_old_{pid}"}]}}
                if tool == "delete_land_sculpture":
                    deleted_ids.append(args["sculptureId"])
                    return {"ok": True, "data": {"status": "pending_mobile_signature", "requiresMobileSignature": True}}
                return {"ok": True, "data": {}}

            def _fake_submit(tool, args, **kw):
                # Land 1 succeeds in-place; Land 2 rejects in-place (agent-owned) -> triggers delete + fresh add!
                if args.get("parcelId") == "GLAND-DEMO0204" and args.get("sculptureId"):
                    return {"ok": False, "http_status": 403, "error": "Not sculpture creator"}
                return {"ok": True, "data": {"status": "pending_mobile_signature", "requiresMobileSignature": True}}

            with mock.patch.object(sp, "call_mcp_tool", side_effect=_fake_call), \
                 mock.patch.object(sp, "submit_mcp_with_self_heal", side_effect=_fake_submit):
                res = sp.replace_group_models("prj_ts_diamond", 1, pace_s=0.0, state_dir=sdir)

            self.assertTrue(res["ok"])
            self.assertTrue(res["requiresConfirmation"])
            self.assertEqual(res["replaced_in_place"], ["Quartz"])
            self.assertEqual(res["swapped_rebuilt"], ["Amethyst"])
            self.assertEqual(deleted_ids, ["sc_old_GLAND-DEMO0204"])
            self.assertIn("other device", res["card"].lower())
            self.assertNotIn("sc_old_", res["card"])
            self.assertNotIn("GLAND-", res["card"])
            self.assertNotIn("`", res["card"])


if __name__ == "__main__":
    unittest.main()
