"""Fresh Python engine comparisons. No web service, database, or traffic credentials."""
import json,random,sys,os,time,traceback,gc
from multiprocessing import get_context
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from model.city_experiment import run_citywide_experiment
from model.citygraph import CityGraph,load_city
from model.city_engine import _baseline_zone_skims

def setup():
    global city,g
    city=load_city()
    g=CityGraph(city)
    _baseline_zone_skims(g,[g.node_index[z['node_id']] for z in city['zones']])

def run(p):
    t=time.monotonic()
    cfg=p['config']
    lid=cfg['closed_link_ids'][0]
    try:
        r=run_citywide_experiment(cfg,city=city,graph=g)
        b,c,m=r['strategies']
        exp=r['exposure']
        users=exp['users_by_seed'][0]
        for s in (b,c,m):
            rep=s['replicates'][0]
            assert rep['demand_hash']==b['replicates'][0]['demand_hash']
            met=rep['metrics']
            assert met['completed_trips']+met['unfinished_trips']+met['unreachable_trips']==met['started_trips']
            for frame in s['frames']:
                assert (lid in frame['closed_links'])==(s is not b and frame['phase']=='closure')
                assert frame['active_vehicles']==frame['queued_total']+frame['moving_total']+frame['unreachable_held']
        if not exp['guided_trials']: assert c['metrics']==m['metrics']
        if users==0: assert exp['status']=='none'
        return dict(link=lid,dry_pairs=exp['dry_crossing_pairs'],road=g.links[g.link_index[lid]]['name'],sample=p['sample'],area=p['area'],
            users=users, starts=exp['starts_by_seed'][0],message=exp['status'],managed=exp['guided_trials'],
            equal=b['metrics']==c['metrics'],paired=[s['metrics']['elapsed_per_start_min']['mean'] for s in (b,c,m)],
            pairs=r['subnetwork_audit']['local_trip_pairs'],links=r['subnetwork_audit']['subnetwork_links'],
            run_id=r['id'],model=r['provenance']['model_sha256'],seconds=round(time.monotonic()-t,3))
    except Exception:
        return dict(link=lid,error=traceback.format_exc())
if __name__=='__main__':
    assert __debug__
    rows=json.loads((ROOT/'docs/checks'/('fresh.json' if '--fresh' in sys.argv else 'inputs.json')).read_text())
    fork=os.name=='posix'
    if fork:
        setup()
        gc.collect()
        gc.freeze()
    with get_context('fork' if fork else 'spawn').Pool(int(os.getenv('WORKERS','1')),initializer=None if fork else setup) as pool:
        for r in pool.imap_unordered(run,rows):
            print(json.dumps(r),flush=True)
