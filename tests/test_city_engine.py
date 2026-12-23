"""Synthetic citywide-engine unit tests covering grade separation, turn restrictions, direction checks, and spillback."""
from __future__ import annotations

from datetime import datetime
import unittest

from api.traffic import IST
from model.city_engine import prepare_citywide_scenario
from model.city_experiment import run_citywide_experiment
from model.city_plan import parse_citywide_question
from model.citygraph import CityGraph, DirectionError


def synthetic_ahmedabad_fixture() -> dict:
    """Small fixture with grade-separated flyover, prohibited turn, dual carriageway, and disconnected spur."""
    nodes = [
        {"id": "n_south", "name": "SG South", "kind": "district", "lon": 72.500, "lat": 23.010, "x": 100, "y": 400, "in_amc": True, "population_weight": 100},
        {"id": "n_mid", "name": "Pakwan Junction", "kind": "junction", "lon": 72.500, "lat": 23.020, "x": 100, "y": 300, "in_amc": True, "population_weight": 50},
        {"id": "n_north", "name": "SG North", "kind": "district", "lon": 72.500, "lat": 23.030, "x": 100, "y": 200, "in_amc": True, "population_weight": 100},
        {"id": "n_west", "name": "Bopal West", "kind": "district", "lon": 72.490, "lat": 23.020, "x": 50, "y": 300, "in_amc": True, "population_weight": 80},
        {"id": "n_east", "name": "Vastrapur East", "kind": "district", "lon": 72.510, "lat": 23.020, "x": 150, "y": 300, "in_amc": True, "population_weight": 90},
        {"id": "n_spur", "name": "Isolated Cul-de-Sac", "kind": "district", "lon": 72.518, "lat": 23.020, "x": 190, "y": 300, "in_amc": True, "population_weight": 20},
        {"id": "n_hosp", "name": "Mapped Hospital", "kind": "hospital", "lon": 72.510, "lat": 23.030, "x": 150, "y": 200, "in_amc": True, "population_weight": 0},
        # Crossing flyover at (72.505, 23.025) that crosses over an underpass without sharing a node
        {"id": "fly_w", "name": "Flyover West", "kind": "junction", "lon": 72.502, "lat": 23.025, "x": 110, "y": 250, "in_amc": True, "population_weight": 10},
        {"id": "fly_e", "name": "Flyover East", "kind": "junction", "lon": 72.508, "lat": 23.025, "x": 140, "y": 250, "in_amc": True, "population_weight": 10},
        {"id": "und_s", "name": "Underpass South", "kind": "junction", "lon": 72.505, "lat": 23.022, "x": 125, "y": 280, "in_amc": True, "population_weight": 10},
        {"id": "und_n", "name": "Underpass North", "kind": "junction", "lon": 72.505, "lat": 23.028, "x": 125, "y": 220, "in_amc": True, "population_weight": 10},
    ]
    links = [
        # Dual carriageway SG Highway NB (oneway a_to_b) and SB (separate carriageway a_to_b going south)
        {"id": "sg_nb_1", "name": "SG Highway", "a": "n_south", "b": "n_mid", "direction": "a_to_b", "highway": "trunk", "kind": "road", "lanes": 3, "length_km": 1.11, "speed_kph": 55, "capacity_vpm": 36, "exposure": 0.2},
        {"id": "sg_nb_2", "name": "SG Highway", "a": "n_mid", "b": "n_north", "direction": "a_to_b", "highway": "trunk", "kind": "road", "lanes": 3, "length_km": 1.11, "speed_kph": 55, "capacity_vpm": 36, "exposure": 0.2},
        {"id": "sg_sb_2", "name": "SG Highway", "a": "n_north", "b": "n_mid", "direction": "a_to_b", "highway": "trunk", "kind": "road", "lanes": 3, "length_km": 1.11, "speed_kph": 55, "capacity_vpm": 36, "exposure": 0.2},
        {"id": "sg_sb_1", "name": "SG Highway", "a": "n_mid", "b": "n_south", "direction": "a_to_b", "highway": "trunk", "kind": "road", "lanes": 3, "length_km": 1.11, "speed_kph": 55, "capacity_vpm": 36, "exposure": 0.2},
        # East-west arterial & bypass
        {"id": "ew_w", "name": "Sindhu Bhavan Road", "a": "n_west", "b": "n_mid", "direction": "both", "highway": "primary", "kind": "road", "lanes": 2, "length_km": 1.02, "speed_kph": 40, "capacity_vpm": 20, "exposure": 0.3},
        {"id": "ew_e", "name": "Judges Bungalow Road", "a": "n_mid", "b": "n_east", "direction": "both", "highway": "primary", "kind": "road", "lanes": 2, "length_km": 1.02, "speed_kph": 40, "capacity_vpm": 20, "exposure": 0.3},
        {"id": "bypass_e", "name": "132 Feet Ring Road", "a": "n_east", "b": "n_hosp", "direction": "both", "highway": "primary", "kind": "road", "lanes": 2, "length_km": 1.11, "speed_kph": 40, "capacity_vpm": 22, "exposure": 0.3},
        {"id": "bypass_s", "name": "Bypass South", "a": "n_south", "b": "n_east", "direction": "both", "highway": "secondary", "kind": "road", "lanes": 2, "length_km": 1.5, "speed_kph": 34, "capacity_vpm": 16, "exposure": 0.3},
        {"id": "top_link", "name": "Thaltej Cross Road", "a": "n_north", "b": "n_hosp", "direction": "both", "highway": "secondary", "kind": "road", "lanes": 2, "length_km": 1.02, "speed_kph": 34, "capacity_vpm": 16, "exposure": 0.3},
        # Flyover (layer=1) crossing over Underpass (layer=-1) with NO shared node!
        {"id": "flyover", "name": "Thaltej Flyover", "a": "fly_w", "b": "fly_e", "direction": "both", "highway": "primary", "kind": "flyover", "layer": 1, "bridge": True, "lanes": 2, "length_km": 0.65, "speed_kph": 45, "capacity_vpm": 22, "exposure": 0.2},
        {"id": "underpass", "name": "SG Underpass", "a": "und_s", "b": "und_n", "direction": "both", "highway": "secondary", "kind": "underpass", "layer": -1, "tunnel": True, "lanes": 2, "length_km": 0.65, "speed_kph": 36, "capacity_vpm": 18, "exposure": 0.4},
        {"id": "fly_conn", "name": "Flyover Approach", "a": "n_mid", "b": "fly_w", "direction": "a_to_b", "highway": "secondary", "kind": "road", "lanes": 2, "length_km": 0.55, "speed_kph": 34, "capacity_vpm": 16, "exposure": 0.3},
        {"id": "fly_e_conn", "name": "Flyover East Link", "a": "fly_e", "b": "n_east", "direction": "both", "highway": "secondary", "kind": "road", "lanes": 2, "length_km": 0.55, "speed_kph": 34, "capacity_vpm": 16, "exposure": 0.3},
        {"id": "und_s_conn", "name": "Underpass South Approach", "a": "n_east", "b": "und_s", "direction": "both", "highway": "tertiary", "kind": "road", "lanes": 1, "length_km": 0.55, "speed_kph": 28, "capacity_vpm": 10, "exposure": 0.3},
        {"id": "und_n_conn", "name": "Underpass North Approach", "a": "und_n", "b": "n_hosp", "direction": "both", "highway": "tertiary", "kind": "road", "lanes": 1, "length_km": 0.55, "speed_kph": 28, "capacity_vpm": 10, "exposure": 0.3},
        # Single access bridge/spur to n_spur so closing it disconnects n_spur
        {"id": "spur_link", "name": "Spur Access Road", "a": "n_east", "b": "n_spur", "direction": "both", "highway": "residential", "kind": "road", "lanes": 1, "length_km": 0.8, "speed_kph": 20, "capacity_vpm": 5, "exposure": 0.4},
    ]
    turn_restrictions = [
        # No right/left turn from ew_w directly onto sg_nb_2 at Pakwan (n_mid)
        {"via_node": "n_mid", "from_link": "ew_w", "to_link": "sg_nb_2", "kind": "no_left_turn", "osm_relation": 99001},
    ]
    zones = [
        {"id": "z_s", "name": "SG South", "node_id": "n_south", "weight": 100},
        {"id": "z_n", "name": "SG North", "node_id": "n_north", "weight": 100},
        {"id": "z_w", "name": "Bopal West", "node_id": "n_west", "weight": 80},
        {"id": "z_e", "name": "Vastrapur East", "node_id": "n_east", "weight": 90},
        {"id": "z_spur", "name": "Spur", "node_id": "n_spur", "weight": 20},
    ]
    hospitals = [{"id": "h1", "name": "Mapped Hospital", "node_id": "n_hosp"}]
    return {
        "id": "ahmedabad_fixture",
        "name": "Ahmedabad",
        "dataset_version": "fixture-test",
        "nodes": nodes,
        "links": links,
        "turn_restrictions": turn_restrictions,
        "zones": zones,
        "hospitals": hospitals,
        "provenance": {"map_source": "Fixture", "map_date": "2026-11-28T00:00:00Z"},
    }


