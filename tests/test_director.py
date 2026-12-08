#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

from spray_director import (
    build_3d_from_concept,
    build_concept_inline_rows,
    build_edit_menu_card,
    build_land_design_prompt_card,
    cancel_concept,
    clear_pending_edit,
    create_concept_preview,
    get_pending_edit,
    iterate_concept,
    load_concept,
    parse_both_edit_text,
    set_pending_edit,
    update_concept_metadata,
)
from spray_validate import DESC_MAX, DESC_MAX_WORDS, TITLE_MAX


class TestArtDirectorRoughPreview(unittest.TestCase):
    def test_land_design_prompt_asks_idea_theme_and_description(self) -> None:
        txt, rows = build_land_design_prompt_card("GLAND-DEMO0003", land_name="Waterfront Spot")
        self.assertIn("What to put on it", txt)
        self.assertIn("Theme", txt)
        self.assertIn("description", txt.lower())
        flat_cbs = [b.get("callback_data", "") for r in rows for b in r]
        self.assertTrue(any(cb.startswith("spl:idea:GLAND-DEMO0003:") for cb in flat_cbs))

    def test_offline_concept_iterate_build_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            c1 = create_concept_preview(
                parcel_id="GLAND-DEMO0003",
                idea="lighthouse",
                theme="coastal maritime bronze and marble",
                send_tg=False,
                offline=True,
                state_dir=sdir,
            )
            self.assertTrue(c1["ok"])
            self.assertNotIn("cnc_", c1["caption"])
            self.assertNotIn("GLAND-", c1["caption"])
            self.assertNotIn(".glb", c1["caption"])
            self.assertNotIn("`", c1["caption"])
            rec = c1["concept"]
            brief = rec["brief"]
            self.assertLessEqual(len(brief["title"]), TITLE_MAX)
            self.assertLessEqual(len(brief["description"]), DESC_MAX)
            self.assertLessEqual(len(brief["description"].split()), DESC_MAX_WORDS)
            self.assertTrue(Path(rec["raw_image_path"]).exists())
            self.assertTrue(Path(rec["sheet_image_path"]).exists())
            self.assertGreater(Path(rec["sheet_image_path"]).stat().st_size, 8000)

            # Iterate to v2
            c2 = iterate_concept(rec["concept_id"], feedback="add glowing Fresnel lantern", send_tg=False, offline=True, state_dir=sdir)
            self.assertTrue(c2["ok"])
            self.assertEqual(c2["concept"]["iteration"], 2)

            # Build 3D draft from v2 concept
            built = build_3d_from_concept(c2["concept"]["concept_id"], send_tg=False, offline=True, state_dir=sdir)
            self.assertTrue(built["ok"])
            self.assertTrue(Path(built["draft"]["glb_path"]).exists())
            self.assertEqual(load_concept(c2["concept"]["concept_id"], sdir)["status"], "built_3d")

            # Cancel v1 concept cleanly
            canc = cancel_concept(rec["concept_id"], state_dir=sdir)
            self.assertTrue(canc["ok"])
            self.assertEqual(load_concept(rec["concept_id"], sdir)["status"], "cancelled")

    def test_inline_edit_title_desc_preserves_art_and_survives_iterate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            c1 = create_concept_preview(
                parcel_id="GLAND-DEMO0003",
                idea="lighthouse",
                theme="coastal stone",
                send_tg=False,
                offline=True,
                state_dir=sdir,
            )
            self.assertTrue(c1["ok"])
            cid = c1["concept"]["concept_id"]
            raw_before = Path(c1["concept"]["raw_image_path"]).read_bytes()

            # Stage-1 inline buttons must include the Edit Title / Desc button
            rows = build_concept_inline_rows(cid, "GLAND-DEMO0003")
            flat_cbs = [b.get("callback_data", "") for r in rows for b in r]
            self.assertIn(f"spl:editc:{cid}", flat_cbs)
            self.assertIn(f"spl:buildc:{cid}", flat_cbs)

            # Edit menu card exposes Title, Description, Both, and Cancel buttons
            m_txt, m_rows = build_edit_menu_card(cid, state_dir=sdir)
            self.assertIn("Current Title", m_txt)
            self.assertIn("Current Description", m_txt)
            menu_cbs = [b.get("callback_data", "") for r in m_rows for b in r]
            self.assertIn(f"spl:editt:{cid}", menu_cbs)
            self.assertIn(f"spl:editd:{cid}", menu_cbs)
            self.assertIn(f"spl:editb:{cid}", menu_cbs)
            self.assertIn(f"spl:editx:{cid}", menu_cbs)

            # Pending edit arm / get / clear lifecycle
            set_pending_edit("100000001", cid, "both", ttl_s=300, state_dir=sdir)
            pe = get_pending_edit("100000001", state_dir=sdir)
            self.assertIsNotNone(pe)
            self.assertEqual(pe["concept_id"], cid)
            self.assertEqual(pe["field"], "both")
            self.assertTrue(clear_pending_edit("100000001", state_dir=sdir))
            self.assertIsNone(get_pending_edit("100000001", state_dir=sdir))

            # Smart parser handles pipe, two-line, and labeled Title:/Description:
            self.assertEqual(
                parse_both_edit_text("Bay Beacon | Glowing stone lighthouse on the pier."),
                ("Bay Beacon", "Glowing stone lighthouse on the pier."),
            )
            self.assertEqual(
                parse_both_edit_text("Bay Beacon\nGlowing stone lighthouse on the pier."),
                ("Bay Beacon", "Glowing stone lighthouse on the pier."),
            )
            self.assertEqual(
                parse_both_edit_text("Title: Bay Beacon\nDescription: Glowing stone lighthouse."),
                ("Bay Beacon", "Glowing stone lighthouse."),
            )

            # Apply edited title & description (with URL & oversize to verify policy sanitization)
            long_desc = "Visit https://spam.example.com for " + ("shiny coastal granite beacon tower " * 12)
            upd = update_concept_metadata(
                cid,
                new_title="Golden Gate Lantern Beacon https://evil.test",
                new_description=long_desc,
                send_tg=False,
                state_dir=sdir,
            )
            self.assertTrue(upd["ok"])
            ub = upd["concept"]["brief"]
            self.assertNotIn("http", ub["title"].lower())
            self.assertNotIn("http", ub["description"].lower())
            self.assertLessEqual(len(ub["title"]), TITLE_MAX)
            self.assertLessEqual(len(ub["description"]), DESC_MAX)
            self.assertLessEqual(len(ub["description"].split()), DESC_MAX_WORDS)
            self.assertEqual(ub["title"], "Golden Gate Lantern Beacon")
            # Raw concept art bytes must be preserved untouched (zero wasted image regen)
            self.assertEqual(Path(upd["concept"]["raw_image_path"]).read_bytes(), raw_before)
            self.assertTrue(Path(upd["concept"]["sheet_image_path"]).exists())

            # Iterating the concept afterward preserves the user's custom title & description!
            c2 = iterate_concept(cid, feedback="add brass railing", send_tg=False, offline=True, state_dir=sdir)
            self.assertTrue(c2["ok"])
            self.assertEqual(c2["concept"]["brief"]["title"], "Golden Gate Lantern Beacon")
            self.assertEqual(c2["concept"]["brief"]["description"], ub["description"])


if __name__ == "__main__":
    unittest.main()
