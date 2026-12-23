"""Analytic tests and model invariants, all on local synthetic fixtures."""
from collections import deque
import json
import math
from pathlib import Path
import unittest

from model.engine import (Network, POLICIES, Request, Router, Simulation, freeze_tape, make_tape,
                          rain_at, road_state, simulate)


def road(name, a, b, minutes=1.0, rate=1.0, kind="road", **kw):
    return {"id": name, "name": name, "a": a, "b": b, "length_km": minutes,
            "speed_kph": 60, "capacity_vpm": rate, "exposure": 0.5, "kind": kind, **kw}


def small_city():
    return {
        "nodes": [
            {"id": "w", "name": "West", "kind": "district", "population": 100, "bank": "west"},
            {"id": "h", "name": "Hospital", "kind": "hospital", "population": 0, "bank": "east"},
            {"id": "s", "name": "Shelter", "kind": "shelter", "population": 0, "bank": "east"}],
        "links": [road("bridge_a", "w", "h", 2, 1, "bridge"), road("access", "h", "s")],
        "fleet": ["w"], "staging_node": "w"}


BASE = {"bridge": "bridge_a", "closure_hours": 1, "rain_mm_h": 0, "demand_scale": 1}


def multi_link_city():
    city = small_city()
    city["links"] = [
        road("bridge_a", "w", "h", 2.0, 1.0, "bridge", bridge_id="nehru_bridge", exposure=0.8),
        road("detour_path", "w", "s", 4.0, 1.2, "road", detour=True, exposure=0.4),
        road("access", "h", "s", 1.0, 1.2, "road", exposure=0.3),
    ]
    city["selectable_bridges"] = [{"id": "nehru_bridge", "name": "Nehru Bridge", "aliases": ["bridge_a"]}]
    return city


