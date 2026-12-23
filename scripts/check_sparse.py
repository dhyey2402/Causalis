"""Retest every zero-use comparison with two additional seeds. Run after both main files."""
import json,os,gc,sys
from multiprocessing import get_context
import check_roads as check
from model.city_experiment import run_citywide_experiment
def evaluate(p):
    cfg=dict(p['config'],replications=3)
    r=run_citywide_experiment(cfg,city=check.city,graph=check.g,capture_frames=False)
    e=r['exposure']
    b,c,m=r['strategies']
    assert e['users_by_seed'][0]==0
    assert e['status'] in ('partial','none')
    for i,n in enumerate(e['users_by_seed']):
        x,y,z=[s['replicates'][i] for s in (b,c,m)]
        assert x['demand_hash']==y['demand_hash']==z['demand_hash']
        if n==0:assert y['metrics']==z['metrics']
    return dict(link=cfg['closed_link_ids'][0],sample=p['sample'],users=e['users_by_seed'],dry_pairs=e['dry_crossing_pairs'],
                outcome=e['status'],run_id=r['id'],model=r['provenance']['model_sha256'])
if __name__=='__main__':
    assert __debug__
    root=check.ROOT/'docs/checks'
    inputs=json.loads((root/'inputs.json').read_text())+json.loads((root/'fresh.json').read_text())
    old=[r for path in (sys.argv[1:] or [root/'replay.jsonl',root/'new.jsonl']) for r in map(json.loads,open(path,encoding='utf8'))]
    assert len(old)==128
    zero={r['link'] for r in old if r['users']==0}
    rows=[p for p in inputs if p['config']['closed_link_ids'][0] in zero]
    fork=os.name=='posix'
    if fork:
        check.setup()
        gc.collect()
        gc.freeze()
    with get_context('fork' if fork else 'spawn').Pool(int(os.getenv('WORKERS','1')),initializer=None if fork else check.setup) as pool:
        for r in pool.imap_unordered(evaluate,rows): print(json.dumps(r),flush=True)
