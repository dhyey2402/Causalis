"""Paired experiments, strict input validation, and explicit multi-objective ranking."""
from __future__ import annotations

import hashlib
import json
import math
from functools import lru_cache
from pathlib import Path

from .corridor import bridge_catalog, bridge_id, default_catalog, load_city

REPORT_VERSION = "2.0"
BASE = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = {
    "bridge": next(iter(default_catalog())), "closure_hours": 6, "rain_mm_h": 65.0,
    "demand_scale": 1.0, "seed": 2026, "replications": 8,
}
POLICIES = {
    "baseline": ("Open bridge", "No planned closure. Rain-triggered road restrictions still apply."),
    "closure": ("Full closure", "Close the selected crossing to new entries in both directions."),
    "detour": ("Managed detour", "Close the crossing and increase discharge capacity on designated alternative routes."),
    "staged": ("Detour + staging", "Use the managed detour and assign one existing ambulance to a west-bank staging base."),
}
METRICS = ("traffic_min", "ambulance_p90_min", "hospital_access_pct", "evacuation_pct")
METRIC_LABELS = ("ordinary trip time", "ambulance P90", "15-minute hospital access for the weighted catchment sample", "60-minute evacuation")
UNITS = ("min", "min", "pp", "pp")
# Weights sum to 1. Normalizers are editorial trade-off assumptions, not empirical safety targets.
WEIGHT_PROFILES = {
    "balanced": [0.20, 0.30, 0.20, 0.20, 0.05, 0.05],
    "emergency_first": [0.08, 0.50, 0.18, 0.10, 0.04, 0.10],
    "evacuation_first": [0.10, 0.15, 0.12, 0.50, 0.08, 0.05],
}
NORMALIZERS = (10, 15, 10, 10, 5, 5)
LOSS_TERMS = ("traffic_min", "ambulance_p90_min", "hospital_access_shortfall_pp",
              "evacuation_shortfall_pp", "unfinished_car_pct", "unanswered_call_pct")


def validate_config(raw: dict, *, city=None) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Scenario settings must be an object.")
    unknown = set(raw).difference(DEFAULT_CONFIG)
    if unknown:
        raise ValueError("Unknown settings: " + ", ".join(sorted(unknown)))
    catalog = default_catalog() if city is None else bridge_catalog(city)
    result = {**DEFAULT_CONFIG, "bridge": next(iter(catalog)), **raw}
    result["bridge"] = bridge_id(result["bridge"], catalog)
    for name, lo, hi, integral in (
        ("closure_hours", 1, 7, True), ("rain_mm_h", 0, 120, False),
        ("demand_scale", 0.25, 2, False), ("seed", 0, 2147483000, True),
        ("replications", 2, 32, True),
    ):
        val = result[name]
        if (isinstance(val, bool) or not isinstance(val, (float, int)) or
                not lo <= val <= hi or (integral and not float(val).is_integer())):
            raise ValueError(f"{name} must be {'an integer' if integral else 'a number'} between {lo} and {hi}.")
        result[name] = int(val) if integral else float(val)
    return result


def canonical(data) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def digest(data) -> str:
    return hashlib.sha256(canonical(data)).hexdigest()


@lru_cache(maxsize=1)
def model_hash() -> str:
    h = hashlib.sha256()
    for file in sorted((BASE / "model").glob("*.py")):
        if file.name in ("plan.py", "__init__.py"):
            continue
        h.update(file.name.encode())
        h.update(file.read_bytes())
    return h.hexdigest()


def identity(config: dict, city: dict) -> tuple[str, str]:
    city_hash = digest(city)
    identity_data = {"config": config, "city_sha256": city_hash, "code_sha256": model_hash(),
                     "report_version": REPORT_VERSION}
    return "sim_" + digest(identity_data)[:24], city_hash


