"""Unit tests for traffic adapters, map-matching, secret redaction, and outage fallback."""
from __future__ import annotations

from datetime import datetime, timedelta
import os
import unittest
from unittest.mock import patch

from api import traffic


def mini_city() -> dict:
    return {
        "nodes": [
            {"id": "n1", "lon": 72.5000, "lat": 23.0200, "x": 0.0, "y": 0.0},
            {"id": "n2", "lon": 72.5000, "lat": 23.0300, "x": 0.0, "y": 100.0},
            {"id": "n3", "lon": 72.5100, "lat": 23.0300, "x": 100.0, "y": 100.0},
        ],
        "links": [
            {
                "id": "sg_nb",
                "name": "SG Highway",
                "a": "n1",
                "b": "n2",
                "direction": "a_to_b",
                "highway": "trunk",
                "length_km": 1.11,
                "speed_kph": 60.0,
                "capacity_vpm": 30.0,
            },
            {
                "id": "cross_st",
                "name": "Cross Street",
                "a": "n2",
                "b": "n3",
                "direction": "both",
                "highway": "secondary",
                "length_km": 1.02,
                "speed_kph": 40.0,
                "capacity_vpm": 16.0,
            },
        ],
    }


class TrafficAdapterTests(unittest.TestCase):
    def setUp(self):
        traffic._MEMORY_CACHE.clear()

    def test_missing_credentials_falls_back_to_labeled_modeled_mode(self):
        with patch.dict(os.environ, {}, clear=True):
            snap = traffic.fetch_traffic_snapshot(mini_city(), target_dt_ist=datetime.now(traffic.IST))
        self.assertEqual(snap["provider"], "modeled")
        self.assertEqual(snap["data_classification"], "modeled_only")
        self.assertEqual(snap["status"], "unavailable")
        self.assertEqual(snap["matched_links"], {})
        self.assertIn("modeled", snap["message"].lower())

    def test_tomtom_fixture_success_map_matching_and_no_secret_leak(self):
        city = mini_city()

        def fake_fetch(url, **_kwargs):
            self.assertIn("super-secret-tomtom-key", url)
            return {
                "flowSegmentData": {
                    "currentSpeed": 28,
                    "freeFlowSpeed": 56,
                    "confidence": 0.94,
                    "roadClosure": False,
                    "coordinates": {
                        "coordinate": [
                            {"longitude": 72.50002, "latitude": 23.0210},
                            {"longitude": 72.50002, "latitude": 23.0290},
                        ]
                    },
                }
            }

        with patch.dict(os.environ, {"TOMTOM_API_KEY": "super-secret-tomtom-key"}, clear=True):
            snap = traffic.fetch_traffic_snapshot(
                city,
                target_link_ids=["sg_nb"],
                target_dt_ist=datetime.now(traffic.IST),
                fetcher=fake_fetch,
            )
        self.assertEqual(snap["provider"], "tomtom")
        self.assertEqual(snap["data_classification"], "observed_live")
        self.assertIn("sg_nb", snap["matched_links"])
        self.assertEqual(snap["matched_links"]["sg_nb"]["observed_speed_kph"], 28.0)
        self.assertEqual(snap["matched_links"]["sg_nb"]["confidence"], "high")
        self.assertNotIn("super-secret-tomtom-key", str(snap))

    def test_partial_timeout_keeps_success_and_reports_failed_probe(self):
        def fetch(url, **kwargs):
            if "23.02" in url:
                raise TimeoutError("read timed out")
            return {"flowSegmentData": {"currentSpeed": 28, "freeFlowSpeed": 50}}
        probes = [(72.5, 23.01, "target:a"), (72.5, 23.02, "nearby")]
        raw = traffic._query_tomtom("fixture-only", probes, fetcher=fetch)
        self.assertEqual([s["query_label"] for s in raw["samples"]], ["target:a"])
        self.assertEqual(raw["probe_failures"], [{"location": "nearby", "error": "read timed out"}])

    def test_target_check_calls_only_requested_road(self):
        calls = []
        def fetch(url, **kwargs):
            calls.append(kwargs["timeout"])
            raise TimeoutError("read timed out")
        with patch.dict(os.environ, {"TOMTOM_API_KEY": "fixture-only"}, clear=True):
            result = traffic.fetch_traffic_snapshot(mini_city(), target_link_ids=["sg_nb"],
                                                    target_only=True, fetcher=fetch)
        self.assertEqual(calls, [15.0])
        self.assertEqual(result["coverage"]["attempted_locations"], 1)
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("read timed out", result["message"])

    def test_opposite_oneway_sample_is_rejected_not_forced(self):
        idx = traffic.GraphSpatialIndex(mini_city())
        matched, coverage = idx.match_samples([
            {
                # Points south (b -> a) on a northbound-only link (n1 -> n2)
                "coordinates": [[72.5000, 23.0280], [72.5000, 23.0220]],
                "current_speed_kph": 35.0,
                "free_flow_kph": 55.0,
            }
        ])
        self.assertEqual(matched, {})
        self.assertEqual(coverage["unmatched_samples"], 1)

    def test_outage_falls_back_to_stale_then_unavailable_with_redacted_secrets(self):
        city = mini_city()
        now = datetime.now(traffic.IST)

        def ok_fetch(_url, **_kwargs):
            return {
                "flowSegmentData": {
                    "currentSpeed": 30,
                    "freeFlowSpeed": 50,
                    "coordinates": {"coordinate": [{"longitude": 72.5000, "latitude": 23.022}, {"longitude": 72.5000, "latitude": 23.028}]},
                }
            }

        def fail_fetch(url, **_kwargs):
            raise RuntimeError(f"HTTP 429 on {url} Bearer secret-bearer-123")

        with patch.dict(os.environ, {"TOMTOM_API_KEY": "secret-tomtom-xyz"}, clear=True):
            first = traffic.fetch_traffic_snapshot(city, target_link_ids=["sg_nb"], target_dt_ist=now, fetcher=ok_fetch)
            self.assertEqual(first["status"], "live")
            # Age cache past 120s fresh window so it re-queries and fails -> stale fallback
            for entry in traffic._MEMORY_CACHE.values():
                entry["ts"] -= 300
            stale = traffic.fetch_traffic_snapshot(
                city, target_link_ids=["sg_nb"], target_dt_ist=now, allow_stale_fallback=True, fetcher=fail_fetch
            )
            self.assertEqual(stale["status"], "stale_fallback")
            self.assertEqual(stale["data_classification"], "stale_observation")
            self.assertGreaterEqual(stale["age_seconds"], 299)
            self.assertNotIn("secret-tomtom-xyz", str(stale))
            self.assertNotIn("secret-bearer-123", str(stale))
            # Force stale window expiration -> unavailable modeled fallback
            for entry in traffic._MEMORY_CACHE.values():
                entry["ts"] -= 5000
            down = traffic.fetch_traffic_snapshot(
                city, target_link_ids=["sg_nb"], target_dt_ist=now, allow_stale_fallback=True, max_stale_seconds=1800, fetcher=fail_fetch
            )
            self.assertEqual(down["status"], "unavailable")
            self.assertEqual(down["data_classification"], "modeled_only")
            self.assertNotIn("secret-tomtom-xyz", str(down))

    def test_future_and_historical_dates_are_labeled_honestly(self):
        city = mini_city()
        now = datetime.now(traffic.IST)
        with patch.dict(os.environ, {"TOMTOM_API_KEY": "unused-key"}, clear=True):
            future = traffic.fetch_traffic_snapshot(city, target_dt_ist=now + timedelta(days=3))
            past = traffic.fetch_traffic_snapshot(city, target_dt_ist=now - timedelta(days=30))
        self.assertEqual(future["data_classification"], "forecast")
        self.assertEqual(past["data_classification"], "historical_profile")


if __name__ == "__main__":
    unittest.main()
