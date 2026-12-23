"""API integration tests for citywide Ahmedabad routes, search, caching, concurrency coalescing, and redirects."""
from __future__ import annotations

import concurrent.futures
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api.main import create_app
from api.storage import RunStore
from tests.test_city_engine import synthetic_ahmedabad_fixture


class CityApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(
            os.environ,
            {
                "TOMTOM_API_KEY": "",
                "HERE_API_KEY": "",
                "MAPPLS_CLIENT_ID": "",
                "OPENAI_API_KEY": "",
                "CAUSALIS_LLM_API_KEY": "",
                "CAUSALIS_WEATHER_LIVE": "false",
            },
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.store = RunStore(sqlite_path=Path(self.temp.name) / "city.sqlite3")
        self.city = synthetic_ahmedabad_fixture()
        self.calls = []

    def client(self, **kwargs):
        return TestClient(
            create_app(store=self.store, city_data=self.city, static_dir=self.temp.name, **kwargs),
            raise_server_exceptions=kwargs.pop("raise_server_exceptions", True),
        )

    def test_health_city_search_stretch_and_invalid_direction(self):
        with self.client() as c:
            h = c.get("/api/health").json()
            self.assertEqual(h["status"], "ok")
            self.assertEqual(h["traffic_provider"], "modeled")

            s = c.get("/api/search", params={"q": "SG Highway"}).json()
            self.assertGreaterEqual(len(s["roads"]), 2)

            prev = c.post("/api/stretch-preview", json={"from_node_id": "n_south", "to_node_id": "n_north"}).json()
            self.assertEqual(prev["link_ids"], ["sg_nb_1", "sg_nb_2"])
            self.assertIn("northbound", prev["valid_directions"])

            for bad_body in ({}, {"config": {"closed_link_ids": ["nonexistent"]}}, {"question": "Build a canal", "typo": 1}):
                self.assertEqual(c.post("/api/runs", json=bad_body).status_code, 422)

            bad = c.post("/api/runs", json={"config": {
                "closed_link_ids": ["sg_nb_1"],
                "direction": "southbound",
                "closure_date": "2026-11-30",
                "start_time_ist": "17:30",
                "duration_min": 60,
                "replications": 1,
            }})
            self.assertEqual(bad.status_code, 422)
            self.assertIn("northbound", str(bad.json()))
            self.assertEqual(c.get("/api/runs/missing_id_99").status_code, 404)

    def test_cache_hit_invalidation_and_restart_persistence(self):
        cfg = {
            "closed_link_ids": ["sg_nb_1", "sg_nb_2"],
            "direction": "northbound",
            "closure_date": "2026-11-30",
            "start_time_ist": "17:30",
            "duration_min": 60,
            "warmup_min": 15,
            "recovery_min": 30,
            "replications": 1,
            "seed": 2026,
        }
        with self.client() as c:
            r1 = c.post("/api/runs", json={"config": cfg}).json()
            self.assertEqual(r1["cache_status"], "computed")
            r2 = c.post("/api/runs", json={"config": cfg}).json()
            self.assertEqual(r2["cache_status"], "exact_cache_hit")
            self.assertEqual(r1["id"], r2["id"])
            r3 = c.post("/api/runs", json={"config": {**cfg, "duration_min": 90}}).json()
            self.assertEqual(r3["cache_status"], "computed")
            self.assertNotEqual(r1["id"], r3["id"])
            fetched = c.get("/api/runs/" + r1["id"]).json()
            self.assertEqual(fetched["id"], r1["id"])

        with self.client() as restarted:
            rehit = restarted.post("/api/runs", json={"config": cfg}).json()
            self.assertEqual(rehit["cache_status"], "exact_cache_hit")
            self.assertEqual(restarted.get("/api/runs/" + r1["id"]).json()["id"], r1["id"])

    def test_concurrent_requests_coalesce_limit_and_partial_failure_retry(self):
        started, release = threading.Event(), threading.Event()

        def stub_sim(cfg, **_kw):
            self.calls.append(cfg["seed"])
            return {"id": f"stub_{cfg['seed']}", "config": cfg, "strategies": []}

        def slow_sim(cfg, **_kw):
            started.set()
            if not release.wait(8):
                raise RuntimeError("timed out")
            return stub_sim(cfg)

        app = create_app(store=self.store, city_data=self.city, static_dir=self.temp.name, simulation=slow_sim, slots=1)
        with TestClient(app) as client, concurrent.futures.ThreadPoolExecutor(3) as pool:
            def post_seed(s):
                return client.post("/api/runs", json={"config": {
                    "closed_link_ids": ["sg_nb_1"], "direction": "northbound",
                    "closure_date": "2026-11-30", "start_time_ist": "17:30",
                    "duration_min": 60, "seed": s, "replications": 1,
                }})
            f1 = pool.submit(post_seed, 111)
            self.assertTrue(started.wait(5))
            f2 = pool.submit(post_seed, 111)
            try:
                f3 = post_seed(222)
                self.assertEqual(f3.status_code, 429)
                self.assertIn("retry-after", f3.headers)
            finally:
                release.set()
            self.assertEqual(f1.result().json()["id"], f2.result().json()["id"])
            self.assertEqual(len(self.calls), 1)

        fail_flag = {"fail": True}
        def flaky_sim(cfg, **_kw):
            if fail_flag["fail"]:
                fail_flag["fail"] = False
                raise RuntimeError("transient error")
            return stub_sim(cfg)

        app2 = create_app(store=self.store, city_data=self.city, static_dir=self.temp.name, simulation=flaky_sim)
        with TestClient(app2, raise_server_exceptions=False) as client2:
            body = {"config": {"closed_link_ids": ["sg_nb_1"], "direction": "northbound",
                               "closure_date": "2026-11-30", "start_time_ist": "17:30", "duration_min": 60, "seed": 89}}
            self.assertEqual(client2.post("/api/runs", json=body).status_code, 500)
            self.assertEqual(client2.post("/api/runs", json=body).status_code, 200)

    def test_legacy_ahmedabad_map_redirects_to_root(self):
        with self.client() as c:
            resp = c.get("/ahmedabad-map/", follow_redirects=False)
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(resp.headers["location"], "/")


if __name__ == "__main__":
    unittest.main()
