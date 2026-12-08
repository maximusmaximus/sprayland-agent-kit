#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

import spray_target as st


class TestTargetCampaign(unittest.TestCase):
    def test_haversine_and_title_cleaning(self) -> None:
        # Ferry Building to Dolores Park ~4.9 km
        d = st.haversine_m(37.7955, -122.3937, 37.7596, -122.4269)
        self.assertGreater(d, 4000)
        self.assertLess(d, 6000)

        t1 = st._clean_parcel_title("Dolores Park Main Meadow — Sunny Overlook!!!", 1, "GLAND-DEMO0123")
        t2 = st._clean_parcel_title("Dolores Park Main Meadow — Sunny Overlook!!!", 2, "GLAND-DEMO0124")
        self.assertLessEqual(len(t1), 48)
        self.assertLessEqual(len(t2), 48)
        self.assertTrue(t2.endswith("#2"))

    def test_campaign_hmac_integrity_and_cards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            camp = {
                "campaign_id": "camp_test1",
                "area_query": "Mission District, San Francisco",
                "display_name": "Mission, San Francisco, California",
                "center": {"lat": 37.7599, "lng": -122.4148},
                "maps_url": "https://www.google.com/maps/search/?api=1&query=37.759900,-122.414800",
                "status": "ready",
                "auto_resume": False,
                "preferred_mode": "hybrid",
                "created_at": 1796000000,
                "next_retry_at": 0,
                "hotspots": [{"name": "Dolores Park", "category": "park", "trafficScore": 95, "openCount": 2}],
                "queue": [
                    {
                        "parcelId": "GLAND-DEMO0005",
                        "lat": 37.7596,
                        "lng": -122.4269,
                        "mapsUrl": "https://www.google.com/maps/search/?api=1&query=37.759600,-122.426900",
                        "hotspotName": "Dolores Park",
                        "category": "park",
                        "trafficScore": 95,
                        "why": "Iconic wide-open sunny park",
                        "customName": "Dolores Park",
                        "curationNote": "High traffic park",
                        "status": "queued",
                    }
                ],
                "claimed": [],
                "skipped": [],
            }
            p = st._save_campaign(camp, sdir)
            loaded = st.load_campaign("camp_test1", sdir)
            self.assertIsNotNone(loaded)
            assert loaded is not None

            card = st.format_campaign_card(loaded, state_dir=sdir)
            self.assertNotIn("spray.land/?lat=", card)
            self.assertIn("Dolores Park", card)
            self.assertIn("google.com/maps", card)

            rows = st.build_campaign_inline_rows(loaded, state_dir=sdir)
            cbs = [b.get("callback_data", "") for r in rows for b in r]
            self.assertIn("spl:tauto:camp_test1", cbs)
            self.assertIn("spl:tone:camp_test1", cbs)

            # Tamper file -> fail-closed returns None
            raw = json.loads(p.read_text(encoding="utf-8"))
            raw["display_name"] = "EVIL TAMPER"
            p.write_text(json.dumps(raw), encoding="utf-8")
            self.assertIsNone(st.load_campaign("camp_test1", sdir))

    def test_run_campaign_handles_409_skip_400_title_retry_and_429_slot_pause(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            camp = {
                "campaign_id": "camp_run1",
                "area_query": "Mission District, SF",
                "display_name": "Mission, San Francisco",
                "center": {"lat": 37.7599, "lng": -122.4148},
                "maps_url": "https://www.google.com/maps/search/?api=1&query=37.759900,-122.414800",
                "status": "ready",
                "auto_resume": False,
                "preferred_mode": "owner",
                "created_at": 1796000000,
                "next_retry_at": 0,
                "hotspots": [],
                "queue": [
                    {"parcelId": "GLAND-AAA1", "lat": 37.7596, "lng": -122.4269, "mapsUrl": "https://maps.google.com", "hotspotName": "Dolores Park", "category": "park", "trafficScore": 95, "why": "busy", "customName": "Dolores Park", "curationNote": "busy", "status": "queued"},
                    {"parcelId": "GLAND-BBB2", "lat": 37.7652, "lng": -122.4194, "mapsUrl": "https://maps.google.com", "hotspotName": "16th St BART", "category": "transit", "trafficScore": 92, "why": "transit", "customName": "16th St BART", "curationNote": "transit", "status": "queued"},
                    {"parcelId": "GLAND-CCC3", "lat": 37.7627, "lng": -122.4215, "mapsUrl": "https://maps.google.com", "hotspotName": "Clarion Alley", "category": "pedestrian", "trafficScore": 85, "why": "murals", "customName": "Clarion Alley", "curationNote": "murals", "status": "queued"},
                ],
                "claimed": [],
                "skipped": [],
            }
            st._save_campaign(camp, sdir)

            calls = []

            def fake_mcp(tool, args, **kwargs):
                calls.append((tool, args.get("parcelId"), args.get("customName")))
                if tool == "get_parcel_share_link":
                    return {"ok": True, "data": {"shareUrl": f"https://spray.land/?land={args['parcelId']}"}}
                if args.get("parcelId") == "GLAND-AAA1":
                    return {"ok": False, "http_status": 409, "error": "Virtual Land is already claimed by another steward."}
                if args.get("parcelId") == "GLAND-BBB2" and args.get("customName") == "16th St BART":
                    return {"ok": False, "http_status": 400, "error": "Title already used, choose another."}
                if args.get("parcelId") == "GLAND-BBB2":
                    return {"ok": True, "data": {"parcel": {"parcelId": "GLAND-BBB2", "customName": args["customName"], "stewardStatus": "dormant"}}}
                if args.get("parcelId") == "GLAND-CCC3":
                    return {"ok": False, "http_status": 429, "error": "You have used all free starter Desktop lands.", "data": {"code": "STARTER_FREE_LAND_LIMIT_REACHED"}}
                return {"ok": False, "error": "unexpected"}

            with mock.patch.object(st, "call_mcp_tool", side_effect=fake_mcp):
                res = st.run_campaign_claims("camp_run1", max_claims=10, mode="owner", pace_sec=0.0, state_dir=sdir)

            self.assertTrue(res["ok"])
            self.assertEqual(res["claimed_count"], 1)
            self.assertEqual(res["claimed"][0]["parcelId"], "GLAND-BBB2")
            self.assertEqual(res["claimed"][0]["spraylandUrl"], "https://spray.land/?land=GLAND-BBB2")
            self.assertEqual(res["stop_reason"], "paused_slots")
            self.assertEqual(res["remaining_count"], 1)

            after = st.load_campaign("camp_run1", sdir)
            assert after is not None
            self.assertEqual(after["status"], "paused_slots")
            self.assertIn("GLAND-AAA1", after["skipped"])


if __name__ == "__main__":
    unittest.main()