def quantile(values: list, q: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    i = math.floor(position)
    return ordered[i] + (ordered[min(i + 1, len(ordered) - 1)] - ordered[i]) * (position - i)


def summary(values) -> dict:
    values = [x for x in values if x is not None and math.isfinite(x)]
    if not values:
        return {"mean": None, "low": None, "high": None, "n": 0}
    return {"mean": sum(values) / len(values), "low": quantile(values, .10),
            "high": quantile(values, .90), "n": len(values)}


def _paired(raw: list[dict], baseline: list[dict], metric: str) -> list:
    # Pair by seed and demand fingerprint rather than assuming array order.
    reference = {row["seed"]: row for row in baseline}
    differences = []
    for row in raw:
        other = reference[row["seed"]]
        if row["demand_hash"] != other["demand_hash"]:
            raise ValueError("Policy and baseline used different exogenous requests.")
        x, y = row["metrics"][metric], other["metrics"][metric]
        differences.append(None if x is None or y is None else x - y)
    return differences


def _components(row: dict) -> list | None:
    m, c = row["metrics"], row["counts"]
    required = {"traffic_min": c["traffic_started"], "ambulance_p90_min": c["calls_total"],
                "evacuation_pct": c["evac_eligible"], "hospital_access_pct": 1}
    if any(required[k] and m[k] is None for k in METRICS):
        return None
    return [m["traffic_min"], m["ambulance_p90_min"], 100 - m["hospital_access_pct"],
            100 - m["evacuation_pct"] if c["evac_eligible"] else None,
            100 * c["traffic_unfinished"] / c["traffic_started"] if c["traffic_started"] else None,
            100 * c["calls_unanswered"] / c["calls_total"] if c["calls_total"] else None]


def _score(row: dict, weights: list) -> float | None:
    components = _components(row)
    if components is None:
        return None
    terms = [(w, x / scale) for w, x, scale in zip(weights, components, NORMALIZERS) if x is not None]
    return sum(w * value for w, value in terms) / sum(w for w, _ in terms)


def _ranks(strategies: list, profile: str) -> list:
    rows = []
    for item in strategies:
        if item["id"] == "baseline":
            continue
        scores = [_score(r, WEIGHT_PROFILES[profile]) for r in item["replicates"]]
        if all(s is not None for s in scores):
            rows.append({"strategy": item["id"], "score": sum(scores) / len(scores), "per_seed": scores})
    return sorted(rows, key=lambda r: (r["score"], list(POLICIES).index(r["strategy"])))


def recommend(strategies: list) -> dict:
    ranked = _ranks(strategies, "balanced")
    weights = dict(zip(LOSS_TERMS, WEIGHT_PROFILES["balanced"]))
    if not ranked:
        return {"strategy": None, "summary": "Insufficient paired observations to rank the closure options.",
                "tradeoffs": ["Inspect unfinished trips, unanswered calls and missing metric denominators."],
                "weights": weights, "ranking": [], "sensitivity": {}}
    best = ranked[0]["strategy"]
    item = next(x for x in strategies if x["id"] == best)
    comparisons = []
    for key, label, unit in zip(METRICS, METRIC_LABELS, UNITS):
        d = item["paired"][key]
        if d["mean"] is not None:
            comparisons.append(f"Against the open-bridge baseline, {label} changes by {d['mean']:+.2f} {unit} (paired P10–P90 {d['low']:+.2f} to {d['high']:+.2f}).")
    rivals = ranked[1:]
    wins = 0
    ties = 0
    for i, s in enumerate(ranked[0]["per_seed"]):
        other = min((r["per_seed"][i] for r in rivals), default=math.inf)
        if s < other - 1e-9:
            wins += 1
        elif abs(s - other) <= 1e-9:
            ties += 1
    count = len(ranked[0]["per_seed"])
    sensitivity = {}
    for profile in WEIGHT_PROFILES:
        order = _ranks(strategies, profile)
        sensitivity[profile] = order[0]["strategy"] if order else None
    summary_text = (f"If the crossing must close, {item['label']} has the lowest mean modeled loss "
                    f"under the balanced weights across {len(ranked)} rankable closure options.")
    if rivals:
        summary_text += f" It ranks strictly first on {wins} of {count} paired seeds and ties for first on {ties}."
    return {"strategy": best, "summary": summary_text, "tradeoffs": comparisons,
            "ranked_options": len(ranked), "wins": wins, "ties": ties, "seeds": count,
            "weights": weights, "normalizers": dict(zip(LOSS_TERMS, NORMALIZERS)),
            "weight_profiles": WEIGHT_PROFILES, "sensitivity": sensitivity,
            "ranking": [{"strategy": r["strategy"], "mean_loss": r["score"]} for r in ranked],
            "loss_margin": summary(b-a for a,b in zip(ranked[0]["per_seed"], rivals[0]["per_seed"])) if rivals else None,
            "conditional_on": "A crossing closure is independently required. Bridge structural safety is outside the model.",
            "resource_assumptions": "Managed detours require effective signal control and staffing. Staging reallocates one existing ambulance. Staff time and costs are unpriced."}


def run_experiment(config: dict, *, city: dict | None = None, progress=None, capture=True) -> dict:
    from .engine import CLOCK_DESCRIPTION, make_tape, simulate

    city = load_city() if city is None else city
    cfg = validate_config(config, city=city)
    run_id, city_hash = identity(cfg, city)
    strategies = [{"id": key, "label": label, "description": description,
                   "replicates": [], "frames": []} for key, (label, description) in POLICIES.items()]
    done = 0
    total = cfg["replications"] * len(strategies)
    for offset in range(cfg["replications"]):
        seed = cfg["seed"] + offset
        tape = make_tape(city, cfg, seed)
        for item in strategies:
            raw = simulate(city, cfg, item["id"], seed, capture=bool(capture and offset == 0), tape=tape)
            replicate = {key: value for key, value in raw.items() if key not in ("frames", "seed")}
            replicate["seed"] = seed
            item["replicates"].append(replicate)
            if capture and offset == 0:
                item["frames"] = raw["frames"]
            done += 1
            if progress is not None:
                progress(done, total, item["id"], seed)
    base = strategies[0]["replicates"]
    for item in strategies:
        reps = item["replicates"]
        item["metrics"] = {key: summary(r["metrics"][key] for r in reps) for key in METRICS}
        item["paired"] = {key: summary(_paired(reps, base, key)) for key in METRICS}
    catalog = bridge_catalog(city)
    mapped = isinstance(city.get("provenance"), dict)
    return {"id": run_id, "version": REPORT_VERSION, "config": cfg, "strategies": strategies,
            "recommendation": recommend(strategies),
            "provenance": {"city": city["name"], "city_id": city.get("id"),
                           "data_type": "mapped geography / hypothetical operations" if mapped else "synthetic",
                           "scope": city.get("scope"), "geography": city.get("provenance"),
                           "bridge": {"id": cfg["bridge"], "name": catalog[cfg["bridge"]]["name"]},
                           "operations": "Assumed demand weights, storm, disruption thresholds, capacities, fleet, staging, shelter proxies and service times.",
                           "access_denominator": "Weight at sampled catchment origin nodes over observation times; citywide resident coverage was not measured.",
                           "city_sha256": city_hash,
                           "model_sha256": model_hash(), "frame_seed": cfg["seed"],
                           "seed_rule": "base seed + replication index, starting at zero",
                           "interval": "Linearly interpolated empirical 10th and 90th percentiles across seeds. Paired effects are policy minus baseline within the same seed.",
                           "observation": "Eight-hour horizon from 06:00. Planned closure starts at 07:00.",
                           "clock": CLOCK_DESCRIPTION,
                           "evidence": ["https://ops.fhwa.dot.gov/Weather/weather_events/rain_flooding.htm",
                                        "https://ops.fhwa.dot.gov/publications/fhwahop18036/chapter6.htm"],
                           "calibration": "No local operational calibration. Mapped geometry alone cannot validate traffic volumes, flood behavior or emergency-service outcomes."}}