class CoreSimulationTests(unittest.TestCase):
    def run_fixture(self, requests, *, city=None, policy="baseline", hours=1, horizon=130, capture=False):
        return simulate(city or small_city(), {**BASE, "closure_hours": hours}, policy, 42,
                        horizon=horizon, capture=capture, tape=freeze_tape(requests))

    def test_single_unloaded_trip_has_analytical_travel_time(self):
        r = self.run_fixture([Request(0, "car", 0, 1)])
        self.assertEqual(r["metrics"]["traffic_min"], 2)
        self.assertEqual(r["counts"]["entries"], 1)
        self.assertEqual(r["counts"]["traffic_observed_minutes"], 2)

    def test_segment_count_preserves_physical_time_on_unloaded_short_connectors(self):
        for count in (1, 2, 5, 10, 20, 100):
            with self.subTest(count=count):
                city = small_city()
                city["links"] = [road("access", "h", "s")]
                city["selectable_bridges"] = [{"id": "bridge_a", "name": "Bridge A", "aliases": []}]
                origin = "w"
                for i in range(count):
                    target = "h" if i == count - 1 else f"junction{i}"
                    if target != "h":
                        city["nodes"].append({"id": target, "kind": "junction", "bank": "west"})
                    edge = road(f"e{i}", origin, target, kind="bridge", bridge_id="bridge_a")
                    edge.update(length_km=0.2 / count, speed_kph=36)
                    city["links"].append(edge)
                    origin = target
                result = self.run_fixture([Request(0, "car", 0, 1)], city=city, horizon=2)
                self.assertEqual(result["metrics"]["traffic_min"] * 60, 20)
                self.assertEqual(result["counts"]["entries"], count)
                self.assertEqual(result["counts"]["vehicle_queue_minutes"], 0)

    def test_occupied_bridge_can_clear_at_exact_closure_boundary(self):
        city = small_city()
        city["nodes"].append({"id": "approach", "kind": "junction", "bank": "west"})
        city["links"] = [road("approach", "w", "approach", 0.75, 5),
                         road("bridge_a", "approach", "h", 0.25, 5, kind="bridge"),
                         road("access", "h", "s")]
        just_before = self.run_fixture([Request(59, "car", 0, 1)], city=city, policy="closure")
        self.assertEqual(just_before["metrics"]["traffic_min"], 1)
        city["links"][0]["length_km"] = 1
        at_boundary = self.run_fixture([Request(59, "car", 0, 1)], city=city, policy="closure")
        self.assertEqual(at_boundary["metrics"]["traffic_min"], 61.25)

    def test_fifo_capacity_and_independent_reverse_direction(self):
        requests = [Request(0, "car", 0, 1)] * 3 + [Request(0, "car", 1, 0)]
        r = self.run_fixture(requests, capture=True)
        # Westbound trip takes 2. Eastbound trips take 2, 3 and 4.
        self.assertEqual(r["metrics"]["traffic_min"], 11 / 4)
        self.assertEqual(r["counts"]["peak_queued"], 2)
        self.assertEqual(r["counts"]["vehicle_queue_minutes"], 3)
        self.assertEqual(r["frames"][0]["flows"], [2, 0])
        self.assertEqual(r["frames"][0]["queues"], [2, 0])

    def test_fractional_capacity_has_no_stored_integer_burst(self):
        c = small_city()
        c["links"][0]["capacity_vpm"] = .5
        r = self.run_fixture([Request(10, "car", 0, 1)] * 2, city=c)
        # Even after ten empty ticks two cars must use distinct gate openings at t=11,13.
        self.assertEqual(r["metrics"]["traffic_min"], 4)
        self.assertEqual(r["counts"]["peak_queued"], 2)

    def test_hard_closure_stops_new_entries_and_existing_trip_can_clear(self):
        r = self.run_fixture([Request(59, "car", 0, 1), Request(60, "car", 0, 1)],
                             policy="closure", capture=True)
        self.assertEqual(r["metrics"]["traffic_min"], (2 + 62) / 2)
        blocked = {f["minute"] for f in r["frames"] if "bridge_a" in f["closed"]}
        self.assertEqual(blocked, set(range(60, 120, 5)))
        self.assertEqual(r["metrics"]["hospital_access_pct"], 0)

    def test_unanswered_calls_and_unreachable_trips_preserve_denominators(self):
        c = small_city()
        c["nodes"].append({"id": "isolated", "kind": "district", "population": 300, "bank": "west"})
        r = self.run_fixture([Request(0, "car", 3, 1), Request(0, "evac", 3),
                              Request(0, "call", 3, scene_min=1, handover_min=1)], city=c)
        self.assertIsNone(r["metrics"]["traffic_min"])
        self.assertIsNone(r["metrics"]["ambulance_p90_min"])
        self.assertEqual(r["metrics"]["evacuation_pct"], 0)
        self.assertEqual(r["metrics"]["hospital_access_pct"], 25)
        self.assertEqual(r["counts"]["traffic_unfinished"], 1)
        self.assertEqual(r["counts"]["at_unreachable_node_end"], 2)
        self.assertEqual(r["counts"]["calls_unanswered"], 1)
        self.assertEqual(r["diagnostics"]["traffic_accrued_min"], 130)
        self.assertEqual(r["diagnostics"]["hospital_access_mean_min"], 2)
        self.assertEqual(r["diagnostics"]["hospital_reachable_pct"], 25)
        no_reach = self.run_fixture([], city=c, policy="closure")
        self.assertIsNone(no_reach["diagnostics"]["hospital_access_mean_min"])
        self.assertEqual(no_reach["diagnostics"]["hospital_reachable_pct"], 0)

    def test_hospital_travel_mean_is_weighted_across_sample_origins(self):
        city = small_city()
        city["nodes"][2]["population"] = 300
        result = self.run_fixture([], city=city)
        # 100 weight at 2 min, 300 at 1 min.
        self.assertEqual(result["diagnostics"]["hospital_access_mean_min"], 1.25)
        self.assertEqual(result["diagnostics"]["hospital_reachable_pct"], 100)

    def test_ambulance_wait_scene_transport_and_handover_gate_second_dispatch(self):
        calls = [Request(0, "call", 0, scene_min=2, handover_min=3)] * 2
        r = self.run_fixture(calls)
        # Call 1: immediate arrival, scene until 2, hospital at 4, released at 7.
        # Call 2: assigned at 7 from hospital and reaches the original scene at 9.
        self.assertEqual(r["metrics"]["ambulance_p90_min"], 9)
        self.assertEqual(r["diagnostics"]["dispatch_wait_mean_min"], 3.5)
        self.assertEqual(r["counts"]["calls_delivered"], 2)

    def test_evac_deadline_denominator_excludes_unobservable_late_starts(self):
        r = self.run_fixture([Request(4, "evac", 0), Request(10, "evac", 0)], horizon=65)
        self.assertEqual(r["counts"]["evac_requested"], 2)
        self.assertEqual(r["counts"]["evac_completed"], 2)
        self.assertEqual(r["counts"]["evac_eligible"], 1)
        self.assertEqual(r["counts"]["evac_on_time"], 1)
        self.assertEqual(r["metrics"]["evacuation_pct"], 100)
        self.assertEqual(r["diagnostics"]["evacuation_mean_min"], 3)

    def test_empty_demands_have_null_metrics(self):
        r = self.run_fixture([])
        for key in ("traffic_min", "evacuation_pct", "ambulance_p90_min"):
            self.assertIsNone(r["metrics"][key])
        self.assertEqual(r["metrics"]["hospital_access_pct"], 100)
        self.assertEqual(r["counts"]["entries"], 0)

    def test_closure_zero_is_identity_for_all_strategies(self):
        demands = [Request(60, "car", 0, 1), Request(61, "evac", 0),
                   Request(62, "call", 0, scene_min=2, handover_min=3)]
        base = self.run_fixture(demands, hours=0, capture=True)
        for name in POLICIES[1:]:
            self.assertEqual(self.run_fixture(demands, hours=0, policy=name, capture=True), base)

    def test_routing_uses_directional_wait_and_alternate_link(self):
        c = small_city()
        c["links"].append(road("alternate", "w", "s", 2, 1))
        net = Network(c)
        transit, rates, _ = road_state(net, 0, {0}, "baseline", True)
        queues = [deque() for _ in net.src]
        queues[0].extend([None] * 5)
        router = Router(net, transit, rates, queues)
        self.assertEqual(router.path(0, 1), (4, 3))
        self.assertEqual(router.path(1, 0), (1,))
        self.assertEqual(router.distance(0, 1), 3)
        self.assertEqual(router.distance(1, 0), 2)

    def test_one_way_applies_to_ordinary_ambulance_and_catchment_access(self):
        city = small_city()
        city["links"][0]["direction"] = "a_to_b"
        city["fleet"] = ["h"]
        tape = [Request(0, "car", 0, 1), Request(0, "car", 1, 0),
                Request(0, "call", 0, scene_min=1, handover_min=1)]
        result = self.run_fixture(tape, city=city)
        self.assertEqual(result["counts"]["traffic_completed"], 1)
        self.assertEqual(result["counts"]["calls_unanswered"], 1)
        self.assertEqual(result["metrics"]["hospital_access_pct"], 100)
        city["links"][0]["direction"] = "b_to_a"
        reverse = self.run_fixture(tape, city=city)
        self.assertEqual(reverse["counts"]["calls_answered"], 1)
        self.assertEqual(reverse["counts"]["calls_delivered"], 0)
        self.assertEqual(reverse["metrics"]["hospital_access_pct"], 0)

    def test_parallel_carriageways_and_serial_segments_share_one_closure(self):
        city = small_city()
        city["nodes"].append({"id": "mid", "kind": "junction", "population": 0, "bank": "east"})
        city["links"] = [road("entry", "w", "mid", kind="bridge", bridge_id="main", direction="a_to_b"),
                         road("exit", "mid", "h", kind="bridge", bridge_id="main", direction="a_to_b"),
                         road("return", "w", "h", kind="bridge", bridge_id="main", direction="b_to_a"),
                         road("other", "h", "s")]
        city["selectable_bridges"] = [{"id": "main", "name": "Main Bridge", "aliases": ["Bridge A"]}]
        requests = [Request(60, "car", 0, 1), Request(60, "car", 1, 0)]
        closed = self.run_fixture(requests, city=city, policy="closure", capture=True)
        base = self.run_fixture(requests, city=city)
        self.assertEqual(base["metrics"]["traffic_min"], 1.5)
        self.assertEqual(closed["metrics"]["traffic_min"], 61.5)
        for f in closed["frames"]:
            if 60 <= f["minute"] < 120:
                self.assertEqual(set(f["closed"]), {"entry", "exit", "return"})
                self.assertEqual(f["closed_bridges"], ["main"])
            else:
                self.assertFalse(f["closed_bridges"])

    def test_road_rain_rules_and_flood_supersedes_detour(self):
        c = small_city()
        c["links"][1].update(flood_threshold=50, detour=True)
        net = Network(c)
        dry, dry_cap, _ = road_state(net, 0, {0}, "baseline", True)
        wet, wet_cap, blocked = road_state(net, 55, {0}, "detour", True)
        self.assertGreater(wet[0], dry[0])
        self.assertEqual(wet_cap, [0, 0])
        self.assertEqual(blocked, [True, True])
        _, caps, _ = road_state(net, 35, {0}, "baseline", True)
        self.assertGreater(caps[0], 0)
        self.assertLess(caps[0], dry_cap[0])
        self.assertEqual(rain_at(120, 40), 40)

    def test_staging_moves_one_existing_unit_from_opposite_bank(self):
        c = small_city()
        c["fleet"] = ["w", "h", "h"]
        net = Network(c)
        baseline = Simulation(net, BASE, "detour", freeze_tape([]), 120, False)
        staged = Simulation(net, BASE, "staged", freeze_tape([]), 120, False)
        self.assertEqual([u.base for u in baseline.units], [0, 1, 1])
        self.assertEqual([u.base for u in staged.units], [0, 0, 1])

    def test_no_detour_gain_matches_full_closure_exactly(self):
        city = multi_link_city()
        city["detour_multiplier"] = 1
        config = {**BASE, "bridge": "nehru_bridge", "rain_mm_h": 65, "closure_hours": 6}
        tape = make_tape(city, config, 17)
        full = simulate(city, config, "closure", 17, capture=True, tape=tape)
        detour = simulate(city, config, "detour", 17, capture=True, tape=tape)
        self.assertEqual(full, detour)

    def test_city_contract_rejects_invalid_links_capacity_gain_and_bridge(self):
        for key, value in (("a", "nonexistent"), ("length_km", -1), ("capacity_vpm", math.nan),
                           ("flood_threshold", -2), ("exposure", 2), ("direction", "sideways")):
            with self.subTest(key=key):
                c = small_city()
                c["links"][0][key] = value
                with self.assertRaises(ValueError):
                    self.run_fixture([], city=c)
        for gain in (0, 3, math.nan):
            c = {**small_city(), "detour_multiplier": gain}
            with self.assertRaises(ValueError):
                self.run_fixture([], city=c)
        with self.assertRaises(ValueError):
            simulate(small_city(), {**BASE, "bridge": "access"}, "closure", 1)
        with self.assertRaises(ValueError):
            simulate(small_city(), {**BASE, "rain_mm_h": math.inf}, "baseline", 1)

    def test_same_seed_replays_and_changes_seed_variation(self):
        c = small_city()
        a = make_tape(c, BASE, 2)
        b = make_tape(c, BASE, 2)
        self.assertEqual(a, b)
        self.assertNotEqual(a.fingerprint, make_tape(c, BASE, 3).fingerprint)
        wet = make_tape(c, {**BASE, "rain_mm_h": 80}, 2)
        # Rain on its own must not modify the independent regular-trip demand process.
        self.assertEqual([r for r in a.requests if r.kind == "car"],
                         [r for r in wet.requests if r.kind == "car"])

    def test_default_conservation_and_observation_do_not_change_the_model(self):
        city = multi_link_city()
        config = {**BASE, "bridge": "nehru_bridge", "rain_mm_h": 65, "closure_hours": 6}
        tape = make_tape(city, config, 2026)
        for name in POLICIES:
            r = simulate(city, config, name, 2026, True, tape=tape)
            plain = simulate(city, config, name, 2026, False, tape=tape)
            self.assertEqual({**r, "frames": []}, plain)
            self.assertEqual(r["demand_hash"], tape.fingerprint)
            c = r["counts"]
            self.assertEqual(c["traffic_started"], c["traffic_unfinished"] + c["traffic_completed"])
            self.assertEqual(c["evac_requested"], c["evac_completed"] + c["evac_unfinished"])
            self.assertEqual(c["calls_total"], c["calls_unanswered"] + c["calls_answered"])
            self.assertLessEqual(c["calls_delivered"], c["calls_answered"])
            self.assertLessEqual(c["evac_on_time"], c["evac_eligible"])
            self.assertEqual(c["entries"], sum(sum(f["flows"]) for f in r["frames"]))
            self.assertEqual(len(r["frames"]), 97)
            for f in r["frames"]:
                self.assertEqual(len(f["flows"]), len(city["links"]))
                self.assertEqual(len(f["queues"]), len(city["links"]))
                self.assertTrue(all(0 <= v["progress"] <= 1 for v in f["vehicles"]))


if __name__ == "__main__":
    unittest.main()
