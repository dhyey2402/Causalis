import unittest
from model.city_experiment import run_citywide_experiment
from model.citygraph import CityGraph
from model.neighbourhood import paths,opportunities
from tests.test_city_engine import synthetic_ahmedabad_fixture

class DynamicDemand(unittest.TestCase):
    def setUp(self):
        self.city=synthetic_ahmedabad_fixture()
        self.graph=CityGraph(self.city)
        self.cfg=dict(closure_date="2026-12-13",start_time_ist="17:30",duration_min=30,
            warmup_min=15,recovery_min=30,seed=25,direction="both",closed_link_ids=["spur_link"],
            od_origin_id="n_east",od_dest_id="n_spur")
    def run_case(self,**changes):
        return run_citywide_experiment({**self.cfg,**changes},city=self.city,graph=self.graph)

    def test_read_only_probe_can_disconnect_without_any_baseline_user(self):
        r=self.run_case(od_counts=[[16,"n_south","n_north",18]])
        self.assertEqual(r['exposure']['status'],'none')
        self.assertEqual(r['exposure']['dry_crossing_pairs'],0)
        self.assertIn('undetermined',r['exposure']['message'])
        b,c,m=r['strategies']
        self.assertTrue(b['probes']['during_closure']['od']['reachable'])
        self.assertFalse(c['probes']['during_closure']['od']['reachable'])
        self.assertEqual(b['metrics'],c['metrics'])
        self.assertEqual(c['metrics'],m['metrics'])
    def test_zero_exposure_with_candidate(self):
        r=self.run_case(od_counts=[[0,'n_east','n_spur',1],[45,'n_east','n_spur',1]])
        self.assertEqual(r['exposure']['users_by_seed'],[0])
        self.assertEqual(r['exposure']['dry_crossing_pairs'],1)
    def test_direction_and_window(self):
        r=self.run_case(direction='a_to_b',replications=2,od_counts=[
            [15,'n_east','n_spur',2],[17,'n_spur','n_east',4],[45,'n_east','n_spur',1]])
        self.assertEqual(r['exposure']['users_by_seed'],[2,2])
        self.assertEqual(r['exposure']['per_direction'][0]['entries_by_seed'],[2,2])
        self.assertEqual(r['exposure']['guided_trials'],0)
        self.assertEqual(r['strategies'][1]['metrics'],r['strategies'][2]['metrics'])
    def test_unique_across_two_links(self):
        r=self.run_case(closed_link_ids=['sg_nb_1','sg_nb_2'],od_counts=[[16,'n_south','n_north',2]])
        self.assertEqual(r['exposure']['users_by_seed'],[2])
        self.assertEqual([e['entries_by_seed'] for e in r['exposure']['per_direction']],[[2],[2]])
    def test_disabled_management(self):
        r=self.run_case(closed_link_ids=['sg_nb_1'],managed_compliance=0,managed_signal_shift=0,
                        od_counts=[[18,'n_south','n_north',5]])
        self.assertEqual(r['exposure']['guided_trials'],0)
        self.assertEqual(r['strategies'][1]['metrics'],r['strategies'][2]['metrics'])
    def test_shared_clock_unused_closure_and_congestion(self):
        for link in self.city['links']:
            if link['id']=='sg_nb_1':link['capacity_vpm']=0.5
        self.graph=CityGraph(self.city)
        r=self.run_case(od_counts=[[0,'n_south','n_north',80],[15,'n_south','n_north',30]])
        b,c,m=r['strategies']
        self.assertEqual(r['exposure']['users_by_seed'],[0])
        self.assertEqual(b['queue_series'],c['queue_series'])
        self.assertEqual(b['metrics'],m['metrics'])
        self.assertEqual(b['metrics'],c['metrics'])
    def test_grid_routing_matches_open_graph(self):
        g=self.graph
        for root in range(g.num_nodes):
            for reverse in (True,False):
                for node,cost,path in paths(g,root,range(g.num_nodes),reverse):
                    origin,dest=(node,root) if reverse else (root,node)
                    self.assertAlmostEqual(cost,g.astar_path(origin,dest)[0])
                    self.assertEqual(g.arc_src[path[0]],origin)
                    self.assertEqual(g.arc_dst[path[-1]],dest)
    def test_local_trips_without_zones_or_probes_controlling_selection(self):
        groups=list(opportunities(self.graph,set(range(self.graph.num_nodes))))
        self.assertTrue(groups)
        self.assertEqual({v for _,v,_ in groups},{True,False})
        a=self.run_case()
        b=self.run_case(hospital_id="n_hosp",od_origin_id="n_mid",od_dest_id="n_west")
        self.assertEqual(a["exposure"],b["exposure"])
        self.assertGreater(a['subnetwork_audit']['local_trip_pairs'],0)
        self.assertEqual(a["strategies"][0]["replicates"],b["strategies"][0]["replicates"])
    def test_weight_changes_and_no_leaks(self):
        base=self.run_case()
        weights=[[n['id'],0.,0.] for n in self.city["nodes"]]
        after=self.run_case(activity_weights=weights)
        self.assertEqual(after['subnetwork_audit']['local_trip_pairs'],0)
        self.assertNotEqual(base['id'],after['id'])
        self.assertEqual(base['strategies'][0]['replicates'],self.run_case()['strategies'][0]['replicates'])
    def test_bad_weight_data(self):
        for rows in [[["n_mid",True,1]], [["unknown",1,1]], [["n_east",-1,2]],
                     [["n_mid",float("nan"),2]], [["n_mid",1,1]]*2, []]:
            with self.assertRaises(ValueError): self.run_case(activity_weights=rows)
        with self.assertRaises(ValueError):
            self.run_case(activity_weights=[["n_mid",1,1]],od_counts=[[15,'n_east','n_spur',1]])
