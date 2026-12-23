"""Check three Ahmedabad inputs on a running server. No saved outcomes required."""
import argparse
import time
from presentation_check import request


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=8000)
    parser.add_argument("--replications",type=int,default=1)
    args=parser.parse_args()
    api=f"http://127.0.0.1:{args.port}/api"
    health=request(api+"/health")
    print(health["build_id"],health["dataset_version"],flush=True)
    if health["version"]!="4.1":
        raise SystemExit("Wrong server version. Stop the old server first.")
    for road,direction,scale in [("ISKCON Flyover","northbound",1),
                                 ("Doctor Ambedkar Bridge","westbound",0.5),
                                 ("Nehru Bridge","westbound",1)]:
        question=f"Close {direction} {road} on 15 December 2026 from 5:30 PM to 6:30 PM."
        plan=request(api+"/plan",{"question":question})
        if plan["status"]!="resolved":
            raise SystemExit(f"Check selection for {road}")
        cfg=dict(plan["config"],traffic_provider="modeled",seed=2026,
                 demand_scale=scale,replications=args.replications,hospital_id=None)
        assert cfg["direction"]==direction and cfg["duration_min"]==60
        start=time.monotonic()
        r=request(api+"/runs",{"config":cfg})
        print(road,r["id"],r["cache_status"],round(time.monotonic()-start,2),"s",flush=True)
        assert r["subnetwork_audit"]["demand_source"]=="synthetic_ist"
        assert [s["id"] for s in r["strategies"]]==["baseline","closure","managed_diversion"]
        for s in r["strategies"]:
            for i,rep in enumerate(s["replicates"]):
                m=rep["metrics"]
                assert rep["demand_hash"]==r["strategies"][0]["replicates"][i]["demand_hash"]
                assert m["started_trips"]==sum(m[k] for k in ("completed_trips","unfinished_trips","unreachable_trips"))
            assert {f["phase"] for f in s["frames"]}=={"warmup","closure","recovery"}
            for f in s["frames"]:
                assert bool(f["closed_links"])==(s["id"]!="baseline" and f["phase"]=="closure")
            print(s["id"],{k:s["metrics"][k]["mean"] for k in ["started_trips","completion_pct","elapsed_per_start_min","peak_queued"]},flush=True)
    print("PASS. Functional checks only. No accuracy claim.")


if __name__=="__main__":
    main()