class CityEngineTests(unittest.TestCase):
    def test_grade_separated_flyover_and_underpass_do_not_create_false_turn(self):
        city = synthetic_ahmedabad_fixture()
        g = CityGraph(city)
        # Path from fly_w to und_n cannot jump mid-air at crossing; must go around via n_east -> und_s -> und_n
        cost, arcs = g.astar_path(g.node_index["fly_w"], g.node_index["und_n"])
        link_ids = [g.links[a // 2]["id"] for a in arcs]
        self.assertIn("flyover", link_ids)
        self.assertIn("fly_e_conn", link_ids)
        self.assertIn("und_s_conn", link_ids)
        self.assertIn("underpass", link_ids)

    def test_prohibited_turn_restriction_is_enforced_by_router(self):
        city = synthetic_ahmedabad_fixture()
        g = CityGraph(city)
        # From n_west -> n_north: ew_w -> sg_nb_2 is forbidden at n_mid!
        cost, arcs = g.astar_path(g.node_index["n_west"], g.node_index["n_north"])
        link_ids = [g.links[a // 2]["id"] for a in arcs]
        self.assertNotEqual(link_ids[:2], ["ew_w", "sg_nb_2"])
        self.assertGreater(len(link_ids), 2)
        self.assertGreater(cost, 2.5)

    def test_invalid_direction_on_oneway_carriageway_raises_with_valid_choices(self):
        city = synthetic_ahmedabad_fixture()
        with self.assertRaises(DirectionError) as ctx:
            run_citywide_experiment({
                "closed_link_ids": ["sg_nb_1"],
                "direction": "southbound",
                "closure_date": "2026-11-30",
                "start_time_ist": "17:30",
                "duration_min": 60,
                "replications": 1,
            }, city=city)
        self.assertIn("northbound", ctx.exception.valid_choices)

    def test_one_direction_closure_leaves_opposite_carriageway_and_handles_disconnect(self):
        city = synthetic_ahmedabad_fixture()
        # Close SG Highway northbound only -> southbound sg_sb_2 -> sg_sb_1 stays open
        rep = run_citywide_experiment({
            "closed_link_ids": ["sg_nb_1", "sg_nb_2"],
            "direction": "northbound",
            "closure_date": "2026-11-30",
            "start_time_ist": "17:30",
            "duration_min": 60,
            "warmup_min": 20,
            "recovery_min": 40,
            "od_origin_id": "n_south",
            "od_dest_id": "n_north",
            "replications": 1,
        }, city=city)
        closure_strat = next(s for s in rep["strategies"] if s["id"] == "closure")
        before_od = closure_strat["probes"]["before_closure"]["od"]
        during_od = closure_strat["probes"]["during_closure"]["od"]
        after_od = closure_strat["probes"]["after_reopen"]["od"]
        self.assertTrue(before_od["reachable"])
        self.assertIn("sg_nb_1", before_od["link_ids"])
        self.assertTrue(during_od["reachable"])
        self.assertNotIn("sg_nb_1", during_od["link_ids"])
        self.assertGreater(during_od["travel_min"], before_od["travel_min"])
        self.assertIn("sg_nb_1", after_od["link_ids"])

        # Disconnecting spur_link makes n_east -> n_spur unreachable (NOT 0 min)
        disc = run_citywide_experiment({
            "closed_link_ids": ["spur_link"],
            "direction": "both",
            "closure_date": "2026-11-30",
            "start_time_ist": "17:30",
            "duration_min": 60,
            "warmup_min": 15,
            "recovery_min": 30,
            "od_origin_id": "n_east",
            "od_dest_id": "n_spur",
            "replications": 1,
        }, city=city)
        c_disc = next(s for s in disc["strategies"] if s["id"] == "closure")
        self.assertFalse(c_disc["probes"]["during_closure"]["od"]["reachable"])
        self.assertIsNone(c_disc["probes"]["during_closure"]["od"]["travel_min"])

    def test_reproducibility_and_natural_language_ist_resolution(self):
        city = synthetic_ahmedabad_fixture()
        now = datetime(2026, 11, 28, 14, 0, tzinfo=IST)  # Saturday
        parsed = parse_citywide_question(
            "What if we close the northbound carriageway of SG Highway between these two junctions next Monday from 5:30 PM to 7:30 PM?",
            city=city,
            selection_context={"from_node_id": "n_south", "to_node_id": "n_north"},
            now_ist=now,
        )
        self.assertEqual(parsed["status"], "resolved")
        self.assertEqual(parsed["config"]["closure_date"], "2026-11-30")
        self.assertEqual(parsed["config"]["start_time_ist"], "17:30")
        self.assertEqual(parsed["config"]["duration_min"], 120)
        self.assertEqual(parsed["config"]["direction"], "northbound")

        r1 = run_citywide_experiment(parsed["config"], city=city)
        r2 = run_citywide_experiment(parsed["config"], city=city)
        self.assertEqual(r1["id"], r2["id"])
        self.assertEqual(r1["strategies"][1]["metrics"], r2["strategies"][1]["metrics"])


if __name__ == "__main__":
    unittest.main()
