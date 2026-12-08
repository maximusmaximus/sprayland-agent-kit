#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

from spray_notify import (
    KEYBOARD_PRESETS,
    build_inline_keyboard,
    build_inline_url_keyboard,
    build_reply_keyboard,
    pairing_instructions_text,
)
from spray_resume import enqueue_job, list_jobs, record_heartbeat, resume_from_offline
from spray_scout import (
    POPULATED_OPEN_PLAZAS,
    build_scout_inline_rows,
    enrich_land_item,
    format_scout_card,
    load_pinned_zones,
    save_candidate,
    save_pinned_zones,
)
from spray_sync import verify_sha256_digest


class TestScoutSyncResumeAndNotify(unittest.TestCase):
    def test_no_fake_sprayland_lat_lng_urls_and_real_claimed_links(self) -> None:
        # Claimed/dormant land MUST get real https://spray.land/?land=<parcelId>
        land = enrich_land_item(
            {"parcelId": "GLAND-TEST123", "centerLat": 37.7955, "centerLng": -122.3937, "status": "dormant"}
        )
        self.assertEqual(land["spraylandUrl"], "https://spray.land/?land=GLAND-TEST123")
        self.assertIn("google.com/maps", land["mapsUrl"])

        # Unclaimed OPEN spot MUST NOT fabricate a spray.land/?lat= or ?land= URL!
        open_spot = enrich_land_item(
            {"parcelId": "GLAND-DEMO0004", "lat": 37.7955, "lng": -122.3937, "status": "open", "claimableFree": True}
        )
        self.assertNotIn("spraylandUrl", open_spot)
        self.assertIn("google.com/maps", open_spot["mapsUrl"])

        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            cand = save_candidate(
                {
                    "parcelId": "GLAND-DEMO0004",
                    "lat": 37.7955,
                    "lng": -122.3937,
                    "mapsUrl": open_spot["mapsUrl"],
                    "zone": "Embarcadero & Ferry Building Plaza (San Francisco, CA)",
                    "customName": "Embarcadero & Ferry Building Plaza",
                    "nextIndex": 1,
                },
                state_dir=sdir,
            )
            res = {
                "ok": True,
                "zone": cand["zone"],
                "ring": "San Francisco",
                "note": "Wide open waterfront promenade",
                "nextIndex": 1,
                "mapsUrl": open_spot["mapsUrl"],
                "topCandidate": cand,
                "openParcels": [open_spot],
                "dormantLands": [land],
                "awakenedLands": [],
            }
            card = format_scout_card(res, state_dir=sdir)
            self.assertNotIn("spray.land/?lat=", card)
            self.assertIn("https://spray.land/?land=GLAND-TEST123", card)
            self.assertIn("google.com/maps", card)

            rows = build_scout_inline_rows(res, state_dir=sdir)
            flat = [btn for row in rows for btn in row]
            callbacks = [b.get("callback_data", "") for b in flat]
            self.assertTrue(any(c.startswith("spl:claim:") for c in callbacks))
            self.assertTrue(any(c.startswith("spl:auto:") for c in callbacks))
            self.assertTrue(any(c.startswith("spl:next:") for c in callbacks))
            self.assertIn("spl:pair", callbacks)

    def test_populated_plazas_start_in_sf_and_expand_outward(self) -> None:
        self.assertGreaterEqual(len(POPULATED_OPEN_PLAZAS), 20)
        self.assertEqual(POPULATED_OPEN_PLAZAS[0]["ring"], "San Francisco")
        self.assertIn("San Francisco", POPULATED_OPEN_PLAZAS[0]["city"])
        rings = [p["ring"] for p in POPULATED_OPEN_PLAZAS]
        self.assertLess(rings.index("San Francisco"), rings.index("Bay Area"))
        self.assertLess(rings.index("Bay Area"), rings.index("California"))

    def test_hermes_inline_plugin_registers_telegram_handler(self) -> None:
        plugin_path = Path(__file__).resolve().parent.parent / "hermes_plugin" / "sprayland-inline" / "__init__.py"
        spec = importlib.util.spec_from_file_location("sprayland_inline_plugin", plugin_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        registered = []

        class DummyCtx:
            def register_telegram_handler(self, fn):
                registered.append(fn)

        mod.register(DummyCtx())
        self.assertEqual(len(registered), 1)
        self.assertTrue(callable(registered[0]))

    def test_pinned_zones_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            self.assertGreaterEqual(len(load_pinned_zones(sdir)), 1)
            save_pinned_zones([{"name": "Home Studio", "lat": 39.73, "lng": -121.84, "radius": 2000}], sdir)
            loaded = load_pinned_zones(sdir)
            self.assertEqual(loaded[0]["name"], "Home Studio")

    def test_upstream_sha256_verification(self) -> None:
        doc = "# Official SPRAY.LAND Skill\nDo great things."
        digest = "sha256:" + hashlib.sha256(doc.encode("utf-8")).hexdigest()
        self.assertTrue(verify_sha256_digest(doc, digest))
        self.assertFalse(verify_sha256_digest(doc + "TAMPER", digest))

    def test_hmac_resume_queue_rejects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            record_heartbeat(active_parcel="GLAND-999", active_task="solidify", state_dir=sdir)
            enqueue_job("solidify_followup", {"parcelId": "GLAND-999"}, state_dir=sdir)
            self.assertEqual(list_jobs(sdir)["active_count"], 1)

            tamper = sdir / "resume_queue" / "evil_job.json"
            tamper.write_text(json.dumps({"job_id": "evil_job", "status": "pending", "hmac_sig": "deadbeef"}), encoding="utf-8")

            res = resume_from_offline(boot=False, notify=False, state_dir=sdir)
            self.assertEqual(res["resumed_count"], 1)
            self.assertIn("evil_job.json", res["rejected_tampered"])

    def test_telegram_kitchen_sink_and_inline_keyboards(self) -> None:
        for preset in ("kitchen-sink", "scout", "solidify", "models3d", "activities", "dao", "venice", "system", "approve-preview"):
            self.assertIn(preset, KEYBOARD_PRESETS)
            kb = build_reply_keyboard(preset)
            self.assertTrue(kb["is_persistent"])
            self.assertGreaterEqual(len(kb["keyboard"]), 2)
        ik = build_inline_url_keyboard([("Open Land", "https://spray.land/?land=GLAND-1")])
        self.assertEqual(ik["inline_keyboard"][0][0]["url"], "https://spray.land/?land=GLAND-1")
        mix = build_inline_keyboard([[{"text": "Claim", "callback_data": "spl:claim:c_1"}, {"text": "Maps", "url": "https://maps.google.com"}]])
        self.assertEqual(mix["inline_keyboard"][0][0]["callback_data"], "spl:claim:c_1")
        self.assertIn("GLP-XXXX-XXXX-XXXX-XXXX", pairing_instructions_text())


if __name__ == "__main__":
    unittest.main()
