"""Smoke-test the running 2.4 dashboard, static map files, traffic replay and cache."""
import argparse
from datetime import datetime
import hashlib,json,time
from pathlib import Path
from urllib.request import urlopen
from presentation_check import request

def verify(port,road,seed):
    url=f"http://127.0.0.1:{port}/"
    def get(path):
        with urlopen(url+path,timeout=90) as f:
            return f.read()
    assert b'causalis' in get('').lower()
    health=request(url+'api/health')
    assert health['version']=='4.1' and health['build_id'].endswith('2.4.0')
    print(health['build_id'],health['graph'],flush=True)
    files=json.loads(get('runtime/manifest.json'))['files']
    assert any(f['path']=='model/neighbourhood.py' for f in files)
    for f in files:
        assert get(f['url'])==(Path(__file__).resolve().parents[1]/f['path']).read_bytes()
    data=json.loads(get('data/city.json'))
    assert len(data['links'])==89979
    current=next(l for l in data['links'] if l['id']==road)
    o,d=(current['b'],current['a']) if current['direction']=='b_to_a' else (current['a'],current['b'])
    cfg=dict(closed_link_ids=[road],od_origin_id=o,od_dest_id=d,closure_date="2026-12-16",start_time_ist="17:30",
             duration_min=120,seed=seed,traffic_provider="modeled",direction="both",warmup_min=20,recovery_min=45)
    first=request(url+'api/runs',{'config':cfg})
    repeat=request(url+'api/runs',{'config':cfg})
    assert repeat['id']==first['id'] and repeat['cache_status']=='exact_cache_hit'
    assert first['exposure']==repeat['exposure']
    assert len(first['strategies'])==3
    assert first['traffic_evidence']['data_classification']!='observed_live'
    for s in first['strategies']:
        for frame in s['frames']:
            assert (road in frame['closed_links'])==(frame['phase']=='closure' and s['id']!='baseline')
    other=request(url+'api/runs',{'config':dict(cfg,duration_min=75)})
    assert other['id']!=first['id']
    print(current['name'],road)
    for r in [first,repeat,other]:
        print(r['id'],r['cache_status'],r['config']['duration_min'],'min',r['exposure']['users_by_seed'],r['exposure']['message'])
    print('PASS. Local software check only.')
    return first

if __name__=='__main__':
    assert __debug__
    p=argparse.ArgumentParser()
    p.add_argument('--port',type=int,default=8000)
    p.add_argument('--link',default='e_27001_4488303676_9824769419')
    p.add_argument('--seed',type=int,default=24173)
    a=p.parse_args()
    verify(a.port,a.link,a.seed)
