"""Select new road segments without looking at traffic outcomes; test route constraints on 2000."""
import json,random,time
from pathlib import Path
from check_roads import ROOT,load_city,CityGraph
from model.citygraph import resolve_direction_arcs,DirectionError
from collections import Counter
import math
def build():
    g=CityGraph(load_city())
    rng=random.Random(381964)
    target=ROOT/'docs/checks'
    old=json.loads((target/'inputs.json').read_text())
    seen={r['config']['closed_link_ids'][0] for r in old}
    ways={168264452,167189382,326969598}
    for i in seen:ways.update(g.links[g.link_index[i]]['osm_way_ids'])
    pool=[i for i,l in enumerate(g.links) if l.get('in_amc') and l['id'] not in seen and not ways.intersection(l.get('osm_way_ids',[])) and not any(x in l['name'].lower() for x in ('nehru','iskcon','ambedkar'))]
    sample=rng.sample(pool,2000)
    plan=[]
    for i in sample[:32]:
        l=g.links[i]
        o,d=(l['b'],l['a']) if l['direction']=='b_to_a' else (l['a'],l['b'])
        plan.append(dict(sample='holdout',area=l['name'],config=dict(closure_date='2026-12-16',start_time_ist=rng.choice(['08:10','16:20','23:30']),closed_link_ids=[l['id']],direction=rng.choice(['both',l['direction']]),od_origin_id=o,od_dest_id=d,seed=rng.randrange(1000000),duration_min=rng.choice([30,60,120]),warmup_min=20,recovery_min=45,demand_scale=1,traffic_provider='modeled',rain_mm_h=rng.choice([0,25]))))
    (target/'fresh.json').write_text(json.dumps(plan,indent=1))
    results=Counter()
    costs=g.arc_dry_min[:]
    start=time.perf_counter()
    for i,l in enumerate(g.links):
        arcs,_=resolve_direction_arcs([i],'both',g.links,g.node_by_id)
        assert arcs==[k for k in [2*i,2*i+1] if g.arc_active[k]]
        results['mapped']+=1
        if len(arcs)==1:
            try: resolve_direction_arcs([i],'a_to_b' if arcs[0]%2 else 'b_to_a',g.links,g.node_by_id)
            except DirectionError:results['reverse_rejected']+=1
            else:raise AssertionError(i)
    for i in sample:
        a=2*i+int(not g.arc_active[2*i])
        u,v=g.arc_src[a],g.arc_dst[a]
        t,path=g.astar_path(u,v,costs)
        assert math.isfinite(t)
        costs[a]=math.inf
        t,path=g.astar_path(u,v,costs)
        costs[a]=g.arc_dry_min[a]
        assert a not in path
        for k in path:
            assert g.arc_active[k] and g.arc_src[k]==u
            u=g.arc_dst[k]
        if math.isfinite(t):
            assert u==v
            results['endpoint_reachable']+=1
        else:results['no_endpoint_path']+=1
    print(dict(results),round(time.perf_counter()-start,2))
if __name__=='__main__':build()
