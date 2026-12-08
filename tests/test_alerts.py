#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

import spray_alerts as sa


class TestActionableAlerts(unittest.TestCase):
    def test_alerts_card_and_inline_buttons_for_proposals(self) -> None:
        sample = {
            "ok": True,
            "mode": "owner",
            "land_names": {
                "GLAND-DEMO0101": "Embarcadero Plaza",
                "GLAND-DEMO0102": "Waterfront Walk",
            },
            "proposals": [
                {
                    "id": "prop_a26649a649f983ef6bb6f8df",
                    "parcelId": "GLAND-DEMO0101",
                    "queueType": "link",
                    "title": "Add Link: Ambient Mix by DemoArtist",
                    "proposerName": "demoartist",
                },
                {
                    "id": "prop_57a27990f2097e446e62d0f1",
                    "parcelId": "GLAND-DEMO0101",
                    "queueType": "link",
                    "title": "Add Link: Discover Spatial Gallery",
                    "proposerName": "demoartist",
                },
            ],
            "signatures": [
                {
                    "requestId": "sigreq_33f600ba-a103-49d2-92c6-9f161a54fe16",
                    "action": "update_land_volume",
                    "parcelId": "GLAND-DEMO0102",
                },
            ],
            "urgent_lands": [],
        }
        card = sa.format_alerts_card(sample)
        # User-facing card must be pure plain English — NO raw IDs, snake_case actions, or backticks!
        self.assertIn("Resize land height & area", card)
        self.assertIn("Waterfront Walk", card)
        self.assertIn("Embarcadero Plaza", card)
        self.assertIn("Ambient Mix by DemoArtist", card)
        self.assertNotIn("sigreq_", card)
        self.assertNotIn("prop_", card)
        self.assertNotIn("update_land_volume", card)
        self.assertNotIn("GLAND-", card)
        self.assertNotIn("`", card)

        # Hidden callback_data and URL buttons still carry exact IDs & links!
        rows = sa.build_alerts_inline_rows(sample)
        flat = [b for r in rows for b in r]
        cbs = [b.get("callback_data", "") for b in flat]
        urls = [b.get("url", "") for b in flat]
        self.assertIn("spl:pinsp:prop_a26649a649f983ef6bb6f8df", cbs)
        self.assertIn("spl:alerts:all", cbs)
        self.assertIn("spl:alerts:timers", cbs)
        self.assertIn("https://spray.land/?land=GLAND-DEMO0101", urls)
        self.assertIn("https://spray.land/?land=GLAND-DEMO0102", urls)

    def test_inspect_proposal_detail_includes_target_link_and_land_url(self) -> None:
        fake_resp = {
            "ok": True,
            "data": {
                "proposal": {
                    "id": "prop_a26649a649f983ef6bb6f8df",
                    "parcelId": "GLAND-DEMO0101",
                    "queueType": "link",
                    "status": "pending",
                    "title": "Add Link: Ambient Mix by DemoArtist",
                    "summary": "Listen to Ambient Mix by DemoArtist.",
                    "proposerName": "demoartist",
                    "proposerRole": "ai_agent",
                    "governanceMode": "landholder",
                    "acceptCount": 0,
                    "requiredApprovals": 1,
                    "payload": {
                        "linkInput": {
                            "targetUrl": "https://example.com/audio/ambient-mix",
                        }
                    },
                }
            },
        }
        with mock.patch.object(sa, "call_mcp_tool", return_value=fake_resp):
            res = sa.inspect_proposal_detail("prop_a26649a649f983ef6bb6f8df", mode="owner")

        self.assertTrue(res["ok"])
        self.assertIn("https://example.com/audio/ambient-mix", res["card"])
        self.assertNotIn("prop_", res["card"])
        self.assertNotIn("ai_agent", res["card"])
        self.assertNotIn("`", res["card"])
        flat = [b for r in res["inline_rows"] for b in r]
        urls = [b.get("url", "") for b in flat]
        cbs = [b.get("callback_data", "") for b in flat]
        self.assertIn("https://spray.land/?land=GLAND-DEMO0101", urls)
        self.assertIn("https://example.com/audio/ambient-mix", urls)
        self.assertIn("spl:alerts:all", cbs)

    def test_timers_card_empty_and_populated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            res = sa.format_timers_card_and_rows(state_dir=sdir)
            self.assertTrue(res["ok"])
            self.assertEqual(res["count"], 0)
            cbs = [b.get("callback_data", "") for r in res["inline_rows"] for b in r]
            self.assertIn("spl:alerts:all", cbs)

    def test_alerts_card_collapses_duplicate_pending_signatures(self) -> None:
        sample = {
            "ok": True,
            "mode": "owner",
            "land_names": {"GLAND-DEMO0001": "SUNSET PLAZA"},
            "proposals": [],
            "signatures": [
                {"id": "sigreq_1", "action": "create_sculpture", "parcelId": "GLAND-DEMO0001", "summaryTitle": 'Place "Gallery Ad Sign"'},
                {"id": "sigreq_2", "action": "create_sculpture", "parcelId": "GLAND-DEMO0001", "summaryTitle": 'Place "Gallery Ad Sign"'},
                {"id": "sigreq_3", "action": "create_sculpture", "parcelId": "GLAND-DEMO0001", "summaryTitle": 'Place "Gallery Ad Sign"'},
            ],
            "urgent_lands": [],
        }
        card = sa.format_alerts_card(sample)
        self.assertIn("Waiting for Your Signature (3):", card)
        self.assertIn('Place "Gallery Ad Sign" (×3) — SUNSET PLAZA', card)
        self.assertEqual(card.count("Gallery Ad Sign"), 1)


if __name__ == "__main__":
    unittest.main()
