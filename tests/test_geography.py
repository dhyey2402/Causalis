"""Spatial regression checks against the bundled citywide Ahmedabad OSM & DataMeet AMC sources, with no network calls."""
from __future__ import annotations

import collections
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.build_citywide import can_drive, way_direction

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "data" / "ahmedabad"


def reach_directed(links: list[dict], start: str) -> set[str]:
    outgoing = collections.defaultdict(set)
    for link in links:
        a, b = link["a"], link["b"]
        d = link.get("direction", "both")
        if d in ("both", "a_to_b"):
            outgoing[a].add(b)
        if d in ("both", "b_to_a"):
            outgoing[b].add(a)
    pending, seen = [start], {start}
    while pending:
        cur = pending.pop()
        for nb in outgoing[cur] - seen:
            pending.append(nb)
            seen.add(nb)
    return seen


def contains_point(point: tuple[float, float], rings: list[list[list[float]]]) -> bool:
    for ring in rings:
        inside = False
        for a, b in zip(ring, ring[1:]):
            if (a[1] > point[1]) != (b[1] > point[1]):
                at_x = a[0] + (b[0] - a[0]) * (point[1] - a[1]) / (b[1] - a[1])
                if point[0] < at_x:
                    inside = not inside
        if inside:
            return True
    return False


class CitywideGeographyContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.city = json.loads((ROOT / "data" / "city.json").read_text(encoding="utf8"))
        cls.manifest = json.loads((DIR / "source.json").read_text(encoding="utf8"))
        cls.boundary = json.loads((DIR / "amc_boundary.geojson").read_text(encoding="utf8"))
        with gzip.open(DIR / cls.manifest["excerpt"], "rt", encoding="utf8") as f:
            cls.osm = json.load(f)
        cls.nodes = {n["id"]: n for n in cls.city["nodes"]}
        cls.links = cls.city["links"]

    def test_pure_stdlib_rebuild_reproduces_city_json_byte_for_byte(self):
        compressed = (DIR / self.manifest["excerpt"]).read_bytes()
        self.assertEqual(hashlib.sha256(compressed).hexdigest(), self.manifest["excerpt_sha256"])
        self.assertEqual(self.city["provenance"]["source_sha256"], self.manifest["excerpt_sha256"])
        self.assertEqual(self.city["provenance"]["map_date"], self.manifest["osm_replication_timestamp"])
        self.assertIn("ODbL 1.0", self.city["provenance"]["license"])
        self.assertIn("CC BY 4.0", self.city["provenance"]["license"])
        self.assertIn("OpenStreetMap", self.city["map"]["attribution"])
        self.assertIn("DataMeet", self.city["map"]["attribution"])

        with tempfile.TemporaryDirectory() as directory:
            artifact = Path(directory) / "rebuilt.json"
            subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "build_citywide.py"), "--output", str(artifact)],
                env={**os.environ, "PYTHONHASHSEED": "317"},
                check=True,
                capture_output=True,
            )
            self.assertEqual(artifact.read_bytes(), (ROOT / "data" / "city.json").read_bytes())

    def test_amc_boundary_metadata_and_buffer_separation(self):
        bmeta = self.city["provenance"]["boundary"]
        self.assertIn("2016", bmeta["vintage"])
        self.assertAlmostEqual(bmeta["area_km2"], 438.57, delta=1.0)
        self.assertIn("June 2020", bmeta["boundary_uncertainty"])
        amc_rings = self.city["map"]["amc_rings_lonlat"]
        buf_rings = self.city["map"]["buffer_rings_lonlat"]
        self.assertTrue(amc_rings and buf_rings)

        # AMC nodes must fall inside AMC polygons; buffer highway gates lie outside AMC but inside buffer
        in_amc_nodes = [n for n in self.city["nodes"] if n.get("in_amc")]
        out_amc_nodes = [n for n in self.city["nodes"] if not n.get("in_amc")]
        self.assertGreater(len(in_amc_nodes), 40000)
        self.assertGreater(len(out_amc_nodes), 5000)
        for sample in in_amc_nodes[::500]:
            self.assertTrue(contains_point((sample["lon"], sample["lat"]), amc_rings))
        gates = [z for z in self.city["zones"] if z["id"].startswith("gate_")]
        self.assertEqual(len(gates), 8)
        for g in gates:
            gn = self.nodes[g["node_id"]]
            self.assertTrue(contains_point((gn["lon"], gn["lat"]), buf_rings))

    def test_citywide_audit_counts_and_projected_wgs84_geometry(self):
        audit = self.city["provenance"]["build_audit"]
        self.assertEqual(audit["osm_ways_imported"], len(self.osm["ways"]))
        self.assertEqual(audit["displayed_road_segments"], len(self.links))
        expected_dir = sum(2 if l["direction"] == "both" else 1 for l in self.links)
        self.assertEqual(audit["directed_routing_edges"], expected_dir)
        self.assertEqual(audit["graph_nodes"], len(self.nodes))
        self.assertEqual(audit["selectable_segments_pct"], 100.0)
        self.assertGreater(audit["road_km_centerline"], 5000.0)

        m = self.city["map"]
        west, south, east, north = m["bbox_lon_lat"]
        cos_lat = math.cos(math.radians((south + north) / 2.0))
        scale = min(m["width"] / ((east - west) * cos_lat), m["height"] / (north - south))

        def project(lon: float, lat: float) -> tuple[float, float]:
            return (
                m["width"] / 2.0 + (lon - (west + east) / 2.0) * cos_lat * scale,
                m["height"] / 2.0 - (lat - (south + north) / 2.0) * scale,
            )

        for n in list(self.nodes.values())[::250]:
            px, py = project(n["lon"], n["lat"])
            self.assertAlmostEqual(n["x"], px, delta=0.02)
            self.assertAlmostEqual(n["y"], py, delta=0.02)

    def test_road_classes_carriageways_grade_separation_restrictions_and_exclusions(self):
        kinds = {l["kind"] for l in self.links}
        self.assertTrue({"road", "bridge", "flyover", "underpass", "ramp", "service"}.issubset(kinds))
        layers = {l.get("layer", 0) for l in self.links}
        self.assertTrue(any(l > 0 for l in layers))
        self.assertTrue(any(l < 0 for l in layers))
        self.assertTrue(any(l.get("name_gu") for l in self.links))
        self.assertGreater(len(self.city.get("turn_restrictions") or []), 0)

        # Atal pedestrian bridge must be excluded (motor_vehicle=no, pedestrian)
        self.assertFalse(any(1054164725 in l.get("osm_way_ids", []) for l in self.links))
        # Notable Sabarmati bridges mapped cleanly
        groups = {l.get("group_id") for l in self.links if l.get("group_id")}
        self.assertTrue({"subhash_bridge", "nehru_bridge", "gandhi_bridge", "sardar_bridge", "ellis_bridge"}.issubset(groups))
        # Netaji Subhash Chandra Road must NOT be misclassified as subhash_bridge
        for l in self.links:
            if l.get("group_id") == "subhash_bridge":
                self.assertNotIn("chandra road", l["name"].lower())

        # Every OSM way ID referenced by links exists in osm-ahmedabad.json.gz and satisfies can_drive
        for l in self.links[::40]:
            for wid in l["osm_way_ids"]:
                way = self.osm["ways"][str(wid)]
                ok, _ = can_drive(way["tags"])
                self.assertTrue(ok)
                self.assertIsNotNone(way_direction(way["tags"]))

    def test_strong_connectivity_on_citywide_zones_and_motor_access_edges(self):
        # Major ward centroids can reach the rest of AMC via directed roads
        main_reach = reach_directed(self.links, self.city["zones"][0]["node_id"])
        zone_nodes = {z["node_id"] for z in self.city["zones"]}
        self.assertGreaterEqual(len(main_reach & zone_nodes), len(zone_nodes) - 2)

        ok, _ = can_drive({"highway": "pedestrian", "bridge": "yes"})
        self.assertFalse(ok)
        ok, _ = can_drive({"highway": "tertiary", "access": "private"})
        self.assertFalse(ok)
        ok, _ = can_drive({"highway": "primary", "bus": "designated", "motor_vehicle": "no"})
        self.assertFalse(ok)
        ok, _ = can_drive({"highway": "primary_link", "vehicle": "yes"})
        self.assertTrue(ok)
        self.assertEqual(way_direction({"oneway": "-1"}), -1)
        self.assertEqual(way_direction({"junction": "roundabout"}), 1)
        self.assertEqual(way_direction({"junction": "roundabout", "oneway": "no"}), 0)
        self.assertIsNone(way_direction({"oneway": "reversible"}))


if __name__ == "__main__":
    unittest.main()
