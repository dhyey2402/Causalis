"""Citywide dynamic experiment runner, paired uncertainty, and evidence builder."""
from __future__ import annotations

from datetime import datetime, timedelta
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path

from api.traffic import IST, diurnal_profile_multiplier
from .city_engine import (
    POLICIES,
    POLICY_META,
    generate_citywide_demand,
    prepare_citywide_scenario,
    simulate_policy,
)
from .citygraph import (
    CityGraph,
    DirectionError,
    load_city,
    resolve_direction_arcs,
    resolve_stretch_between_nodes,
    valid_directions_for_links,
)

BUILD_ID = "causalis-ahmedabad-citywide-2.4.0"
REPORT_VERSION = "4.1"
BASE = Path(__file__).resolve().parents[1]


def canonical_bytes(data) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf8")


def digest_obj(data) -> str:
    return hashlib.sha256(canonical_bytes(data)).hexdigest()


@lru_cache(maxsize=1)
def city_model_hash() -> str:
    h = hashlib.sha256()
    for fname in ("citygraph.py", "neighbourhood.py", "city_engine.py", "city_experiment.py", "../api/traffic.py"):
        p = BASE / "model" / fname
        if p.is_file():
            h.update(fname.encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def summarize(values) -> dict:
    clean = [float(x) for x in values if x is not None and math.isfinite(x)]
    if not clean:
        return {"mean": None, "low": None, "high": None, "n": 0}
    return {
        "mean": round(sum(clean) / len(clean), 4),
        "low": round(quantile(clean, 0.10), 4),
        "high": round(quantile(clean, 0.90), 4),
        "n": len(clean),
    }


def resolve_closure_selection(city: dict, raw_cfg: dict) -> dict:
    """Resolve user road/stretch/direction input into exact physical links and directed arcs."""
    links = city["links"]
    link_idx = {l["id"]: i for i, l in enumerate(links)}
    node_by_id = {n["id"]: n for n in city["nodes"]}

    selected_indices: list[int] = []
    if raw_cfg.get("closed_link_ids"):
        for lid in raw_cfg["closed_link_ids"]:
            if lid not in link_idx:
                raise ValueError(f"Unknown road segment ID {lid!r}.")
            selected_indices.append(link_idx[lid])
    elif raw_cfg.get("from_node_id") and raw_cfg.get("to_node_id"):
        selected_indices = resolve_stretch_between_nodes(
            city,
            raw_cfg["from_node_id"],
            raw_cfg["to_node_id"],
            preferred_name=raw_cfg.get("road_name_hint"),
        )
    else:
        raise ValueError("Select a road segment, carriageway, or start/end junction pair on the map.")

    selected_indices = list(dict.fromkeys(selected_indices))
    req_dir = raw_cfg.get("direction") or "both"
    closed_arcs, resolved_dir = resolve_direction_arcs(selected_indices, req_dir, links, node_by_id)

    selected_links = [links[i] for i in selected_indices]
    dir_info = valid_directions_for_links(selected_links, node_by_id)
    total_km = round(sum(float(l["length_km"]) for l in selected_links), 3)
    names = list(dict.fromkeys(l.get("name") or "Unnamed road" for l in selected_links))
    start_node = node_by_id[selected_links[0]["a"]]
    end_node = node_by_id[selected_links[-1]["b"]]

    return {
        "link_indices": selected_indices,
        "link_ids": [l["id"] for l in selected_links],
        "link_names": names,
        "closed_arcs": closed_arcs,
        "requested_direction": req_dir,
        "resolved_direction": resolved_dir,
        "valid_directions": dir_info["valid_choices"],
        "is_one_way": dir_info["is_one_way"],
        "length_km": total_km,
        "start_junction": {"id": start_node["id"], "lon": start_node["lon"], "lat": start_node["lat"]},
        "end_junction": {"id": end_node["id"], "lon": end_node["lon"], "lat": end_node["lat"]},
    }


def validate_od_rows(rows, city, horizon):
    """Aggregate counts, not trajectories. Minute zero is the start of warm-up."""
    if rows is None:
        return None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 2000:
        raise ValueError("Supply 1–2000 O-D rows or omit od_counts.")
    nodes = {n["id"] for n in city["nodes"]}
    seen = set()
    pairs = set()
    total = 0
    for i,row in enumerate(rows,1):
        if not isinstance(row,list) or len(row)!=4:
            raise ValueError(f"Invalid O-D row {i}. Expected [minute,origin,destination,count].")
        minute, o, d, count = row
        if type(minute) is not int or not 0 <= minute < horizon or type(count) is not int or count < 1:
            raise ValueError(f"Invalid departure minute or count at O-D row {i}.")
        if not isinstance(o,str) or not isinstance(d,str) or o not in nodes or d not in nodes or o==d:
            raise ValueError(f"Unknown or identical map nodes at O-D row {i}.")
        if (minute,o,d) in seen:
            raise ValueError(f"Duplicate minute and O-D pair at row {i}.")
        seen.add((minute,o,d))
        pairs.add((o,d))
        total += count
    if total > 15000 or len(pairs)>32:
        raise ValueError("Pilot limit is 15,000 departures and 32 unique O-D pairs.")
    return sorted(rows)


def validate_citywide_config(raw: dict, *, city: dict | None = None) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Scenario configuration must be a JSON object.")
    city = load_city() if city is None else city

    for key in ("warmup_min","duration_min","recovery_min","replications","seed"):
        if key in raw and (type(raw[key]) is not int and not (isinstance(raw[key],str) and raw[key].isascii() and raw[key].isdigit())):
            raise ValueError(f"{key} must be an integer.")
    for key in ("rain_mm_h","demand_scale","managed_compliance","managed_signal_shift"):
        if key in raw and type(raw[key]) not in (int,float,str):
            raise ValueError(f"Invalid {key}.")
    links=raw.get("closed_link_ids")
    if links is not None and (not isinstance(links,list) or len(links)>1000 or any(not isinstance(x,str) for x in links)):
        raise ValueError("Supply at most 1000 road segment IDs as a list.")
    for key in ("direction","from_node_id","to_node_id","road_name_hint"):
        if raw.get(key) is not None and not isinstance(raw[key],str):
            raise ValueError(f"Invalid {key}.")
    if raw.get("traffic_provider","auto") not in ("auto","modeled","tomtom","here","mappls",None):
        raise ValueError("Unsupported traffic provider.")
    today_ist = datetime.now(IST).date().isoformat()
    closure_date = str(raw.get("closure_date") or today_ist)
    start_time_ist = str(raw.get("start_time_ist") or "17:30")
    try:
        start_dt = datetime.strptime(f"{closure_date} {start_time_ist}", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    except ValueError as exc:
        raise ValueError("Invalid closure_date (YYYY-MM-DD) or start_time_ist (HH:MM).") from exc

    duration_min = int(raw.get("duration_min", 120))
    warmup_min = int(raw.get("warmup_min", 45))
    recovery_min = int(raw.get("recovery_min", 90))
    if not 15 <= duration_min <= 360:
        raise ValueError("duration_min must be between 15 and 360 minutes.")
    if not 15 <= warmup_min <= 90:
        raise ValueError("warmup_min must be between 15 and 90 minutes.")
    if not 30 <= recovery_min <= 180:
        raise ValueError("recovery_min must be between 30 and 180 minutes.")

    rain_mm_h = float(raw.get("rain_mm_h", 0.0))
    demand_scale = float(raw.get("demand_scale", 1.0))
    seed = int(raw.get("seed", 2026))
    replications = int(raw.get("replications", 1))
    managed_compliance = float(raw.get("managed_compliance", 0.75))
    managed_signal_shift = float(raw.get("managed_signal_shift", 0.15))

    if not math.isfinite(rain_mm_h) or not 0.0 <= rain_mm_h <= 150.0:
        raise ValueError("rain_mm_h must be between 0 and 150.")
    if not math.isfinite(demand_scale) or not 0.25 <= demand_scale <= 2.5:
        raise ValueError("demand_scale must be between 0.25 and 2.5.")
    if not 0 <= seed <= 2147483000:
        raise ValueError("seed must be between 0 and 2147483000.")
    if not 1 <= replications <= 16:
        raise ValueError("replications must be between 1 and 16.")
    if not 0 <= managed_compliance <= 1:
        raise ValueError("managed_compliance must be between 0 and 1.")
    if not 0.0 <= managed_signal_shift <= 0.30:
        raise ValueError("managed_signal_shift must be between 0.00 and 0.30.")

    for key in ("od_origin_id", "od_dest_id", "hospital_id"):
        if raw.get(key) is not None:
            valid = {n["id"] for n in city["nodes"]}
            if key == "hospital_id":
                valid &= {h["node_id"] for h in city.get("hospitals", [])}
            if not isinstance(raw[key], str) or raw[key] not in valid:
                raise ValueError(f"Unknown {key} for this map.")
    rows = validate_od_rows(raw.get("od_counts"),city,warmup_min+duration_min+recovery_min)
    activity = raw.get("activity_weights")
    if activity is not None:
        if rows: raise ValueError("Choose either explicit trip counts or neighbourhood weights.")
        if not isinstance(activity,list) or not 1<=len(activity)<=5000:
            raise ValueError("Supply 1–5000 neighbourhood weight rows.")
        valid={n["id"] for n in city["nodes"]}
        seen=set()
        for line,row in enumerate(activity,1):
            if (not isinstance(row,list) or len(row)!=3 or not isinstance(row[0],str)
                    or row[0] not in valid or row[0] in seen
                    or any(type(v) not in (int,float) or not 0<=v<=4 for v in row[1:])):
                raise ValueError(f"Invalid activity row {line}. Use unique map nodes and 0–4 multipliers.")
            seen.add(row[0])
        activity=sorted(activity)
    if rows and demand_scale != 1:
        raise ValueError("Use 1× demand when importing explicit counts.")
    selection = resolve_closure_selection(city, raw)
    end_dt = start_dt + timedelta(minutes=duration_min)
    warmup_dt = start_dt - timedelta(minutes=warmup_min)
    horizon_end_dt = end_dt + timedelta(minutes=recovery_min)

    return {
        "closed_link_ids": selection["link_ids"],
        "from_node_id": raw.get("from_node_id"),
        "to_node_id": raw.get("to_node_id"),
        "road_name_hint": raw.get("road_name_hint"),
        "direction": selection["resolved_direction"],
        "closure_date": closure_date,
        "start_time_ist": start_time_ist,
        "duration_min": duration_min,
        "warmup_min": warmup_min,
        "recovery_min": recovery_min,
        "rain_mm_h": rain_mm_h,
        "demand_scale": demand_scale,
        "od_counts": rows,
        "activity_weights": activity,
        "seed": seed,
        "replications": replications,
        "od_origin_id": raw.get("od_origin_id"),
        "od_dest_id": raw.get("od_dest_id"),
        "hospital_id": raw.get("hospital_id"),
        "managed_compliance": managed_compliance,
        "managed_signal_shift": managed_signal_shift,
        "traffic_provider": str(raw.get("traffic_provider") or "auto"),
        "fast_preview": bool(raw.get("fast_preview", replications == 1)),
        "_selection": selection,
        "_window": {
            "closure_date": closure_date,
            "start_time_ist": start_dt.strftime("%Y-%m-%d %H:%M IST"),
            "end_time_ist": end_dt.strftime("%Y-%m-%d %H:%M IST"),
            "warmup_start_ist": warmup_dt.strftime("%Y-%m-%d %H:%M IST"),
            "horizon_end_ist": horizon_end_dt.strftime("%Y-%m-%d %H:%M IST"),
            "start_dt_iso": start_dt.isoformat(),
        },
    }


def _compute_recovery(base_q: list[int], pol_q: list[int], closure_end: int) -> dict:
    if not base_q or not pol_q or closure_end >= len(pol_q):
        return {"recovered_within_horizon": None, "recovery_minutes_after_reopen": None, "peak_excess_queue": 0, "note": "No post-reopen samples."}
    excess = [max(0, p - b) for b, p in zip(base_q, pol_q)]
    peak_ex = max(excess)
    if peak_ex <= 3:
        return {"recovered_within_horizon": True, "recovery_minutes_after_reopen": 0, "peak_excess_queue": peak_ex, "note": "Minimal excess queue vs open-road baseline."}
    thresh = max(5, int(round(0.05 * peak_ex)))
    # Earliest minute >= closure_end from which excess stays <= thresh through horizon
    for t in range(closure_end, len(excess)):
        if len(excess)-t >= 5 and all(x <= thresh for x in excess[t:]):
            mins = t - closure_end
            return {
                "recovered_within_horizon": True,
                "recovery_minutes_after_reopen": mins,
                "peak_excess_queue": peak_ex,
                "note": f"Queue excess stayed within {thresh} vehicles of baseline {mins} minutes after reopening.",
            }
    return {
        "recovered_within_horizon": False,
        "recovery_minutes_after_reopen": None,
        "peak_excess_queue": peak_ex,
        "note": f"Five stable samples not established by cutoff (excess {excess[-1]} vehicles remaining at end).",
    }


def apply_directional_speeds(sub, snapshot):
    """Apply a fixed speed snapshot to the scenario-local arc times shared by all policies."""
    if (snapshot or {}).get("data_classification") not in ("observed_live", "stale_observation"):
        return []
    readings = {(r.get("link_id", key), r.get("direction")): r for key, r in snapshot.get("matched_links", {}).items()}
    applied = []
    for local, arc in enumerate(sub.arcs):
        link = sub.graph.links[arc // 2]
        direction = "b_to_a" if arc % 2 else "a_to_b"
        row = readings.get((link["id"], direction))
        if not row or row.get("provider_road_closure") or row.get("confidence") not in ("medium", "high"):
            continue
        try:
            speed = float(row.get("observed_speed_kph"))
        except (ValueError,TypeError):
            continue
        if not math.isfinite(speed) or speed <= 0:
            continue
        # Bound speed by the modeled free-flow speed; preserve routing heuristic bounds.
        sub.dry_min[local] = max(sub.dry_min[local], 60 * link["length_km"] / speed)
        applied.append({"link_id": link["id"], "road_name": link["name"], "direction": direction,
                        "speed_kph": speed, "base_travel_min": sub.dry_min[local]})
    return applied


def run_citywide_experiment(
    raw_config: dict,
    *,
    city: dict | None = None,
    graph: CityGraph | None = None,
    traffic_snapshot: dict | None = None,
    weather_context: dict | None = None,
    progress=None,
    capture_frames: bool = True,
) -> dict:
    """Execute full paired dynamic comparison (baseline, ordinary closure, managed diversion)."""
    city = load_city() if city is None else city
    cfg = validate_citywide_config(raw_config, city=city)
    selection = cfg.pop("_selection")
    window = cfg.pop("_window")

    graph = graph or CityGraph(city)
    start_dt = datetime.fromisoformat(window["start_dt_iso"])
    diurnal_factor, diurnal_kind = diurnal_profile_multiplier(start_dt)

    closed_arcs = set(selection["closed_arcs"])
    prep = prepare_citywide_scenario(
        graph,
        closed_arcs,
        od_origin_id=cfg.get("od_origin_id"),
        od_dest_id=cfg.get("od_dest_id"),
        hospital_id=cfg.get("hospital_id"),
        od_counts=cfg.get("od_counts"),
        activity_weights=cfg.get("activity_weights"),
    )

    if cfg["activity_weights"] and not prep["activity_nodes"]:
        raise ValueError("None of the supplied activity nodes participate in this study area.")
    sub = prep["sub"]
    applied = apply_directional_speeds(sub, traffic_snapshot)
    evidence_note = (traffic_snapshot or {}).get("message", "Modeled traffic.")
    if applied:
        preview = ", ".join(f"{r['road_name']} ({r['direction']}): {r['speed_kph']:g} km/h" for r in applied[:3])
        evidence_note += f" Used {len(applied)} directed speeds inside the active area. {preview}."
    elif (traffic_snapshot or {}).get("matched_links"):
        evidence_note += " No usable speeds matched the active simulation area."
    if (traffic_snapshot or {}).get("matched_links"):
        evidence_note += f" Retrieved {traffic_snapshot.get('queried_at_ist', 'unknown')} (IST); measurement time unavailable."
    evidence_note += (" Imported O-D counts are unverified. Outcomes are simulated." if cfg["od_counts"] else " Synthetic trip demand. Outcomes are simulated.")
    # Pick clean default O-D endpoints from prep if user did not choose explicit ones
    od_src_node = graph.nodes[prep["od_src"]] if prep["od_src"] is not None else None
    od_dst_node = graph.nodes[prep["od_dst"]] if prep["od_dst"] is not None else None

    snapshot_digest = digest_obj({
        "classification": (traffic_snapshot or {}).get("data_classification", "modeled_only"),
        "provider": (traffic_snapshot or {}).get("provider", "modeled"),
        "matched_links": (traffic_snapshot or {}).get("matched_links", {}),
        "diurnal_factor": diurnal_factor,
    })
    city_sha = city.get("provenance", {}).get("city_sha256") or digest_obj({"id": city.get("id"), "links": len(city["links"]), "nodes": len(city["nodes"])})
    run_id = "run_" + digest_obj({
        "config": cfg,
        "city_sha": city_sha,
        "model_sha": city_model_hash(),
        "snapshot_sha": snapshot_digest,
        "version": REPORT_VERSION,
        "weather": weather_context,
        "status": (traffic_snapshot or {}).get("status"),
        "fallback": (traffic_snapshot or {}).get("fallback_reason"),
    })[:20]

    reps_by_policy = {p: [] for p in POLICIES}
    rep_runs_seed0 = {}
    total_steps = cfg["replications"] * len(POLICIES)
    done = 0

    factors = [diurnal_profile_multiplier(start_dt + timedelta(minutes=t-cfg["warmup_min"]))[0]
               for t in range(cfg["warmup_min"]+cfg["duration_min"]+cfg["recovery_min"])]
    for offset in range(cfg["replications"]):
        seed = cfg["seed"] + offset
        tape = generate_citywide_demand(
            prep,
            warmup_min=cfg["warmup_min"],
            duration_min=cfg["duration_min"],
            recovery_min=cfg["recovery_min"],
            demand_scale=cfg["demand_scale"],
            diurnal_factor=diurnal_factor,
            rain_mm_h=cfg["rain_mm_h"],
            seed=seed, minute_factors=factors, start_clock=start_dt.hour*60+start_dt.minute,
        )
        for policy in POLICIES:
            res = simulate_policy(
                prep,
                tape,
                policy,
                warmup_min=cfg["warmup_min"],
                duration_min=cfg["duration_min"],
                recovery_min=cfg["recovery_min"],
                rain_mm_h=cfg["rain_mm_h"],
                diurnal_factor=diurnal_factor,
                managed_compliance=cfg["managed_compliance"],
                managed_signal_shift=cfg["managed_signal_shift"],
                baseline_users=() if policy=="baseline" else reps_by_policy["baseline"][-1]["target_users"],
                capture_frames=bool(capture_frames and offset == 0),
            )
            reps_by_policy[policy].append({"seed": seed, **res})
            if offset == 0:
                rep_runs_seed0[policy] = res
            done += 1
            if progress is not None:
                progress(done, total_steps, policy, seed)

        common = set.intersection(*(set(reps_by_policy[k][-1]["finished"]) for k in POLICIES))
        for k in POLICIES:
            row = reps_by_policy[k][-1]
            times = row.pop("finished")
            row["metrics"]["common_completed"] = len(common)
            row["metrics"]["common_mean_min"] = round(sum(times[i] for i in sorted(common))/len(common),4) if common else None

    base_reps = reps_by_policy["baseline"]
    counts=[len(r["target_users"]) for r in base_reps]
    samples=[r["metrics"]["started_trips"] for r in base_reps]
    support="none" if not any(counts) else "partial" if min(counts)==0 else "sampled"
    exposure={
        "dry_crossing_pairs": prep["dry_crossing_pairs"],
        "activity_nodes": prep["activity_nodes"],
        "status": support, "users_by_seed": counts, "starts_by_seed": samples,
        "per_direction":[{"link_id":graph.links[a//2]["id"],"direction":"b_to_a" if a%2 else "a_to_b",
                          "entries_by_seed":[r["target_entries"][a] for r in base_reps]}
                         for a in sorted(closed_arcs)],
        "guided_trials":sum(r["guidance_available"] for r in reps_by_policy["managed_diversion"]),
        "shifted_approaches_by_seed":[r["shifted_approaches"] for r in reps_by_policy["managed_diversion"]],
        "message": {
            "none":"No baseline trip entered the selected direction during the window. Network impact is undetermined. Route checks are separate.",
            "partial":"Some seeds had no baseline users. Network impact is uncertain. Review the individual samples.",
            "sampled":"Baseline trips used the selected direction in each run. Counts are simulated and do not establish real traffic volume."
        }[support],
    }
    if support=="none":
        exposure["message"] += (" There are no dry open-road candidate routes through this direction."
            if not prep["dry_crossing_pairs"] else " Candidate paths exist, but no trip used this direction in the window.")
    if cfg["activity_weights"]:
        evidence_note+=f" Applied unverified activity inputs at {len(prep['activity_nodes'])} of {len(cfg['activity_weights'])} nodes."
    base0 = rep_runs_seed0["baseline"]
    closure_end_min = cfg["warmup_min"] + cfg["duration_min"]
    link_by_id = {l["id"]: l for l in city["links"]}

    metric_keys = (
        "elapsed_per_start_min", "common_completed", "common_mean_min", "started_trips",
        "completion_pct", "peak_held", "held_vehicle_minutes",
        "mean_trip_min",
        "during_closure_trip_min",
        "peak_queued",
        "total_queue_vehicle_minutes",
        "total_spillback_link_minutes",
        "completed_trips",
        "unfinished_trips",
        "unreachable_trips",
    )

    strategies = []
    for policy in POLICIES:
        reps = reps_by_policy[policy]
        r0 = rep_runs_seed0[policy]
        metrics_summary = {k: summarize([r["metrics"][k] for r in reps]) for k in metric_keys}
        paired_summary = {}
        for k in metric_keys:
            diffs = []
            for r, b in zip(reps, base_reps):
                if r["demand_hash"] != b["demand_hash"]:
                    raise RuntimeError("Paired seed demand mismatch.")
                xv, yv = r["metrics"][k], b["metrics"][k]
                diffs.append(None if xv is None or yv is None else xv - yv)
            paired_summary[k] = summarize(diffs)

        # Top roads receiving extra diverted traffic vs baseline (from seed 0)
        deltas = []
        for lid, pflow in r0["link_flows"].items():
            bflow = base0["link_flows"].get(lid, 0)
            df = pflow - bflow
            if df > 0 or r0["link_peak_queues"].get(lid, 0) > base0["link_peak_queues"].get(lid, 0):
                lobj = link_by_id.get(lid, {})
                deltas.append({
                    "link_id": lid,
                    "name": lobj.get("name") or "Unnamed road",
                    "highway": lobj.get("highway", "road"),
                    "baseline_flow": bflow,
                    "policy_flow": pflow,
                    "delta_flow": df,
                    "peak_queue": r0["link_peak_queues"].get(lid, 0),
                    "spillback_mins": r0["link_spillback_mins"].get(lid, 0),
                })
        deltas.sort(key=lambda x: (-x["delta_flow"], -x["peak_queue"], x["link_id"]))

        recovery = _compute_recovery(base0["queue_series"], r0["queue_series"], closure_end_min) if policy != "baseline" else {
            "recovered_within_horizon": True,
            "recovery_minutes_after_reopen": 0,
            "peak_excess_queue": 0,
            "note": "Open-road reference trajectory.",
        }

        # Pair probe O-D and hospital delta vs baseline
        probes_out = {}
        for tag in ("before_closure", "during_closure", "after_reopen"):
            p_pol = r0["probes"].get(tag, {})
            p_base = base0["probes"].get(tag, {})
            od_p, od_b = p_pol.get("od", {}), p_base.get("od", {})
            h_p, h_b = p_pol.get("hospital", {}), p_base.get("hospital", {})
            probes_out[tag] = {
                "minute": p_pol.get("minute"),
                "od": {
                    **od_p,
                    "baseline_min": od_b.get("travel_min"),
                    "delta_min": round(od_p["travel_min"] - od_b["travel_min"], 2)
                    if (od_p.get("travel_min") is not None and od_b.get("travel_min") is not None)
                    else None,
                },
                "hospital": {
                    **h_p,
                    "baseline_min": h_b.get("travel_min"),
                    "delta_min": round(h_p["travel_min"] - h_b["travel_min"], 2)
                    if (h_p.get("travel_min") is not None and h_b.get("travel_min") is not None)
                    else None,
                },
            }

        strategies.append({
            "id": policy,
            "label": POLICY_META[policy][0],
            "description": (f"Modeled diversion guidance {cfg['managed_compliance']:.0%} • junction capacity shift up to {cfg['managed_signal_shift']:.0%}."
                            if policy == "managed_diversion" and exposure["guided_trials"] else
                            "No eligible intervention. Ordinary closure rules apply." if policy=="managed_diversion" else POLICY_META[policy][1]),
            "metrics": metrics_summary,
            "paired": paired_summary,
            "recovery": recovery,
            "top_diverted_roads": deltas[:12],
            "affected_junctions": r0["affected_junctions"],
            "probes": probes_out,
            "queue_series": r0["queue_series"],
            "frames": r0["frames"],
            "replicates": [
                {"seed": r["seed"], "demand_hash": r["demand_hash"], "metrics": r["metrics"]}
                for r in reps
            ],
        })

    sub = prep["sub"]
    return {
        "id": run_id,
        "version": REPORT_VERSION,
        "build_id": BUILD_ID,
        "dataset_version": city.get("dataset_version", city.get("provenance", {}).get("map_date", "unknown")),
        "computed_at_ist": datetime.now(IST).isoformat(),
        "cache_status": "computed",
        "config": cfg,
        "resolved_selection": selection,
        "resolved_window": window,
        "od_endpoints": {
            "origin": {"id": od_src_node["id"], "name": od_src_node.get("name", "Origin"), "lon": od_src_node["lon"], "lat": od_src_node["lat"]} if od_src_node else None,
            "destination": {"id": od_dst_node["id"], "name": od_dst_node.get("name", "Destination"), "lon": od_dst_node["lon"], "lat": od_dst_node["lat"]} if od_dst_node else None,
        },
        "traffic_evidence": {
            "provider": (traffic_snapshot or {}).get("provider", "modeled"),
            "data_classification": (traffic_snapshot or {}).get("data_classification", "modeled_only"),
            "status": (traffic_snapshot or {}).get("status", "unavailable"),
            "observation_time_ist": (traffic_snapshot or {}).get("observation_time_ist"),
            "age_seconds": (traffic_snapshot or {}).get("age_seconds"),
            "diurnal_factor": diurnal_factor,
            "diurnal_profile": diurnal_kind,
            "coverage": (traffic_snapshot or {}).get("coverage", {}),
            "message": evidence_note,
            "queried_at_ist": (traffic_snapshot or {}).get("queried_at_ist"),
            "applied_directions": applied,
            "fallback_reason": (traffic_snapshot or {}).get("fallback_reason"),
            "weather": weather_context or {"source": "manual", "classification": "assumed_scenario", "rain_mm_h": cfg["rain_mm_h"]},
        },
        "exposure": exposure,
        "subnetwork_audit": {
            "local_trip_pairs": len(prep["local_pairs"]),
            "local_hubs": len(sub.hubs),
            "routing_refresh":"Every 10 simulated minutes and at both window boundaries for every plan.",
            "city_nodes": graph.num_nodes,
            "city_links": len(graph.links),
            "subnetwork_nodes": sub.num_nodes,
            "subnetwork_links": len(sub.sub_links),
            "subnetwork_directed_arcs": sub.num_arcs,
            "affected_od_pairs": len(prep["affected_pairs"]),
            "detour_paths_checked": prep["detour_paths_count"],
            "detour_containment_pct": prep["detour_containment_pct"],
            "diversion_arterial_arcs": prep["diversion_arcs_count"],
            "diversion_signal_junctions": prep["diversion_junctions_count"],
            "boundary_rule": "Imported departure counts only, without assumed background load." if cfg["od_counts"] else "Affected citywide OD pairs and all citywide detour corridors (G_city \\ closed_arcs) are dynamically included in the detailed subnetwork; unaffected outer OD pairs supply background capacity loads onto shared arcs.",
            "demand_source": "user_supplied_unverified" if cfg["od_counts"] else "synthetic_ist",
            "spillback_rule": "Transfers retain upstream storage until admitted. No-path trips wait off-network. Storage assumes 140 vehicles per lane-km with a minimum of three.",
            "managed_diversion_rule": "Arterial preference for baseline users on designated detours only. Capacity shifts require competing approaches. No actual signal controller or optimized timing plan.",
        },
        "strategies": strategies,
        "provenance": {
            "city_id": city.get("id"),
            "city_name": city.get("name", "Ahmedabad"),
            "city_sha256": city_sha,
            "model_sha256": city_model_hash(),
            "geography": city.get("provenance", {}),
            "double_counting_guard": "Matched direction speeds set local base times. Additional queues and weather effects are modeled." if applied else "Modeled demand and physical free-flow speeds active.",
        },
    }
