"""Generate paired Ahmedabad demonstration archives, seed evidence and sensitivity results."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
import json

from model.experiment import BASE, METRICS, load_city, run_experiment, validate_config
from model.plan import assess

EVIDENCE = BASE / "evidence"
PRESETS = [
    ("nehru-bridge", "Nehru Bridge · six-hour closure",
     "What if we close Nehru Bridge in Ahmedabad for six hours during heavy rainfall? How will traffic, ambulance response times, hospital access, and flood evacuation be affected?", {}),
    ("gandhi-bridge", "Gandhi Bridge · shorter closure",
     "Close Gandhi Bridge for three hours with peak rainfall of 40 mm/h.",
     {"bridge": "gandhi_bridge", "closure_hours": 3, "rain_mm_h": 40}),
    ("sardar-bridge", "Sardar Bridge · demand surge",
     "Close Sardar Bridge for four hours with peak rainfall of 90 mm/h and demand at 1.25x.",
     {"bridge": "sardar_bridge", "closure_hours": 4, "rain_mm_h": 90, "demand_scale": 1.25}),
]


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def archive_case(preset):
    key, label, question, overrides = preset
    config = validate_config(overrides)
    report = run_experiment(config)
    report["question"] = question
    report["agents"] = assess(report, question, use_llm=False)
    save(EVIDENCE / "runs" / f"{key}.json", report)
    rows = [{"scenario":key, "experiment_id":report["id"], "policy":s["id"], "seed":row["seed"],
             "demand_sha256":row["demand_hash"], **row["metrics"], **row["counts"], **row["diagnostics"]}
            for s in report["strategies"] for row in s["replicates"]]
    print(key, report["id"], report["recommendation"]["strategy"], flush=True)
    item = {"id":key, "label":label, "question":question, "config":config, "file":f"/data/runs/{key}.json"}
    return item, rows


def archives(mapper=map):
    index, rows = [], []
    for item, case_rows in mapper(archive_case, PRESETS):
        index.append(item)
        rows.extend(case_rows)
    save(EVIDENCE / "index.json", {"presets":index})
    with (EVIDENCE / "seed_results.csv").open("w", newline="") as f:
        out = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        out.writeheader()
        out.writerows(rows)


def sensitivity_case(inputs):
    name, rain, demand, multiplier = inputs
    city = load_city()
    city["detour_multiplier"] = multiplier
    cfg = validate_config({"rain_mm_h":rain, "demand_scale":demand, "replications":16})
    report = run_experiment(cfg, city=city, capture=False)
    print(name, report["id"], report["recommendation"]["strategy"], flush=True)
    return {"case":name, "config":cfg, "detour_multiplier":multiplier, "id":report["id"],
            "recommendation":report["recommendation"],
            "strategies":[{k:s[k] for k in ("id","metrics","paired","replicates")} for s in report["strategies"]]}


def sensitivity(mapper=map):
    # Each cell changes one parameter relative to the central Nehru Bridge scenario.
    design = [
        ("central",65,1.0,1.35), ("lighter_rain",40,1.0,1.35), ("extreme_rain",90,1.0,1.35),
        ("low_demand",65,.75,1.35), ("high_demand",65,1.25,1.35),
        ("no_signal_gain",65,1.0,1.0), ("small_signal_gain",65,1.0,1.15),
        ("dry_reference",0,1.0,1.35),
    ]
    cases = list(mapper(sensitivity_case, design))
    save(EVIDENCE / "sensitivity.json", cases)
    with (EVIDENCE / "sensitivity.csv").open("w", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow(["case","peak_rain_mm_h","demand_scale","detour_capacity_multiplier","replications","policy","recommended",*METRICS])
        for case in cases:
            for s in case["strategies"]:
                out.writerow([case["case"],case["config"]["rain_mm_h"],case["config"]["demand_scale"],case["detour_multiplier"],
                              case["config"]["replications"],s["id"],case["recommendation"]["strategy"],
                              *(s["metrics"][k]["mean"] for k in METRICS)])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--only", choices=["archives","sensitivity","all"], default="all")
    p.add_argument("--jobs", type=int, choices=range(1, 9), default=1,
                   help="Number of independent scenarios to compute concurrently (1–8).")
    args = p.parse_args()
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        mapper = map if args.jobs == 1 else pool.map
        if args.only != "sensitivity":
            archives(mapper)
        if args.only != "archives":
            sensitivity(mapper)
