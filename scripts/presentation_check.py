"""Check server traffic for one selected link, or replay a two-hour modeled closure."""
import argparse
import json
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

LINK = "e_4150_778609226_11953262413"


def request(url, data=None):
    payload = json.dumps(data).encode() if data is not None else None
    req = Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=600) as resp:
        return json.load(resp)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--link", default=LINK)
    p.add_argument("--live", action="store_true", help="Query traffic now; exit 2 unless the target has usable fresh speed.")
    args = p.parse_args()
    base = f"http://127.0.0.1:{args.port}/api"
    city = request(base + "/city")
    links = {l["id"]: l for l in city["links"]}
    if args.link not in links:
        p.error("Unknown Ahmedabad link ID")
    road = links[args.link]
    if args.live:
        snap = request(base + "/traffic/status?" + urlencode({"link_ids": args.link, "target_only": "true"}))["traffic"]
        rows = [r for r in snap["matched_links"].values() if r["link_id"] == args.link]
        result = {k: snap.get(k) for k in ("status", "provider", "message", "queried_at_ist", "age_seconds", "coverage")}
        result.update(target=road["name"], target_readings=rows)
        print(json.dumps(result, indent=2))
        return 0 if snap["status"] == "live" and any(r["observed_speed_kph"] > 0 and not r["provider_road_closure"] for r in rows) else 2
    cfg = dict(closed_link_ids=[args.link], direction=road.get("direction", "both"), closure_date="2026-12-11",
               start_time_ist="17:30", duration_min=120, warmup_min=15, recovery_min=30,
               rain_mm_h=0, seed=2026, replications=1, demand_scale=1,
               od_origin_id=road["a"], od_dest_id=road["b"], traffic_provider="modeled")
    start = time.monotonic()
    report = request(base + "/runs", {"config": cfg})
    summary = dict(scenario=cfg, road=road["name"], run_id=report["id"], cache=report["cache_status"],
                   request_seconds=round(time.monotonic()-start, 2), area=report["subnetwork_audit"],
                   evidence=report["traffic_evidence"]["data_classification"], strategies=[])
    for strategy in report["strategies"]:
        probe = strategy["probes"]["during_closure"]["od"]
        ids = probe["link_ids"]
        names = [links[i]["name"] for i in ids]
        roads = [n for i,n in enumerate(names) if not i or n != names[i-1]]
        summary["strategies"].append(dict(policy=strategy["id"], reachable=probe["reachable"],
                                          travel_min=probe["travel_min"], delta_min=probe["delta_min"],
                                          roads=roads, link_ids=ids))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
