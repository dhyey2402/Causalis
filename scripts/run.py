"""Run a single paired comparison from the command line."""
import argparse
import json
from pathlib import Path

from model.experiment import run_experiment, validate_config
from model.corridor import default_catalog
from model.plan import assess, parse_question


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--question", help="Parse a supported bridge-and-rain question.")
    p.add_argument("--bridge", metavar="CROSSING", help="Crossing name or ID: " +
                   ", ".join(x["name"] for x in default_catalog().values()))
    p.add_argument("--hours", type=int, dest="closure_hours")
    p.add_argument("--rain", type=float, dest="rain_mm_h")
    p.add_argument("--demand", type=float, dest="demand_scale")
    p.add_argument("--seed", type=int)
    p.add_argument("--replications", type=int)
    p.add_argument("--json", type=Path, help="Save complete machine-readable evidence and replay.")
    p.add_argument("--llm", action="store_true", help="Use the configured server-side provider.")
    args = p.parse_args()
    cfg = parse_question(args.question, use_llm=args.llm)["config"] if args.question else {}
    fields = ("bridge", "closure_hours", "rain_mm_h", "demand_scale", "seed", "replications")
    cfg.update({k: getattr(args,k) for k in fields if getattr(args,k) is not None})
    report = run_experiment(validate_config(cfg))
    report["agents"] = assess(report, args.question, use_llm=args.llm)
    print(report["id"])
    print("Policy                Traffic min    EMS P90 min     Access %      Evac %")
    for policy in report["strategies"]:
        values = [policy["metrics"][k]["mean"] for k in ("traffic_min","ambulance_p90_min","hospital_access_pct","evacuation_pct")]
        print(f"{policy['label']:<21}" + "".join(f"{v:>13.2f}" if v is not None else f"{'n/a':>13}" for v in values))
    print(report["recommendation"]["summary"])
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False), encoding="utf8")
        print(args.json)


if __name__ == "__main__":
    main()
