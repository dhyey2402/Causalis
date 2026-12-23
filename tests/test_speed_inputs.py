"""Injected provider fixtures check speed use; they are not Ahmedabad measurements."""
from datetime import datetime
import unittest
from unittest.mock import patch

from api import traffic
from model.city_experiment import run_citywide_experiment
from tests.test_city_engine import synthetic_ahmedabad_fixture


class SpeedInputTests(unittest.TestCase):
    def test_opposed_readings_stay_distinct(self):
        city = synthetic_ahmedabad_fixture()
        line = [[72.4905, 23.020], [72.4990, 23.020]]
        samples = [{"coordinates": coords, "current_speed_kph": speed}
                   for coords, speed in ((line, 15), (line[::-1], 30))]
        rows, coverage = traffic.GraphSpatialIndex(city).match_samples(samples)
        self.assertEqual(coverage["matched_links_count"], 1)
        self.assertEqual({r["direction"]: r["observed_speed_kph"] for r in rows.values()},
                         {"a_to_b": 15, "b_to_a": 30})

    def test_provider_speed_changes_route_with_identical_trip_arrivals(self):
        city = synthetic_ahmedabad_fixture()
        cfg = dict(closed_link_ids=["spur_link"], direction="both", closure_date="2026-12-11",
                   start_time_ist="12:00", duration_min=60, warmup_min=15, recovery_min=30,
                   od_origin_id="n_south", od_dest_id="n_north", replications=1, seed=2026)
        def fixture(url, **kwargs):
            return {"flowSegmentData": {"currentSpeed": 3, "freeFlowSpeed": 55, "confidence": .95,
                    "coordinates": {"coordinate": [{"latitude": 23.011, "longitude": 72.5},
                                                   {"latitude": 23.019, "longitude": 72.5}]}}}
        traffic._MEMORY_CACHE.clear()
        with patch.dict("os.environ", {"TOMTOM_API_KEY":"fixture-only"}):
            snap = traffic.fetch_traffic_snapshot(city, target_link_ids=["sg_nb_1"], provider_override="tomtom",
                                                 target_dt_ist=datetime.now(traffic.IST), fetcher=fixture)
        base = run_citywide_experiment(cfg, city=city)["strategies"][0]
        report = run_citywide_experiment(cfg, city=city, traffic_snapshot=snap)
        observed = report["strategies"][0]
        self.assertTrue(report["traffic_evidence"]["applied_directions"])
        a = base["probes"]["during_closure"]["od"]
        b = observed["probes"]["during_closure"]["od"]
        self.assertIn("sg_nb_1", a["link_ids"])
        self.assertNotIn("sg_nb_1", b["link_ids"])
        self.assertGreater(b["travel_min"], a["travel_min"])
        self.assertEqual(base["replicates"][0]["demand_hash"], observed["replicates"][0]["demand_hash"])
