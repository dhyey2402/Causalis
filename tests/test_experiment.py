"""Unit tests for the citywide experiment runner, uncertainty summaries, recovery checks, and double-counting guard."""
from __future__ import annotations

import copy
import math
import unittest

from model.city_experiment import (
    BUILD_ID,
    REPORT_VERSION,
    _compute_recovery,
    digest_obj,
    quantile,
    run_citywide_experiment,
    summarize,
    validate_citywide_config,
)
from tests.test_city_engine import synthetic_ahmedabad_fixture


class CityExperimentUnitTests(unittest.TestCase):
    def test_quantile_and_summary_uncertainty(self):
        self.assertEqual(quantile([0.0, 10.0], 0.1), 1.0)
        self.assertEqual(summarize([None, None, math.nan])["mean"], None)
        self.assertEqual(summarize([2.0, 3.0, None]), {"mean": 2.5, "low": 2.1, "high": 2.9, "n": 2})

    def test_recovery_analysis_detects_recovered_and_unrecovered(self):
        base = [5] * 20
        recovered = [5, 5, 5, 5, 20, 40, 60, 45, 25, 12, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5]
        r1 = _compute_recovery(base, recovered, closure_end=8)
        self.assertTrue(r1["recovered_within_horizon"])
        self.assertEqual(r1["recovery_minutes_after_reopen"], 2)

        unrecovered = [5] * 4 + [20, 40, 60, 80, 90, 95, 90, 85, 80, 75, 70, 65, 60, 55, 50, 45]
        r2 = _compute_recovery(base, unrecovered, closure_end=8)
        self.assertFalse(r2["recovered_within_horizon"])
        self.assertIsNone(r2["recovery_minutes_after_reopen"])

    def test_validation_bounds_and_citywide_config(self):
        city = synthetic_ahmedabad_fixture()
        cfg = validate_citywide_config({
            "closed_link_ids": ["sg_nb_1"],
            "direction": "northbound",
            "closure_date": "2026-11-30",
            "start_time_ist": "17:30",
            "duration_min": 120,
            "warmup_min": 45,
            "recovery_min": 90,
            "seed": 17,
            "replications": 2,
        }, city=city)
        self.assertEqual(cfg["direction"], "northbound")
        self.assertEqual(cfg["duration_min"], 120)
        for bad in (
            {"closed_link_ids": ["unknown_link"]},
            {"closed_link_ids": ["sg_nb_1"], "duration_min": 5},
            {"closed_link_ids": ["sg_nb_1"], "duration_min": 500},
            {"closed_link_ids": ["sg_nb_1"], "demand_scale": 5.0},
            {"closed_link_ids": ["sg_nb_1"], "replications": 32},
            {"closed_link_ids": ["sg_nb_1"], "closure_date": "not-a-date"},
            {"closed_link_ids": ["sg_nb_1"], "rain_mm_h": math.nan},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_citywide_config(bad, city=city)

    def test_paired_uncertainty_capture_parity_and_double_counting_guard(self):
        city = synthetic_ahmedabad_fixture()
        base_cfg = {
            "closed_link_ids": ["sg_nb_1", "sg_nb_2"],
            "direction": "northbound",
            "closure_date": "2026-11-30",
            "start_time_ist": "17:30",
            "duration_min": 60,
            "warmup_min": 20,
            "recovery_min": 40,
            "seed": 400,
            "replications": 2,
            "od_origin_id": "n_south",
            "od_dest_id": "n_north",
        }
        r_cap = run_citywide_experiment(base_cfg, city=city, capture_frames=True)
        r_nocap = run_citywide_experiment(base_cfg, city=city, capture_frames=False)
        self.assertEqual(r_cap["version"], REPORT_VERSION)
        self.assertEqual(r_cap["build_id"], BUILD_ID)
        for s1, s2 in zip(r_cap["strategies"], r_nocap["strategies"]):
            self.assertEqual(s1["metrics"], s2["metrics"])
            self.assertEqual(s1["paired"], s2["paired"])
            self.assertEqual(s2["frames"], [])
            self.assertEqual(len(s1["replicates"]), 2)
            self.assertEqual(s1["replicates"][0]["demand_hash"], r_cap["strategies"][0]["replicates"][0]["demand_hash"])

        # Same config produces identical metrics and deterministic digest modulo wall clock timestamp
        r_repeat = run_citywide_experiment(base_cfg, city=city, capture_frames=True)
        self.assertEqual(digest_obj(r_cap["strategies"]), digest_obj(r_repeat["strategies"]))

        # Legacy undirected observations retain provenance but cannot update directional costs
        snap = {
            "data_classification": "observed_live",
            "provider": "tomtom",
            "matched_links": {"sg_nb_1": {"congestion_ratio": 0.45, "current_speed_kph": 24.0}},
            "coverage": {"matched_segments": 1, "share_pct": 6.25},
        }
        r_obs = run_citywide_experiment(base_cfg, city=city, traffic_snapshot=snap, capture_frames=False)
        self.assertNotEqual(r_cap["id"], r_obs["id"])
        self.assertEqual(r_obs["traffic_evidence"]["applied_directions"], [])
        self.assertEqual(r_obs["traffic_evidence"]["data_classification"], "observed_live")


if __name__ == "__main__":
    unittest.main()
