"""Unit tests for IST natural-language compilation, date resolution, road disambiguation, and direction safety."""
from __future__ import annotations

from datetime import datetime
import unittest

from api.traffic import IST
from model.city_plan import parse_citywide_question, resolve_ist_date, resolve_ist_time_window
from model.citygraph import DirectionError
from tests.test_city_engine import synthetic_ahmedabad_fixture


class CityPlanTests(unittest.TestCase):
    def test_ist_date_and_time_window_resolution(self):
        now = datetime(2026, 11, 28, 14, 0, tzinfo=IST)  # Saturday
        d1, note1 = resolve_ist_date("next Monday from 5:30 PM to 7:30 PM", now_ist=now)
        self.assertEqual(d1.isoformat(), "2026-11-30")
        self.assertIn("Monday", note1)

        d2, _ = resolve_ist_date("tomorrow morning", now_ist=now)
        self.assertEqual(d2.isoformat(), "2026-11-29")

        d3, _ = resolve_ist_date("on 4 December 2025", now_ist=now)
        self.assertEqual(d3.isoformat(), "2025-12-04")

        d4, _ = resolve_ist_date("on 2026-12-15", now_ist=now)
        self.assertEqual(d4.isoformat(), "2026-12-15")

        s1, dur1, _ = resolve_ist_time_window("from 5:30 PM to 7:30 PM")
        self.assertEqual((s1, dur1), ("17:30", 120))

        s2, dur2, _ = resolve_ist_time_window("at 08:15 for 90 minutes")
        self.assertEqual((s2, dur2), ("08:15", 90))

        # Regression: ISO calendar date YYYY-MM-DD must not be misparsed as HH-MM time range
        s3, dur3, _ = resolve_ist_time_window("Close Subhash Bridge on 2025-12-04 from 17:30 to 19:30")
        self.assertEqual((s3, dur3), ("17:30", 120))
        d5, _ = resolve_ist_date("Close Subhash Bridge on 2025-12-04 from 17:30 to 19:30", now_ist=now)
        self.assertEqual(d5.isoformat(), "2025-12-04")

    def test_ambiguous_multi_carriageway_and_junction_selection(self):
        city = synthetic_ahmedabad_fixture()
        now = datetime(2026, 11, 28, 14, 0, tzinfo=IST)

        # Naming SG Highway without clicking junctions yields both NB & SB candidates (or disambiguation)
        res = parse_citywide_question(
            "What if we close SG Highway next Monday from 5:30 PM to 7:30 PM?",
            city=city,
            now_ist=now,
        )
        self.assertEqual(res["status"], "needs_disambiguation")
        self.assertEqual(len(res["candidates"]), 2)

        # Clicking junctions resolves exact carriageway & hospital prompt without silent fallback
        resolved = parse_citywide_question(
            "What if we close the northbound carriageway of SG Highway between these two junctions next Monday from 5:30 PM to 7:30 PM during heavy rain? How does travel to my selected hospital change?",
            city=city,
            selection_context={
                "from_node_id": "n_south",
                "to_node_id": "n_north",
                "hospital_id": "n_hosp",
            },
            now_ist=now,
        )
        self.assertEqual(resolved["status"], "resolved")
        cfg = resolved["config"]
        self.assertEqual(cfg["closed_link_ids"], ["sg_nb_1", "sg_nb_2"])
        self.assertEqual(cfg["direction"], "northbound")
        self.assertEqual(cfg["closure_date"], "2026-11-30")
        self.assertEqual(cfg["start_time_ist"], "17:30")
        self.assertEqual(cfg["duration_min"], 120)
        self.assertEqual(cfg["rain_mm_h"], 65.0)
        self.assertEqual(cfg["hospital_id"], "n_hosp")

    def test_invalid_direction_never_silently_substitutes(self):
        city = synthetic_ahmedabad_fixture()
        # Request eastbound on strictly N-S carriageway SG Highway -> must raise DirectionError
        with self.assertRaises(DirectionError) as ctx:
            parse_citywide_question("Close eastbound SG Highway for 2 hours", city=city)
        self.assertTrue({"northbound", "southbound"} & set(ctx.exception.valid_choices))

        # Unknown road must raise clear ValueError
        with self.assertRaises(ValueError):
            parse_citywide_question("Close Atlantis Underwater Tunnel tomorrow at 9 AM", city=city)


if __name__ == "__main__":
    unittest.main()
