"""Deterministic analytical checks on small road graphs. No external services."""
import unittest
from model.city_experiment import run_citywide_experiment, validate_citywide_config
from tests.test_city_engine import synthetic_ahmedabad_fixture


class EventTests(unittest.TestCase):
    def setUp(self):
        self.city = synthetic_ahmedabad_fixture()
        self.cfg = dict(closed_link_ids=["spur_link"], direction="both",
                        closure_date="2026-12-15", start_time_ist="17:30",
                        warmup_min=15,duration_min=15,recovery_min=30,seed=7,
                        od_origin_id="n_east",od_dest_id="n_spur",hospital_id="n_hosp")

    def simulate(self, rows=None, **kwargs):
        return run_citywide_experiment(dict(self.cfg,od_counts=rows,**kwargs),city=self.city)

    def test_short_segments_not_rounded(self):
        for l in self.city["links"]:
            if l["id"] in ("sg_nb_1","sg_nb_2"):
                l.update(speed_kph=60,length_km=0.1)
        r=self.simulate([[0,"n_south","n_north",1]])
        self.assertAlmostEqual(r["strategies"][0]["metrics"]["mean_trip_min"]["mean"],0.2)

    def test_no_path_then_reopen(self):
        rows=[[15,"n_east","n_spur",1]]
        b,s,_=self.simulate(rows)["strategies"]
        self.assertEqual(s["metrics"]["held_vehicle_minutes"]["mean"],15)
        self.assertEqual(s["metrics"]["completed_trips"]["mean"],1)
        self.assertAlmostEqual(s["paired"]["common_mean_min"]["mean"],15)
        self.assertFalse(s["probes"]["during_closure"]["od"]["reachable"])
        self.assertTrue(s["probes"]["after_reopen"]["od"]["reachable"])
        self.assertTrue(b["probes"]["during_closure"]["od"]["reachable"])

    def test_no_completion_is_not_zero(self):
        s=self.simulate([[59,"n_east","n_spur",5]])["strategies"][0]
        self.assertIsNone(s["metrics"]["common_mean_min"]["mean"])
        self.assertEqual(s["metrics"]["elapsed_per_start_min"]["mean"],1)
        self.assertEqual(s["metrics"]["unfinished_trips"]["mean"],5)

    def test_exact_horizon(self):
        for l in self.city["links"]:
            if l["id"]=="spur_link":
                l.update(speed_kph=30,length_km=0.5)
        s=self.simulate([[59,"n_east","n_spur",1]])["strategies"][0]
        self.assertEqual(s["metrics"]["completed_trips"]["mean"],1)

    def test_conservation_and_replay(self):
        rows=[[0,"n_east","n_spur",8],[15,"n_east","n_spur",30],[59,"n_spur","n_east",5]]
        r=self.simulate(rows)
        self.assertEqual(r['subnetwork_audit']['demand_source'],'user_supplied_unverified')
        for s in r["strategies"]:
            m=s['replicates'][0]['metrics']
            self.assertEqual(m['started_trips'],43)
            self.assertEqual(m['completed_trips']+m['unfinished_trips']+m['unreachable_trips'],43)
            for f in s['frames']:
                self.assertEqual(f['active_vehicles'],f['moving_total']+f['queued_total']+f['unreachable_held'])
                self.assertEqual(f['active_vehicles']+f['completed_total'],sum(n for t,_,_,n in rows if t<=f['minute']))
                self.assertLessEqual(f['spillback_held'],f['queued_total'])

    def test_hospital_and_od_are_read_only(self):
        a=self.simulate()
        b=self.simulate(od_origin_id="n_south",od_dest_id="n_north",hospital_id=None)
        for x,y in zip(a['strategies'],b['strategies']):
            self.assertEqual(x["replicates"],y["replicates"])

    def test_bad_inputs(self):
        row=[1,"n_east","n_spur",5]
        for rows in ([],[row,row],[[60,*row[1:]]],[[0,"n_east","xxx",2]],[[*row[:3],-1]],[[*row[:3],True]]):
            with self.assertRaises(ValueError):
                self.simulate(rows)
        for kw in (dict(duration_min=16.5),dict(hospital_id="n_south"),dict(od_origin_id="missing"),dict(seed=False),dict(traffic_provider="fake")):
            with self.assertRaises(ValueError):
                validate_citywide_config(dict(self.cfg,**kw),city=self.city)

    def test_change_inputs_changes_result(self):
        row=[4,"n_east","n_spur",8]
        dry=self.simulate([row])
        wet=self.simulate([row],rain_mm_h=65)
        self.assertNotEqual(dry['id'],wet['id'])
        self.assertGreater(wet['strategies'][0]['metrics']['mean_trip_min']['mean'],dry['strategies'][0]['metrics']['mean_trip_min']['mean'])
        self.assertNotEqual(self.simulate(seed=42)['strategies'][0]['replicates'][0]['demand_hash'],self.simulate()['strategies'][0]['replicates'][0]['demand_hash'])
