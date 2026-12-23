"""Server-side traffic and weather evidence adapters for Ahmedabad.

All provider credentials stay strictly server-side (environment or local .env).
Query parameters and error strings are sanitized before logging or returning.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
ROOT = Path(__file__).resolve().parents[1]
AHMEDABAD_CENTER = (72.5714, 23.0225)
SECRET_PARAM_RE = re.compile(r"(?i)([?&](?:key|apikey|api_key|token|access_token|client_secret)=)[^&\s]+")
BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._-]+")

# Typical Ahmedabad arterial weekday/weekend diurnal profile (modeled assumption when no live feed).
# Hours 0..23 IST -> relative demand multiplier vs midday reference.
DIURNAL_WEEKDAY = (
    0.18, 0.14, 0.12, 0.12, 0.15, 0.25,
    0.48, 0.78, 1.05, 1.18, 1.12, 0.96,
    0.88, 0.86, 0.88, 0.94, 1.06, 1.28,
    1.35, 1.24, 1.02, 0.76, 0.48, 0.28,
)
DIURNAL_WEEKEND = (
    0.18, 0.15, 0.12, 0.12, 0.14, 0.20,
    0.34, 0.52, 0.72, 0.85, 0.92, 0.95,
    0.96, 0.90, 0.88, 0.94, 1.04, 1.16,
    1.22, 1.15, 0.98, 0.78, 0.52, 0.30,
)

# Short-lived in-memory cache only (no persistent disk storage of proprietary live feeds).
_MEMORY_CACHE: dict[str, dict] = {}


def redact_secrets(text: str) -> str:
    cleaned = SECRET_PARAM_RE.sub(r"\1[REDACTED]", str(text))
    return BEARER_RE.sub(r"\1[REDACTED]", cleaned)


def load_dotenv(path: Path | None = None) -> dict[str, str]:
    """Read key=value pairs from .env without overwriting existing OS env vars."""
    env_file = path or (ROOT / ".env")
    loaded: dict[str, str] = {}
    if not env_file.is_file():
        return loaded
    for raw_line in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val
            loaded[key] = val
    return loaded


def diurnal_profile_multiplier(dt_ist: datetime) -> tuple[float, str]:
    """Return modeled IST time-of-day factor and label."""
    if dt_ist.tzinfo is None:
        dt_ist = dt_ist.replace(tzinfo=IST)
    else:
        dt_ist = dt_ist.astimezone(IST)
    is_weekend = dt_ist.weekday() >= 5
    table = DIURNAL_WEEKEND if is_weekend else DIURNAL_WEEKDAY
    h0 = dt_ist.hour
    h1 = (h0 + 1) % 24
    frac = dt_ist.minute / 60.0
    factor = table[h0] * (1.0 - frac) + table[h1] * frac
    kind = "modeled_weekend_diurnal" if is_weekend else "modeled_weekday_diurnal"
    return round(factor, 3), kind


def _haversine_m(p: tuple[float, float], q: tuple[float, float]) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (*p, *q))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371008.8 * 2 * math.asin(math.sqrt(min(1.0, a)))


def _bearing_vec(p: tuple[float, float], q: tuple[float, float]) -> tuple[float, float]:
    mid_lat = math.radians((p[1] + q[1]) / 2.0)
    dx = (q[0] - p[0]) * math.cos(mid_lat)
    dy = q[1] - p[1]
    norm = math.hypot(dx, dy)
    return (dx / norm, dy / norm) if norm > 1e-12 else (0.0, 0.0)


def _point_segment_m(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    mid_lat = math.radians((a[1] + b[1]) / 2.0)
    scale_x = 111320.0 * math.cos(mid_lat)
    scale_y = 110574.0
    px, py = (pt[0] - a[0]) * scale_x, (pt[1] - a[1]) * scale_y
    bx, by = (b[0] - a[0]) * scale_x, (b[1] - a[1]) * scale_y
    denom = bx * bx + by * by
    if denom <= 1e-9:
        return math.hypot(px, py)
    t = max(0.0, min(1.0, (px * bx + py * by) / denom))
    return math.hypot(px - t * bx, py - t * by)


class GraphSpatialIndex:
    """Lightweight grid spatial index for matching traffic samples to graph links."""

    def __init__(self, city: dict, cell_deg: float = 0.004):
        self.cell_deg = cell_deg
        self.nodes = {n["id"]: (float(n["lon"]), float(n["lat"])) for n in city["nodes"]}
        self.links = city["links"]
        self.total_km = sum(float(l.get("length_km", 0.0)) for l in self.links)
        self.link_coords: list[list[tuple[float, float]]] = []
        self.grid: dict[tuple[int, int], list[int]] = {}
        for idx, link in enumerate(self.links):
            pts = [self.nodes[link["a"]]]
            if link.get("lonlat_points"):
                pts.extend((float(p[0]), float(p[1])) for p in link["lonlat_points"])
            pts.append(self.nodes[link["b"]])
            self.link_coords.append(pts)
            lons = [p[0] for p in pts]
            lats = [p[1] for p in pts]
            x0 = int(math.floor(min(lons) / cell_deg))
            x1 = int(math.floor(max(lons) / cell_deg))
            y0 = int(math.floor(min(lats) / cell_deg))
            y1 = int(math.floor(max(lats) / cell_deg))
            for gx in range(x0, x1 + 1):
                for gy in range(y0, y1 + 1):
                    self.grid.setdefault((gx, gy), []).append(idx)

    def match_samples(self, samples: list[dict]) -> tuple[dict[str, dict], dict]:
        matched: dict[str, dict] = {}
        matched_km = 0.0
        low_conf = 0
        unmatched = 0
        for sample in samples:
            coords = sample.get("coordinates") or []
            if len(coords) < 2 or not all(math.isfinite(v) for point in coords for v in point):
                unmatched += 1
                continue
            # Prefer the provider shape point nearest the query, avoiding remote ends of long roads.
            anchor = sample.get("query_point", coords[len(coords) // 2])
            j = min(range(len(coords)-1), key=lambda i: _point_segment_m(anchor, coords[i], coords[i+1]))
            a, b = coords[j:j+2]
            # Match at the projection on the provider's geometry, not at the requested road.
            ux = math.cos(math.radians(anchor[1]))
            dx, dy = (b[0]-a[0])*ux, b[1]-a[1]
            fraction = ((anchor[0]-a[0])*ux*dx + (anchor[1]-a[1])*dy) / max(1e-20, dx*dx+dy*dy)
            fraction = max(0., min(1., fraction))
            pt = (a[0]+fraction*(b[0]-a[0]), a[1]+fraction*(b[1]-a[1]))
            s_vec = _bearing_vec(a, b)
            if s_vec == (0., 0.):
                unmatched += 1
                continue
            gx = int(math.floor(pt[0] / self.cell_deg))
            gy = int(math.floor(pt[1] / self.cell_deg))
            candidates: set[int] = set()
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    candidates.update(self.grid.get((gx + dx, gy + dy), ()))
            choices = []
            quality = sample.get("confidence")
            if quality is not None and not (0.5 <= float(quality) <= 1):
                low_conf += 1
                continue
            for idx in candidates:
                pts = self.link_coords[idx]
                segments = ((_point_segment_m(pt, a, b), k) for k, (a, b) in enumerate(zip(pts, pts[1:])) if a != b)
                dist_m, k = min(segments, default=(math.inf, 0))
                if dist_m > 65.0:
                    continue
                link = self.links[idx]
                l_vec = _bearing_vec(pts[k], pts[k+1])
                forward = sum(a*b for a,b in zip(s_vec,l_vec)) >= 0
                dot = abs(s_vec[0] * l_vec[0] + s_vec[1] * l_vec[1]) if s_vec != (0.0, 0.0) else 1.0
                if link.get("direction") == "a_to_b" and s_vec != (0.0, 0.0):
                    signed_dot = s_vec[0] * l_vec[0] + s_vec[1] * l_vec[1]
                    if signed_dot < 0.35:
                        continue
                    dot = signed_dot
                elif link.get("direction") == "b_to_a" and s_vec != (0.0, 0.0):
                    signed_dot = -(s_vec[0] * l_vec[0] + s_vec[1] * l_vec[1])
                    if signed_dot < 0.35:
                        continue
                    dot = signed_dot
                score = dist_m + (1.0 - dot) * 25.0
                choices.append((score, dist_m, dot, idx, forward))
            choices.sort()
            if not choices:
                unmatched += 1
                continue
            if len(choices) > 1 and choices[1][0] - choices[0][0] < 2:
                low_conf += 1
                continue
            _, dist_m, dot, idx, forward = choices[0]
            if dist_m <= 25.0 and dot >= 0.75:
                confidence = "high"
            elif dist_m <= 50.0 and dot >= 0.50:
                confidence = "medium"
            else:
                confidence = "low"
                low_conf += 1
                continue
            link = self.links[idx]
            lid = link["id"]
            cur = float(sample["current_speed_kph"])
            free = float(sample.get("free_flow_kph") or link["speed_kph"])
            if not math.isfinite(cur) or cur < 0 or not math.isfinite(free) or free <= 0:
                unmatched += 1
                continue
            direction = "a_to_b" if forward else "b_to_a"
            if lid not in {row["link_id"] for row in matched.values()}:
                matched_km += float(link.get("length_km", 0.0))
            key = lid
            if key in matched and matched[key]["direction"] != direction:
                key = f"{lid}/{direction}"
            matched[key] = {
                "direction": direction,
                "provider_confidence": sample.get("confidence"),
                "link_id": lid,
                "road_name": link.get("name", ""),
                "observed_speed_kph": round(cur, 2),
                "free_flow_kph": round(free, 2),
                "congestion_ratio": round(max(0.1, min(1.5, cur / max(1.0, free))), 3),
                "confidence": confidence,
                "distance_m": round(dist_m, 1),
                "bearing_alignment": round(dot, 3),
                "provider_road_closure": bool(sample.get("road_closure", False)),
            }
        coverage = {
            "samples_queried": len(samples),
            "matched_links_count": len({m["link_id"] for m in matched.values()}),
            "matched_km": round(matched_km, 3),
            "network_km": round(self.total_km, 3),
            "coverage_pct": round(100.0 * matched_km / self.total_km, 3) if self.total_km > 0 else 0.0,
            "low_confidence_skipped": low_conf,
            "unmatched_samples": unmatched,
            "scope_note": "Traffic observations cover only matched queried segments and do not establish live speeds across unqueried streets in Ahmedabad.",
        }
        return matched, coverage


def _http_json(url: str, *, method: str = "GET", data: bytes | None = None, headers: dict | None = None, timeout: float = 8.0) -> dict:
    req = urllib.request.Request(
        url,
        method=method,
        data=data,
        headers={"User-Agent": "Causalis-Ahmedabad/2.0", **(headers or {})},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2_000_000)
        return json.loads(raw.decode("utf8"))


def _probe_points(city: dict, target_link_ids: list[str] | None = None) -> list[tuple[float, float, str]]:
    """Pick representative WGS84 coordinates along target closure links and key city arterials."""
    nodes = {n["id"]: n for n in city["nodes"]}
    links_by_id = {l["id"]: l for l in city["links"]}
    probes: list[tuple[float, float, str]] = []
    seen_buckets: set[tuple[int, int]] = set()

    def add_link(link: dict, label: str) -> None:
        a, b = nodes[link["a"]], nodes[link["b"]]
        shape = [(a["lon"], a["lat"]), *(link.get("lonlat_points") or []), (b["lon"], b["lat"])]
        i = (len(shape) - 1) // 2
        lon = (shape[i][0] + shape[i+1][0]) / 2
        lat = (shape[i][1] + shape[i+1][1]) / 2
        bucket = (round(lon * 200), round(lat * 200))
        if bucket not in seen_buckets:
            seen_buckets.add(bucket)
            probes.append((round(lon, 6), round(lat, 6), label))

    for lid in (target_link_ids or [])[:4]:
        if lid in links_by_id:
            add_link(links_by_id[lid], f"target:{lid}")

    major = [l for l in city["links"] if l.get("highway") in ("trunk", "primary", "secondary") and l.get("name") and l["name"] != "Unnamed road"]
    if probes:
        # Keep comparison samples around the intervention rather than in unrelated districts.
        lon, lat, _ = probes[0]
        def distance_key(link):
            node = nodes[link["a"]]
            return ((float(node["lon"]) - lon) * math.cos(math.radians(lat)))**2 + (float(node["lat"]) - lat)**2
        candidates = sorted(major, key=distance_key)
    else:
        candidates = major[::max(1, len(major) // 8)]
    for l in candidates:
        if len(probes) >= 10:
            break
        add_link(l, l["name"])
    if not probes:
        probes.append((*AHMEDABAD_CENTER, "Ahmedabad Center"))
    return probes[:10]


def _query_tomtom(api_key: str, probes: list[tuple[float, float, str]], *, fetcher=_http_json) -> dict:
    samples = []
    returned_fields: set[str] = set()
    # Import here: browser/WASM runs modeled traffic and never starts worker threads.
    from concurrent.futures import ThreadPoolExecutor

    def get_point(probe):
        lon, lat, _ = probe
        url = ("https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/18/json?"
               + urllib.parse.urlencode({"point": f"{lat},{lon}", "unit": "kmph", "key": api_key}))
        try:
            return fetcher(url, timeout=15.0), None
        except urllib.error.HTTPError as exc:
            return {}, f"HTTP {exc.code}"
        except (TimeoutError, OSError) as exc:
            return {}, redact_secrets(str(exc)) or type(exc).__name__

    with ThreadPoolExecutor(max_workers=4) as pool:
        payloads = list(pool.map(get_point, probes))
    failures = []
    for (lon, lat, label), (payload, error) in zip(probes, payloads):
        if error is not None:
            failures.append({"location": label, "error": error})
            continue
        flow = payload.get("flowSegmentData") or {}
        returned_fields.update(flow.keys())
        coords_raw = (flow.get("coordinates") or {}).get("coordinate") or []
        coords = [[float(c["longitude"]), float(c["latitude"])] for c in coords_raw if "longitude" in c and "latitude" in c]
        if not coords:
            coords = [[lon, lat]]
        cur = flow.get("currentSpeed")
        free = flow.get("freeFlowSpeed")
        if cur is not None:
            samples.append({
                "query_point": [lon, lat],
                "query_label": label,
                "coordinates": coords,
                "current_speed_kph": float(cur),
                "free_flow_kph": float(free) if free is not None else None,
                "confidence": flow.get("confidence"),
                "road_closure": bool(flow.get("roadClosure", False)),
            })
    return {
        "provider": "tomtom",
        "endpoint": "flowSegmentData/absolute/18/json",
        "probe_failures": failures,
        "returned_fields": sorted(returned_fields),
        "samples": samples,
    }


def _query_here(api_key: str, probes: list[tuple[float, float, str]], *, fetcher=_http_json) -> dict:
    lons = [p[0] for p in probes]
    lats = [p[1] for p in probes]
    w, s = min(lons) - 0.015, min(lats) - 0.015
    e, n = max(lons) + 0.015, max(lats) + 0.015
    url = (
        "https://data.traffic.hereapi.com/v7/flow?"
        + urllib.parse.urlencode({
            "in": f"bbox:{w:.5f},{s:.5f},{e:.5f},{n:.5f}",
            "locationReferencing": "shape",
            "apiKey": api_key,
        })
    )
    payload = fetcher(url, timeout=10.0)
    samples = []
    returned_fields: set[str] = set()
    for item in (payload.get("results") or [])[:120]:
        cf = item.get("currentFlow") or {}
        returned_fields.update(cf.keys())
        loc = item.get("location") or {}
        links = (loc.get("shape") or {}).get("links") or []
        coords = []
        for l in links:
            for pt in (l.get("points") or []):
                if "lng" in pt and "lat" in pt:
                    coords.append([float(pt["lng"]), float(pt["lat"])])
        speed_ms = cf.get("speed")
        free_ms = cf.get("freeFlow")
        if speed_ms is not None and coords:
            samples.append({
                "query_label": loc.get("description") or "HERE segment",
                "coordinates": coords,
                "current_speed_kph": float(speed_ms) * 3.6,
                "free_flow_kph": float(free_ms) * 3.6 if free_ms is not None else None,
                "confidence": cf.get("confidence"),
                "road_closure": bool(cf.get("traversability") == "closed"),
            })
    return {
        "provider": "here",
        "endpoint": "v7/flow",
        "returned_fields": sorted(returned_fields),
        "samples": samples,
    }


def configured_traffic_provider() -> str:
    load_dotenv()
    requested = (os.getenv("CAUSALIS_TRAFFIC_PROVIDER") or "auto").strip().lower()
    if requested == "modeled":
        return "modeled"
    has = {
        "tomtom": bool(os.getenv("TOMTOM_API_KEY")),
        "here": bool(os.getenv("HERE_API_KEY")),
        "mappls": bool(os.getenv("MAPPLS_CLIENT_ID") and os.getenv("MAPPLS_CLIENT_SECRET")),
    }
    if requested in has:
        return requested if has[requested] else f"{requested}_missing_credentials"
    for name in ("tomtom", "here", "mappls"):
        if has[name]:
            return name
    return "modeled"


def fetch_traffic_snapshot(
    city: dict,
    *,
    target_link_ids: list[str] | None = None,
    target_dt_ist: datetime | None = None,
    provider_override: str | None = None,
    target_only: bool = False,
    allow_stale_fallback: bool = True,
    max_stale_seconds: int = 1800,
    spatial_index: GraphSpatialIndex | None = None,
    fetcher=_http_json,
) -> dict:
    """Query configured live traffic feed or return honest modeled/fallback state."""
    load_dotenv()
    now_ist = datetime.now(IST)
    target_ist = (target_dt_ist or now_ist).astimezone(IST) if (target_dt_ist and target_dt_ist.tzinfo) else (target_dt_ist.replace(tzinfo=IST) if target_dt_ist else now_ist)
    diurnal_factor, diurnal_kind = diurnal_profile_multiplier(target_ist)

    delta_min = (target_ist - now_ist).total_seconds() / 60.0
    is_future = delta_min > 30.0
    is_historical = delta_min < -30.0

    provider = configured_traffic_provider() if provider_override in (None, "auto") else provider_override.strip().lower()
    base_meta = {
        "target_time_ist": target_ist.isoformat(),
        "queried_at_ist": now_ist.isoformat(),
        "diurnal_factor": diurnal_factor,
        "diurnal_profile": diurnal_kind,
        "available_credentials": {
            "tomtom": bool(os.getenv("TOMTOM_API_KEY")),
            "here": bool(os.getenv("HERE_API_KEY")),
            "mappls": bool(os.getenv("MAPPLS_CLIENT_ID") and os.getenv("MAPPLS_CLIENT_SECRET")),
        },
        "matched_links": {},
        "coverage": {
            "samples_queried": 0,
            "matched_links_count": 0,
            "matched_km": 0.0,
            "network_km": round(sum(float(l.get("length_km", 0.0)) for l in city["links"]), 3),
            "coverage_pct": 0.0,
            "low_confidence_skipped": 0,
            "unmatched_samples": 0,
            "scope_note": "No provider speed observations attached; traffic uses the modeled IST diurnal profile.",
        },
    }

    if is_future:
        return {
            **base_meta,
            "provider": "modeled",
            "requested_provider": provider,
            "status": "modeled_forecast",
            "data_classification": "forecast",
            "observation_time_ist": None,
            "age_seconds": None,
            "stale": False,
            "message": f"Target date {target_ist.strftime('%Y-%m-%d %H:%M IST')} is in the future; using labeled modeled diurnal forecast ({diurnal_factor:.2f}x).",
        }

    if is_historical:
        return {
            **base_meta,
            "provider": "modeled",
            "requested_provider": provider,
            "status": "historical_profile_assumed",
            "data_classification": "historical_profile",
            "observation_time_ist": None,
            "age_seconds": None,
            "stale": False,
            "message": f"Target date {target_ist.strftime('%Y-%m-%d %H:%M IST')} is historical; free-tier live APIs do not supply historical speed archives, so a labeled modeled IST diurnal profile ({diurnal_factor:.2f}x) is used.",
        }

    if provider in ("tomtom","here") and not base_meta["available_credentials"][provider]:
        provider += "_missing_credentials"
    if provider == "modeled" or provider.endswith("_missing_credentials"):
        reason = "missing_credentials" if provider.endswith("_missing_credentials") else "modeled_selected"
        return {
            **base_meta,
            "provider": "modeled",
            "requested_provider": provider.replace("_missing_credentials", ""),
            "status": "unavailable",
            "data_classification": "modeled_only",
            "observation_time_ist": None,
            "age_seconds": None,
            "stale": False,
            "fallback_reason": reason,
            "message": (
                "Live traffic credentials are not configured; running in clearly labeled modeled-only mode."
                if reason == "missing_credentials" or not any(base_meta["available_credentials"].values())
                else "Modeled-only traffic profile selected."
            ),
        }

    probes = _probe_points(city, target_link_ids)
    if target_only:
        probes = [p for p in probes if p[2].startswith("target:")]
        if not probes:
            raise ValueError("Target-only traffic check requires a mapped link ID.")
    base_meta["coverage"]["attempted_locations"] = len(probes)
    cache_key = f"{city.get('id', id(city))}:{provider}:{','.join(str(p[:2]) for p in probes)}"
    cached = _MEMORY_CACHE.get(cache_key)
    if cached and (time.time() - cached["ts"]) <= 120:
        age = round(time.time() - cached["ts"], 1)
        return {**cached["snapshot"], "age_seconds": age, "cache_reused_in_memory": True}

    try:
        if provider == "tomtom":
            raw = _query_tomtom(os.environ["TOMTOM_API_KEY"], probes, fetcher=fetcher)
        elif provider == "here":
            raw = _query_here(os.environ["HERE_API_KEY"], probes, fetcher=fetcher)
        elif provider == "mappls":
            raise ValueError("Mappls route-level ETA cannot establish a directional segment speed; select TomTom or HERE.")
        else:
            raise ValueError(f"Unsupported traffic provider {provider!r}")
        idx = spatial_index or GraphSpatialIndex(city)
        matched, coverage = idx.match_samples(raw["samples"])
        failures = raw.get("probe_failures", [])
        coverage["attempted_locations"] = len(probes)
        coverage["probe_failures"] = failures
        base_meta["coverage"] = coverage
        if not matched and failures:
            raise LookupError(f"No usable match. {len(failures)}/{len(probes)} locations failed; first error: {failures[0]['error']}")
        if not matched:
            raise LookupError("Provider returned zero high/medium-confidence matches on Ahmedabad graph.")
        snap = {
            **base_meta,
            "provider": provider,
            "endpoint": raw["endpoint"],
            "returned_fields": raw["returned_fields"],
            "queried_locations": [{"lon": p[0], "lat": p[1], "label": p[2]} for p in probes],
            "status": "live",
            "data_classification": "observed_live",
            "observation_time_ist": None,  # Provider measurement timestamp unavailable.
            "age_seconds": 0.0,
            "stale": False,
            "matched_links": matched,
            "coverage": coverage,
            "message": (f"{provider.upper()} retrieved {now_ist:%Y-%m-%d %H:%M IST}. "
                        f"Matched {len(matched)} directions ({coverage['coverage_pct']:.3f}% of network km). "
                        f"Selected links matched: {len(set(target_link_ids or []) & {r['link_id'] for r in matched.values()})}/{len(set(target_link_ids or []))}. "
                        "Measurement time unavailable. Vehicle counts are modeled."),
        }
        _MEMORY_CACHE[cache_key] = {"ts": time.time(), "snapshot": snap}
        return snap
    except Exception as exc:
        err_msg = redact_secrets(f"{type(exc).__name__}: {exc}")
        if allow_stale_fallback and cached and (time.time() - cached["ts"]) <= max_stale_seconds:
            age = round(time.time() - cached["ts"], 1)
            return {
                **cached["snapshot"],
                "status": "stale_fallback",
                "data_classification": "stale_observation",
                "age_seconds": age,
                "stale": True,
                "fallback_reason": err_msg,
                "message": f"Live {provider.upper()} query failed ({err_msg}); showing last transient session observation ({int(age)}s old).",
            }
        return {
            **base_meta,
            "provider": "modeled",
            "requested_provider": provider,
            "status": "unavailable",
            "data_classification": "modeled_only",
            "observation_time_ist": None,
            "age_seconds": None,
            "stale": False,
            "fallback_reason": err_msg,
            "message": f"Live {provider.upper()} feed unavailable ({err_msg}). Falling back to clearly labeled modeled traffic ({diurnal_factor:.2f}x IST diurnal profile).",
        }


def fetch_weather_context(target_dt_ist: datetime, *, fetcher=_http_json) -> dict:
    """Query optional public Open-Meteo precipitation for Ahmedabad (CC BY 4.0)."""
    load_dotenv()
    if os.getenv("CAUSALIS_WEATHER_LIVE", "false").strip().lower() == "false":
        return {"source": "manual", "classification": "assumed_scenario", "rain_mm_h": None, "message": "Weather API disabled; using manual rainfall setting."}
    dt = target_dt_ist.astimezone(IST) if target_dt_ist.tzinfo else target_dt_ist.replace(tzinfo=IST)
    now = datetime.now(IST)
    day_str = dt.strftime("%Y-%m-%d")
    delta_days = (dt.date() - now.date()).days
    try:
        if -90 <= delta_days <= -2:
            url = (
                "https://archive-api.open-meteo.com/v1/archive?"
                + urllib.parse.urlencode({
                    "latitude": AHMEDABAD_CENTER[1],
                    "longitude": AHMEDABAD_CENTER[0],
                    "start_date": day_str,
                    "end_date": day_str,
                    "hourly": "precipitation",
                    "timezone": "Asia/Kolkata",
                })
            )
            classification = "observed_historical_reanalysis"
        elif -1 <= delta_days <= 14:
            url = (
                "https://api.open-meteo.com/v1/forecast?"
                + urllib.parse.urlencode({
                    "latitude": AHMEDABAD_CENTER[1],
                    "longitude": AHMEDABAD_CENTER[0],
                    "start_date": day_str,
                    "end_date": day_str,
                    "hourly": "precipitation",
                    "timezone": "Asia/Kolkata",
                })
            )
            classification = "forecast" if delta_days > 0 else "observed_current_model"
        else:
            return {"source": "manual", "classification": "assumed_scenario", "rain_mm_h": None, "message": "Date outside Open-Meteo 14-day forecast window; using manual rainfall."}
        payload = fetcher(url, timeout=6.0)
        hourly = payload.get("hourly") or {}
        times = hourly.get("time") or []
        precip = hourly.get("precipitation") or []
        target_hour = dt.strftime("%Y-%m-%dT%H:00")
        if target_hour in times:
            val = precip[times.index(target_hour)]
            if val is not None:
                return {
                    "source": "open-meteo",
                    "license": "CC BY 4.0",
                    "classification": classification,
                    "observation_time_ist": target_hour + ":00+05:30",
                    "rain_mm_h": float(val),
                    "message": f"Open-Meteo hourly precipitation for {target_hour} IST: {float(val):.1f} mm/h ({classification}).",
                }
    except Exception as exc:
        return {"source": "manual", "classification": "assumed_scenario", "rain_mm_h": None, "message": f"Weather lookup failed ({redact_secrets(str(exc))}); using manual rainfall."}
    return {"source": "manual", "classification": "assumed_scenario", "rain_mm_h": None, "message": "Hourly weather value missing; using manual rainfall."}
