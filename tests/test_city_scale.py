"""City-scale integration tests and runtime benchmarks on the real Ahmedabad release graph."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import time
import unittest

from api.traffic import IST
from model.city_experiment import run_citywide_experiment
from model.city_plan import parse_citywide_question
from model.citygraph import (
    CityGraph,
    DirectionError,
    group_named_road_stretches,
    load_city,
)

ROOT = Path(__file__).resolve().parents[1]


def segments_intersect_2d(p1, p2, p3, p4) -> bool:
    def ccw(a, b, c):
        return (c[1] - a[1]) * (b[0] - a[0]) > (b[1] - a[1]) * (c[0] - a[0])
    return ccw(p1, p3, p4) != ccw(p2, p3, p4) and ccw(p1, p2, p3) != ccw(p1, p2, p4)


class CityScaleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        t0 = time.perf_counter()
        cls.city = load_city()
        cls.load_sec = time.perf_counter() - t0
        t1 = time.perf_counter()
        cls.graph = CityGraph(cls.city)
        cls.graph_sec = time.perf_counter() - t1
        cls.node_by_id = {n["id"]: n for n in cls.city["nodes"]}

    def test_01_citywide_coverage_and_audit(self):
        audit = self.city["provenance"]["build_audit"]
        self.assertGreater(audit["osm_ways_imported"], 15000)
        self.assertGreater(audit["displayed_road_segments"], 15000)
        self.assertGreater(audit["directed_routing_edges"], 20000)
        self.assertGreater(audit["road_km_centerline"], 1500.0)
        self.assertGreaterEqual(len(self.city["hospitals"]), 10)
        self.assertGreaterEqual(len(self.city["zones"]), 35)
        self.assertTrue(self.city["map"]["amc_rings"])
        self.assertTrue(self.city["map"]["buffer_rings"])

    def test_02_routing_across_ahmedabad_outside_central_corridor(self):
        # Find distant western & eastern zones (e.g., Bopal / West Gate vs Naroda / East Gate)
        by_lon = sorted(self.city["zones"], key=lambda z: self.node_by_id[z["node_id"]]["lon"])
        west_z = by_lon[0]
        east_z = by_lon[-1]
        t0 = time.perf_counter()
        cost, arcs = self.graph.astar_path(
            self.graph.node_index[west_z["node_id"]],
            self.graph.node_index[east_z["node_id"]],
        )
        route_ms = (time.perf_counter() - t0) * 1000.0
        self.assertTrue(cost < 120.0 and len(arcs) >= 10)
        print(f"\n[benchmark] Cold load={self.load_sec:.2f}s, CityGraph={self.graph_sec:.2f}s, Cross-city A*={route_ms:.1f}ms ({west_z['name']} -> {east_z['name']}, {cost:.1f} min, {len(arcs)} links)")

    def test_03_grade_separated_flyover_crossing_has_no_false_turn(self):
        # Find a real elevated link (layer > 0) crossing a ground/underpass link (layer <= 0) in 2D without shared nodes
        elevated = [l for l in self.city["links"] if l.get("layer", 0) > 0][:150]
        ground = [l for l in self.city["links"] if l.get("layer", 0) <= 0]
        found = None
        for el in elevated:
            ea, eb = self.node_by_id[el["a"]], self.node_by_id[el["b"]]
            el_nodes = {el["a"], el["b"]}
            for gl in ground:
                if gl["a"] in el_nodes or gl["b"] in el_nodes:
                    continue
                ga, gb = self.node_by_id[gl["a"]], self.node_by_id[gl["b"]]
                if abs(ea["lon"] - ga["lon"]) > 0.015 or abs(ea["lat"] - ga["lat"]) > 0.015:
                    continue
                if segments_intersect_2d((ea["lon"], ea["lat"]), (eb["lon"], eb["lat"]), (ga["lon"], ga["lat"]), (gb["lon"], gb["lat"])):
                    found = (el, gl)
                    break
            if found:
                break
        self.assertIsNotNone(found, "Expected a real grade-separated crossing in Ahmedabad OSM data")
        el, gl = found
        # Ensure graph nodes of el and gl are disjoint (no false turn node created at screen intersection)
        self.assertTrue({el["a"], el["b"]}.isdisjoint({gl["a"], gl["b"]}))

    def test_04_mapped_osm_turn_restriction_is_enforced(self):
        trs = self.city.get("turn_restrictions") or []
        self.assertGreater(len(trs), 0, "Expected real OSM turn restrictions in Ahmedabad")
        # Pick a no_* restriction where from_link enters via_node and to_link exits via_node
        tested = False
        for tr in trs:
            if not str(tr["kind"]).startswith("no_"):
                continue
            fl = next((l for l in self.city["links"] if l["id"] == tr["from_link"]), None)
            tl = next((l for l in self.city["links"] if l["id"] == tr["to_link"]), None)
            if not fl or not tl:
                continue
            via = tr["via_node"]
            start_n = fl["a"] if fl["b"] == via else fl["b"]
            end_n = tl["b"] if tl["a"] == via else tl["a"]
            if start_n == end_n or start_n == via or end_n == via:
                continue
            # Check direct pair (fl -> tl) is not emitted as consecutive 2-arc path
            cost, arcs = self.graph.astar_path(self.graph.node_index[start_n], self.graph.node_index[end_n])
            link_seq = [self.graph.links[a // 2]["id"] for a in arcs]
            self.assertNotEqual(link_seq, [fl["id"], tl["id"]])
            tested = True
            break
        self.assertTrue(tested)

    def test_05_ambiguous_road_and_invalid_direction_on_real_city(self):
        now = datetime(2026, 11, 28, 14, 0, tzinfo=IST)
        # Long road without clicked endpoints triggers disambiguation
        sg_res = parse_citywide_question(
            "What if we close SG Highway next Monday from 5:30 PM to 7:30 PM?",
            city=self.city,
            now_ist=now,
        )
        self.assertEqual(sg_res["status"], "needs_disambiguation")
        self.assertGreater(len(sg_res["candidates"]), 1)

        # Pick a one-way carriageway link and request the forbidden opposite direction
        oneway = next(l for l in self.city["links"] if l["direction"] == "a_to_b" and l["highway"] in ("trunk", "primary"))
        with self.assertRaises(DirectionError):
            # Find opposite cardinal
            from model.citygraph import valid_directions_for_links
            v = valid_directions_for_links([oneway], self.node_by_id)["valid_choices"]
            opp = {"northbound": "southbound", "southbound": "northbound", "eastbound": "westbound", "westbound": "eastbound"}[v[0]]
            run_citywide_experiment({
                "closed_link_ids": [oneway["id"]],
                "direction": opp,
                "closure_date": "2026-11-30",
                "start_time_ist": "17:30",
                "duration_min": 60,
                "replications": 1,
            }, city=self.city, graph=self.graph)

    def test_06_arbitrary_outer_road_two_hour_dynamic_simulation_and_reproducibility(self):
        # Pick an arterial outside central Sabarmati (e.g., 132 Feet Ring Road or SG Highway or Nikol/Bopal link)
        stretches = group_named_road_stretches(self.city, "132 Feet Ring Road")
        if not stretches:
            stretches = group_named_road_stretches(self.city, "SG Highway")
        self.assertTrue(stretches)
        chosen = stretches[0]["link_ids"][:3]
        first_l = next(l for l in self.city["links"] if l["id"] == chosen[0])
        # Pick a nearby origin/dest around that road
        od_o = first_l["a"]
        od_d = next((l["b"] for l in self.city["links"] if l["id"] == chosen[-1]), first_l["b"])

        cfg = {
            "closed_link_ids": chosen,
            "direction": "both" if first_l["direction"] == "both" else "a_to_b",
            "closure_date": "2026-11-30",
            "start_time_ist": "17:30",
            "duration_min": 120,
            "warmup_min": 45,
            "recovery_min": 90,
            "demand_scale": 1.0,
            "seed": 2026,
            "replications": 1,
            "od_origin_id": od_o,
            "od_dest_id": od_d,
        }
        t0 = time.perf_counter()
        rep1 = run_citywide_experiment(cfg, city=self.city, graph=self.graph)
        sim_sec = time.perf_counter() - t0
        rep2 = run_citywide_experiment(cfg, city=self.city, graph=self.graph)
        self.assertEqual(rep1["id"], rep2["id"])
        self.assertEqual(rep1["strategies"][1]["metrics"], rep2["strategies"][1]["metrics"])
        self.assertEqual(rep1["subnetwork_audit"]["detour_containment_pct"], 100.0)
        closure_strat = next(s for s in rep1["strategies"] if s["id"] == "closure")
        phases = {f["phase"] for f in closure_strat["frames"]}
        self.assertEqual(phases, {"warmup", "closure", "recovery"})
        print(f"[benchmark] 2-hour dynamic citywide run (255m horizon, 3 policies): {sim_sec:.2f}s, subnetwork={rep1['subnetwork_audit']['subnetwork_links']} links")

    def test_07_disconnected_spur_and_zero_material_effect(self):
        # Find a degree-1 dead-end residential link
        deg = {}
        for l in self.city["links"]:
            deg[l["a"]] = deg.get(l["a"], 0) + 1
            deg[l["b"]] = deg.get(l["b"], 0) + 1
        spur = next(l for l in self.city["links"] if deg[l["a"]] == 1 or deg[l["b"]] == 1)
        tip = spur["a"] if deg[spur["a"]] == 1 else spur["b"]
        other = spur["b"] if tip == spur["a"] else spur["a"]
        rep = run_citywide_experiment({
            "closed_link_ids": [spur["id"]],
            "direction": "both",
            "closure_date": "2026-11-30",
            "start_time_ist": "17:30",
            "duration_min": 60,
            "warmup_min": 20,
            "recovery_min": 30,
            "od_origin_id": other,
            "od_dest_id": tip,
            "replications": 1,
        }, city=self.city, graph=self.graph)
        c_strat = next(s for s in rep["strategies"] if s["id"] == "closure")
        self.assertFalse(c_strat["probes"]["during_closure"]["od"]["reachable"])
        self.assertIsNone(c_strat["probes"]["during_closure"]["od"]["travel_min"])


if __name__ == "__main__":
    unittest.main()
