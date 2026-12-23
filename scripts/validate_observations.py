"""Compare independently timed journeys to exported route probes, never to fleet means."""
import argparse
import csv
from datetime import datetime, timedelta
import json
import math
from pathlib import Path


def compare(report, observations):
    if report["version"] not in ("4.0","4.1"):
        raise ValueError("Export the run again with build 2.4.")
    strategies={s["id"]:s for s in report["strategies"]}
    cfg=report["config"]
    start=datetime.fromisoformat(cfg["closure_date"]+"T"+cfg["start_time_ist"])-timedelta(minutes=cfg["warmup_min"])
    errors=[]
    seen=set()
    for i,row in enumerate(observations,2):
        key=(row["policy"],row["phase"],row["kind"])
        policy,phase,kind=key
        if key in seen or kind not in ("od","hospital"):
            raise ValueError(f"Duplicate or invalid probe on line {i}")
        seen.add(key)
        sample=strategies[policy]["probes"][phase]
        probe=sample[kind]
        dst=probe.get("hospital_id") if kind=="hospital" else report["od_endpoints"]["destination"]["id"]
        when=start+timedelta(minutes=sample["minute"])
        if (row["time_ist"]!=when.strftime("%Y-%m-%d %H:%M") or row["origin"]!=report["od_endpoints"]["origin"]["id"]
            or row["destination"]!=dst or not probe["reachable"]):
            raise ValueError(f"Time, endpoints or reachability mismatch on line {i}")
        observed=float(row["observed_minutes"])
        if not math.isfinite(observed) or observed<=0:
            raise ValueError(f"Invalid observation on line {i}")
        errors.append(probe["travel_min"]-observed)
    if not errors:
        raise ValueError("No observations")
    return {"run":report["id"],"matched":len(errors),"mae_min":sum(map(abs,errors))/len(errors),
            "bias_min":sum(errors)/len(errors),"signed_errors_min":errors,
            "scope":"First replica point probes only. No inference of citywide accuracy."}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("report",type=Path)
    p.add_argument("observations",type=Path)
    args=p.parse_args()
    with args.observations.open(encoding="utf-8-sig",newline="") as f:
        print(json.dumps(compare(json.loads(args.report.read_text(encoding="utf8")),csv.DictReader(f)),indent=2))
