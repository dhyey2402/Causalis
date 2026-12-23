"""Build the citywide Ahmedabad AMC + routing buffer road graph from Gujarat OSM PBF and DataMeet AMC wards.

Rebuilding from the pinned compressed excerpt (`data/ahmedabad/osm-ahmedabad.json.gz`) uses only the
Python standard library. Re-importing from a raw Gujarat `.osm.pbf` uses `osmium` and `shapely`.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
import re
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data" / "ahmedabad"
RAW_DIR = DATA_DIR / "raw"
PINNED_EXCERPT = DATA_DIR / "osm-ahmedabad.json.gz"
PINNED_BOUNDARY = DATA_DIR / "amc_boundary.geojson"
MANIFEST_PATH = DATA_DIR / "source.json"
OUTPUT_CITY = ROOT / "data" / "city.json"

DATASET_VERSION = "ahm-amc-2016-osm-2026"
ATTRIBUTION = "© OpenStreetMap contributors (ODbL 1.0); AMC Ward Boundaries © DataMeet India Community (CC BY 4.0)"
EARTH_KM = 6371.0088

HIGHWAY_PROFILES = {
    # class: (dry_speed_kph, per_lane_vpm, default_lanes, exposure)
    "motorway": (65.0, 16.0, 3, 0.20),
    "motorway_link": (40.0, 12.0, 1, 0.22),
    "trunk": (52.0, 14.0, 3, 0.24),
    "trunk_link": (34.0, 11.0, 1, 0.26),
    "primary": (40.0, 11.0, 2, 0.30),
    "primary_link": (28.0, 9.0, 1, 0.32),
    "secondary": (34.0, 9.5, 2, 0.35),
    "secondary_link": (25.0, 8.0, 1, 0.36),
    "tertiary": (28.0, 8.0, 1, 0.42),
    "tertiary_link": (22.0, 7.0, 1, 0.42),
    "unclassified": (22.0, 6.5, 1, 0.48),
    "residential": (18.0, 5.0, 1, 0.50),
    "living_street": (14.0, 4.0, 1, 0.55),
    "service": (15.0, 4.5, 1, 0.50),
}
DRIVABLE_CLASSES = set(HIGHWAY_PROFILES)
MAJOR_CLASSES = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link"}

KEEP_WAY_TAGS = {
    "name", "name:en", "name:gu", "ref", "highway", "bridge", "tunnel", "layer",
    "lanes", "maxspeed", "oneway", "oneway:motor_vehicle", "oneway:motorcar",
    "motorcar", "motor_vehicle", "vehicle", "access", "psv", "bus", "service",
    "junction", "area", "waterway", "water", "natural", "amenity", "healthcare",
}

BRIDGE_ALIASES = [
    ("subhash_bridge", "Subhash Bridge flyover", ["Subhash Bridge", "Subhash Chandra Bose Bridge"]),
    ("dadhichi_bridge", "Maharshi Dadhichi Bridge", ["Dadhichi Bridge", "Rishi Dadhichi Bridge", "Vadaj Bridge"]),
    ("gandhi_bridge", "Gandhi Bridge", ["Gandhi Pul", "Mahatma Gandhi Bridge"]),
    ("nehru_bridge", "Nehru Bridge", ["Jawaharlal Nehru Bridge"]),
    ("ellis_bridge", "Swami Vivekananda Bridge", ["Ellis Bridge", "Ellis Flyover", "Swami Vivekananda"]),
    ("sardar_bridge", "Sardar Bridge", ["Sardar Patel Bridge"]),
    ("ambedkar_bridge", "Dr. Ambedkar Bridge", ["Ambedkar Bridge", "Doctor Ambedkar Bridge"]),
    ("shastri_bridge", "Shastri Bridge", ["Shastri Pul"]),
    ("indira_bridge", "Indira Bridge", ["Indira Bridge"]),
    ("chimanbhai_bridge", "Chimanbhai Patel Bridge", ["Chimanbhai Bridge", "Chimanbhai patel Flyover"]),
]

# Ways on OSM (2026-11-25 extract) verified over the Sabarmati River connecting Subhash Bridge Circle
# (west bank) to Shahibaug/Dudheshwar (east bank) that lack explicit OSM `name`/`bridge` tags.
EXPLICIT_BRIDGE_WAYS = {
    167609756: ("subhash_bridge", "Subhash Bridge", ["Subhash Bridge", "Subhash Chandra Bose Bridge"], True),
    327226548: ("subhash_bridge", "Subhash Bridge", ["Subhash Bridge", "Subhash Chandra Bose Bridge"], True),
    1448181745: ("subhash_bridge", "Subhash Bridge Approach", ["Subhash Bridge"], True),
}


def distance_km(p: tuple[float, float], q: tuple[float, float]) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (*p, *q))
    a = math.sin((lat2 - lat1) / 2.0) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2.0) ** 2
    return 2.0 * EARTH_KM * math.asin(math.sqrt(min(1.0, a)))


def parse_lanes(tags: dict, hw: str, oneway: int) -> int:
    raw = tags.get("lanes")
    default = HIGHWAY_PROFILES[hw][2]
    if raw:
        m = re.search(r"\d+", str(raw))
        if m:
            total = max(1, min(6, int(m.group())))
            return total if oneway != 0 else max(1, total // 2)
    return default


def parse_maxspeed(tags: dict, hw: str) -> float:
    raw = tags.get("maxspeed")
    default = HIGHWAY_PROFILES[hw][0]
    if raw:
        m = re.search(r"\d+", str(raw))
        if m:
            val = float(m.group())
            if 10.0 <= val <= 100.0:
                return val
    return default


def parse_layer(tags: dict) -> int:
    raw = tags.get("layer")
    if raw:
        m = re.match(r"^-?\d+", str(raw).strip())
        if m:
            return int(m.group())
    if tags.get("tunnel") in ("yes", "building_passage"):
        return -1
    if tags.get("bridge") in ("yes", "viaduct"):
        return 1
    return 0


def can_drive(tags: dict) -> tuple[bool, str]:
    hw = tags.get("highway", "")
    if hw not in DRIVABLE_CLASSES:
        return False, "non_road_highway"
    if tags.get("area") == "yes":
        return False, "pedestrian_area"
    if hw == "service" and tags.get("service") in ("parking_aisle", "driveway", "drive-through", "emergency_access"):
        return False, "private_service_type"
    # Exclude dedicated BRTS bus-only corridors
    if tags.get("bus") == "designated" and tags.get("motor_vehicle") in ("no", "psv") or tags.get("access") == "psv":
        return False, "bus_only_brts"
    access = next((tags[k] for k in ("motorcar", "motor_vehicle", "vehicle", "access") if k in tags), "yes")
    if access not in ("yes", "designated", "permissive", "official", "destination"):
        return False, "restricted_access"
    return True, "ok"


def way_direction(tags: dict) -> int | None:
    flag = next((tags[k] for k in ("oneway:motorcar", "oneway:motor_vehicle", "oneway") if k in tags), None)
    if flag == "-1":
        return -1
    if flag in ("yes", "1", "true") or (flag is None and tags.get("junction") in ("roundabout", "circular")):
        return 1
    if flag in (None, "no", "0", "false"):
        return 0
    return None


def simplify_coords(pts: list[list[float]], tol_deg: float = 0.000018) -> list[list[float]]:
    """Douglas-Peucker simplification keeping endpoints exact (~2 m tolerance in display geometry)."""
    if len(pts) < 3:
        return pts
    a, b = pts[0], pts[-1]
    dx, dy = b[0] - a[0], b[1] - a[1]
    denom = dx * dx + dy * dy
    best_i, best_d2 = -1, -1.0
    for i in range(1, len(pts) - 1):
        p = pts[i]
        if denom <= 1e-18:
            d2 = (p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2
        else:
            t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / denom))
            d2 = (p[0] - a[0] - t * dx) ** 2 + (p[1] - a[1] - t * dy) ** 2
        if d2 > best_d2:
            best_d2, best_i = d2, i
    if best_d2 <= tol_deg * tol_deg:
        return [pts[0], pts[-1]]
    return simplify_coords(pts[: best_i + 1], tol_deg)[:-1] + simplify_coords(pts[best_i:], tol_deg)


def import_from_pbf(pbf_path: Path, raw_wards_path: Path) -> tuple[dict, dict, dict, dict]:
    import numpy as np
    import osmium
    from shapely import contains_xy
    from shapely.geometry import Point, shape
    from shapely.ops import unary_union
    from shapely.prepared import prep as prep_geom

    wards_gj = json.loads(raw_wards_path.read_text(encoding="utf8"))
    ward_geoms = []
    ward_features = []
    for feat in wards_gj["features"]:
        g = shape(feat["geometry"]).buffer(0)
        ward_geoms.append(g)
        c = g.centroid
        name = feat.get("properties", {}).get("Name") or "Ward"
        ward_features.append({"name": name, "lon": round(c.x, 6), "lat": round(c.y, 6), "ring": [[round(pt[0], 5), round(pt[1], 5)] for pt in list(g.exterior.coords)[::2]] if g.geom_type == "Polygon" else []})

    amc_poly = unary_union(ward_geoms).buffer(0)
    # 4.0 km routing buffer (~0.038 deg) around simplified AMC boundary captures SP Ring Road, Bopal-Ghuma, Chiloda-Naroda
    buffer_poly = amc_poly.simplify(0.0005, preserve_topology=True).buffer(0.038, quad_segs=4)
    bbox = list(buffer_poly.bounds)
    amc_prep = prep_geom(amc_poly)
    buf_prep = prep_geom(buffer_poly)
    print(f"[import] Boundary ready: AMC area={amc_poly.area * 111.32 * math.cos(math.radians(amc_poly.centroid.y)) * 110.574:.2f} km2, bbox={[round(x,4) for x in bbox]}", flush=True)

    def simplify_geom_rings(geom, tol=0.00025):
        s = geom.simplify(tol, preserve_topology=True)
        polys = list(s.geoms) if s.geom_type == "MultiPolygon" else [s]
        return [[[round(pt[0], 5), round(pt[1], 5)] for pt in p.exterior.coords] for p in polys]

    boundary_doc = {
        "type": "FeatureCollection",
        "metadata": {
            "source": "DataMeet Municipal Spatial Data (Ahmedabad/Wards.geojson)",
            "source_url": "https://github.com/datameet/Municipal_Spatial_Data/blob/master/Ahmedabad/Wards.geojson",
            "license": "CC BY 4.0",
            "vintage": "2016-08-12 (48-ward pre-2020 AMC boundary)",
            "area_km2": round(amc_poly.area * (111.32 * math.cos(math.radians(amc_poly.centroid.y))) * 110.574, 2),
            "buffer_deg": 0.038,
            "buffer_km_approx": 4.0,
            "boundary_uncertainty": "Does not include the June 2020 AMC expansion (Bopal-Ghuma and parts of Chiloda-Naroda, ~39 km2). The 4 km routing buffer ensures those expanded corridors remain routable.",
        },
        "amc_rings": simplify_geom_rings(amc_poly),
        "buffer_rings": simplify_geom_rings(buffer_poly),
        "wards": ward_features,
    }

    with osmium.io.Reader(str(pbf_path)) as reader:
        hdr = reader.header()
        stamp = hdr.get("osmosis_replication_timestamp") or "unknown"
        seq = hdr.get("osmosis_replication_sequence_number") or "unknown"

    exclusion_counts = collections.Counter()
    ways = {}
    coords = {}
    places = {}
    hospitals_raw = []
    water_ways = {}
    restrictions = []
    unsupported_restrictions = collections.Counter()
    w, s, e, n = bbox

    # Pass 1: fast bounding-box node scan (no flex_mem overhead; reads node coords directly from PBF)
    bbox_coords = {}
    for obj in osmium.FileProcessor(str(pbf_path)).with_filter(osmium.filter.EntityFilter(osmium.osm.NODE)):
        if not obj.location.valid():
            continue
        lon, lat = obj.location.lon, obj.location.lat
        if not (w <= lon <= e and s <= lat <= n):
            continue
        bbox_coords[obj.id] = [round(lon, 6), round(lat, 6)]
        if obj.tags:
            tags = {t.k: t.v for t in obj.tags}
            if tags.get("place") in ("city", "town", "suburb", "neighbourhood", "quarter", "village"):
                nm = tags.get("name:en") or tags.get("name")
                if nm and buf_prep.contains(Point(lon, lat)):
                    places[obj.id] = {
                        "osm_node": obj.id,
                        "name": nm,
                        "name_gu": tags.get("name:gu"),
                        "place": tags.get("place"),
                        "lon": round(lon, 6),
                        "lat": round(lat, 6),
                    }
            if (tags.get("amenity") == "hospital" or tags.get("healthcare") == "hospital") and (tags.get("name:en") or tags.get("name")):
                if buf_prep.contains(Point(lon, lat)):
                    hospitals_raw.append({
                        "osm_id": f"node/{obj.id}",
                        "name": tags.get("name:en") or tags.get("name"),
                        "name_gu": tags.get("name:gu"),
                        "lon": round(lon, 6),
                        "lat": round(lat, 6),
                    })
    print(f"[import] Node bbox scan complete: {len(bbox_coords)} nodes in bbox, {len(places)} places, {len(hospitals_raw)} point hospitals", flush=True)

    # Pass 2: C++-filtered ways & turn-restriction relations resolved against bbox_coords
    for obj in (
        osmium.FileProcessor(str(pbf_path))
        .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY | osmium.osm.RELATION))
        .with_filter(osmium.filter.KeyFilter("highway", "waterway", "amenity", "healthcare", "type"))
    ):
        if obj.is_way():
            nrefs = [n.ref for n in obj.nodes if n.ref in bbox_coords]
            if len(nrefs) < 2:
                continue
            tags = {t.k: t.v for t in obj.tags if t.k in KEEP_WAY_TAGS}
            hw_ok, hw_reason = can_drive(tags)
            is_water = tags.get("waterway") == "river" or (tags.get("natural") == "water" and tags.get("water") == "river")
            is_hosp = (tags.get("amenity") == "hospital" or tags.get("healthcare") == "hospital") and bool(tags.get("name:en") or tags.get("name"))
            if not hw_ok and not is_water and not is_hosp:
                if "highway" in tags:
                    exclusion_counts[hw_reason] += 1
                continue
            if hw_ok and way_direction(tags) is None:
                exclusion_counts["unsupported_oneway"] += 1
                continue
            sample_pts = [bbox_coords[nrefs[0]], bbox_coords[nrefs[len(nrefs) // 2]], bbox_coords[nrefs[-1]]]
            if is_water:
                if any(buf_prep.contains(Point(pt[0], pt[1])) for pt in sample_pts):
                    water_ways[obj.id] = {"tags": tags, "nodes": nrefs}
                    for nid in nrefs:
                        coords[nid] = bbox_coords[nid]
                continue
            if is_hosp:
                cx = sum(bbox_coords[nid][0] for nid in nrefs) / len(nrefs)
                cy = sum(bbox_coords[nid][1] for nid in nrefs) / len(nrefs)
                if buf_prep.contains(Point(cx, cy)):
                    hospitals_raw.append({
                        "osm_id": f"way/{obj.id}",
                        "name": tags.get("name:en") or tags.get("name"),
                        "name_gu": tags.get("name:gu"),
                        "lon": round(cx, 6),
                        "lat": round(cy, 6),
                    })
                continue
            if not any(buf_prep.contains(Point(pt[0], pt[1])) for pt in sample_pts):
                exclusion_counts["outside_buffer"] += 1
                continue
            ways[obj.id] = {"tags": tags, "nodes": nrefs}
            for nid in nrefs:
                coords[nid] = bbox_coords[nid]
        elif obj.is_relation():
            tags = {t.k: t.v for t in obj.tags}
            if tags.get("type") != "restriction":
                continue
            exc = (tags.get("except") or "").lower()
            if "motorcar" in exc or "motor_vehicle" in exc:
                unsupported_restrictions["exempted_for_motor"] += 1
                continue
            if any(k.endswith(":conditional") for k in tags):
                unsupported_restrictions["conditional_time_restriction"] += 1
                continue
            rtype = tags.get("restriction:motorcar") or tags.get("restriction:motor_vehicle") or tags.get("restriction") or ""
            if not rtype:
                continue
            froms = [m.ref for m in obj.members if m.role == "from" and m.type == "w"]
            tos = [m.ref for m in obj.members if m.role == "to" and m.type == "w"]
            vias_n = [m.ref for m in obj.members if m.role == "via" and m.type == "n"]
            vias_w = [m.ref for m in obj.members if m.role == "via" and m.type == "w"]
            if vias_w:
                unsupported_restrictions["via_way_restriction"] += 1
                continue
            if len(froms) == 1 and len(tos) == 1 and len(vias_n) == 1:
                restrictions.append({
                    "rel_id": obj.id,
                    "kind": rtype,
                    "from_way": froms[0],
                    "via_node": vias_n[0],
                    "to_way": tos[0],
                })
            else:
                unsupported_restrictions["complex_restriction_members"] += 1
    print(f"[import] Way/relation pass complete: {len(ways)} ways, {len(coords)} coords, {len(hospitals_raw)} hospitals", flush=True)

    node_ids_list = list(coords.keys())
    if node_ids_list:
        pts_arr = np.array([coords[nid] for nid in node_ids_list], dtype=float)
        in_amc_flags = contains_xy(amc_poly, pts_arr[:, 0], pts_arr[:, 1])
        node_amc = {nid: bool(flag) for nid, flag in zip(node_ids_list, in_amc_flags)}
    else:
        node_amc = {}
    print(f"[import] Vectorized AMC boundary classification complete", flush=True)

    # Filter restrictions to ways & nodes actually inside our extracted network
    kept_restrictions = [
        r for r in restrictions
        if r["from_way"] in ways and r["to_way"] in ways and r["via_node"] in coords
    ]

    excerpt = {
        "nodes": coords,
        "node_amc": node_amc,
        "ways": ways,
        "water_ways": water_ways,
        "places": places,
        "hospitals": hospitals_raw,
        "restrictions": kept_restrictions,
        "audit": {
            "excluded_ways": dict(exclusion_counts),
            "unsupported_restrictions": dict(unsupported_restrictions),
            "supported_restrictions_extracted": len(kept_restrictions),
        },
    }

    pbf_sha = hashlib.sha256(pbf_path.read_bytes()).hexdigest()
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
        gz.write((json.dumps(excerpt, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf8"))
    compressed = buf.getvalue()

    manifest = {
        "dataset_version": DATASET_VERSION,
        "source": "OpenStreetMap France Gujarat PBF + DataMeet Ahmedabad Wards (2016)",
        "source_url": "https://download.openstreetmap.fr/extracts/asia/india/gujarat.osm.pbf",
        "osm_replication_timestamp": stamp,
        "osm_replication_sequence": seq,
        "regional_pbf_sha256": pbf_sha,
        "regional_pbf_bytes": pbf_path.stat().st_size,
        "excerpt": PINNED_EXCERPT.name,
        "excerpt_sha256": hashlib.sha256(compressed).hexdigest(),
        "excerpt_bytes": len(compressed),
        "excerpt_node_count": len(coords),
        "excerpt_way_count": len(ways),
        "boundary": boundary_doc["metadata"],
        "attribution": ATTRIBUTION,
        "license": "ODbL 1.0 (OSM) + CC BY 4.0 (DataMeet Wards)",
    }
    return excerpt, compressed, boundary_doc, manifest


def build_city_from_excerpt(excerpt: dict, boundary_doc: dict, manifest: dict) -> dict:
    """Build the common citywide routing & rendering graph using pure Python stdlib."""
    coords = {int(k): v for k, v in excerpt["nodes"].items()}
    node_amc = {int(k): v for k, v in excerpt.get("node_amc", {}).items()}
    ways = {int(k): v for k, v in excerpt["ways"].items()}

    # 1. Build atomic consecutive OSM segments
    node_degree = collections.Counter()
    raw_edges = []
    seen_pair = {}
    for wid, way in sorted(ways.items()):
        tags = way["tags"]
        hw = tags["highway"]
        orient = way_direction(tags)
        if orient is None:
            continue
        lanes = parse_lanes(tags, hw, orient)
        spd = parse_maxspeed(tags, hw)
        layer = parse_layer(tags)
        bridge = tags.get("bridge") in ("yes", "viaduct")
        tunnel = tags.get("tunnel") in ("yes", "building_passage")
        name = tags.get("name:en") or tags.get("name") or tags.get("ref") or "Unnamed road"
        name_gu = tags.get("name:gu")
        ref = tags.get("ref")
        wnodes = way["nodes"]
        for a, b in zip(wnodes, wnodes[1:]):
            if a == b or a not in coords or b not in coords:
                continue
            km = distance_km(tuple(coords[a]), tuple(coords[b]))
            if km <= 0:
                continue
            ek = (a, b) if a < b else (b, a)
            fwd, bwd = (orient >= 0), (orient <= 0)
            if ek != (a, b):
                fwd, bwd = bwd, fwd
            if ek in seen_pair:
                old = raw_edges[seen_pair[ek]]
                old["fwd"] |= fwd
                old["bwd"] |= bwd
                continue
            seen_pair[ek] = len(raw_edges)
            raw_edges.append({
                "ek": ek,
                "a": ek[0],
                "b": ek[1],
                "fwd": fwd,
                "bwd": bwd,
                "wid": wid,
                "hw": hw,
                "name": name,
                "name_gu": name_gu,
                "ref": ref,
                "lanes": lanes,
                "speed": spd,
                "layer": layer,
                "bridge": bridge,
                "tunnel": tunnel,
                "km": km,
            })
            node_degree[ek[0]] += 1
            node_degree[ek[1]] += 1

    # 2. Largest weakly connected component check (audit disconnected pockets)
    adj_undir = collections.defaultdict(list)
    for ei, e in enumerate(raw_edges):
        adj_undir[e["a"]].append((e["b"], ei))
        adj_undir[e["b"]].append((e["a"], ei))

    seen_nodes = set()
    components = []
    for n in adj_undir:
        if n in seen_nodes:
            continue
        comp_nodes = set()
        stack = [n]
        seen_nodes.add(n)
        while stack:
            cur = stack.pop()
            comp_nodes.add(cur)
            for nb, _ in adj_undir[cur]:
                if nb not in seen_nodes:
                    seen_nodes.add(nb)
                    stack.append(nb)
        components.append(comp_nodes)

    components.sort(key=len, reverse=True)
    main_nodes = components[0] if components else set()
    kept_edge_indices = [i for i, e in enumerate(raw_edges) if e["a"] in main_nodes and e["b"] in main_nodes]
    excluded_disconnected_edges = len(raw_edges) - len(kept_edge_indices)

    # 3. Contract degree-2 chains while preserving junctions, attribute/direction/layer changes, and restriction endpoints
    restriction_nodes = {r["via_node"] for r in excerpt.get("restrictions", [])}
    adj_main = collections.defaultdict(list)
    for ei in kept_edge_indices:
        e = raw_edges[ei]
        adj_main[e["a"]].append(ei)
        adj_main[e["b"]].append(ei)

    def edge_sig(e: dict, a: int, b: int) -> tuple:
        dir_ab = (e["fwd"], e["bwd"]) if (a < b) else (e["bwd"], e["fwd"])
        return (e["name"], e["hw"], e["layer"], e["bridge"], e["tunnel"], e["lanes"], dir_ab, node_amc.get(a, False))

    keep_nodes = set(restriction_nodes)
    for n, eids in adj_main.items():
        if len(eids) != 2:
            keep_nodes.add(n)
            continue
        e0, e1 = raw_edges[eids[0]], raw_edges[eids[1]]
        n0 = e0["b"] if e0["a"] == n else e0["a"]
        n1 = e1["b"] if e1["a"] == n else e1["a"]
        if edge_sig(e0, n0, n) != edge_sig(e1, n, n1):
            keep_nodes.add(n)

    # Walk chains from keep_nodes
    visited_ei = set()
    contracted = []
    for start in sorted(keep_nodes):
        for ei in adj_main.get(start, ()):
            if ei in visited_ei:
                continue
            e = raw_edges[ei]
            nxt = e["b"] if e["a"] == start else e["a"]
            path_nodes = [start, nxt]
            path_edges = [ei]
            visited_ei.add(ei)
            chain_km = e["km"]
            while nxt not in keep_nodes and chain_km < 0.9:
                cands = [nei for nei in adj_main[nxt] if nei not in visited_ei]
                if len(cands) != 1:
                    break
                nei = cands[0]
                ne = raw_edges[nei]
                nnxt = ne["b"] if ne["a"] == nxt else ne["a"]
                visited_ei.add(nei)
                path_nodes.append(nnxt)
                path_edges.append(nei)
                chain_km += ne["km"]
                nxt = nnxt
            if path_nodes[0] == path_nodes[-1]:
                # Keep self-loop split at midpoint so graph remains simple (a != b)
                mid = len(path_nodes) // 2
                if mid >= 1 and mid < len(path_nodes) - 1:
                    keep_nodes.add(path_nodes[mid])
                    contracted.append((path_nodes[: mid + 1], path_edges[:mid]))
                    contracted.append((path_nodes[mid:], path_edges[mid:]))
                    continue
            contracted.append((path_nodes, path_edges))

    # Any untouched isolated cycles
    for ei in kept_edge_indices:
        if ei not in visited_ei:
            e = raw_edges[ei]
            visited_ei.add(ei)
            contracted.append(([e["a"], e["b"]], [ei]))

    # 4. Build final node & link tables with local projection
    bounds = [
        min(c[0] for c in coords.values()),
        min(c[1] for c in coords.values()),
        max(c[0] for c in coords.values()),
        max(c[1] for c in coords.values()),
    ]
    w, s, e_lon, n_lat = bounds
    cos_lat = math.cos(math.radians((s + n_lat) / 2.0))
    width, height = 2400.0, 2000.0
    scale = min(width / ((e_lon - w) * cos_lat), height / (n_lat - s))

    def project(pt):
        return [
            round(width / 2.0 + (pt[0] - (w + e_lon) / 2.0) * cos_lat * scale, 2),
            round(height / 2.0 - (pt[1] - (s + n_lat) / 2.0) * scale, 2),
        ]

    final_nodes_map = {}
    links = []
    way_to_links = collections.defaultdict(list)
    total_directed_edges = 0
    total_km_all = 0.0

    def ensure_node(osm_id: int) -> str:
        if osm_id not in final_nodes_map:
            lon, lat = coords[osm_id]
            x, y = project((lon, lat))
            final_nodes_map[osm_id] = {
                "id": f"n_{osm_id}",
                "osm_node": osm_id,
                "name": "Road junction",
                "kind": "junction",
                "lon": lon,
                "lat": lat,
                "x": x,
                "y": y,
                "in_amc": bool(node_amc.get(osm_id, False)),
                "population_weight": 0.0,
            }
        return final_nodes_map[osm_id]["id"]

    for idx, (pnodes, pedges) in enumerate(contracted):
        if pnodes[0] == pnodes[-1]:
            continue
        segs = [raw_edges[ei] for ei in pedges]
        first = segs[0]
        # Check directional permissions along chain
        fwd_ok = all((s["fwd"] if (a < b) else s["bwd"]) for s, a, b in zip(segs, pnodes, pnodes[1:]))
        bwd_ok = all((s["bwd"] if (a < b) else s["fwd"]) for s, a, b in zip(segs, pnodes, pnodes[1:]))
        if not fwd_ok and not bwd_ok:
            continue
        if not fwd_ok and bwd_ok:
            pnodes = list(reversed(pnodes))
            segs = list(reversed(segs))
            fwd_ok, bwd_ok = True, False
        direction = "both" if (fwd_ok and bwd_ok) else "a_to_b"
        if direction == "both":
            total_directed_edges += 2
        else:
            total_directed_edges += 1

        km = sum(s["km"] for s in segs)
        total_km_all += km
        hw = first["hw"]
        prof = HIGHWAY_PROFILES[hw]
        lanes = min(s["lanes"] for s in segs)
        spd = min(s["speed"] for s in segs)
        cap_vpm = round(lanes * prof[1], 2)
        kind = "bridge" if first["bridge"] else ("underpass" if first["tunnel"] else ("ramp" if hw.endswith("_link") else ("service" if hw == "service" else "road")))
        if first["bridge"] and first["layer"] > 0 and "bridge" not in first["name"].lower():
            kind = "flyover"

        wids = list(dict.fromkeys(s["wid"] for s in segs))
        lid = f"e_{idx}_{pnodes[0]}_{pnodes[-1]}"
        raw_lonlats = [coords[n] for n in pnodes]
        simp_lonlats = simplify_coords(raw_lonlats)
        mid_lonlats = simp_lonlats[1:-1]
        mid_xy = [project(pt) for pt in mid_lonlats]
        in_amc = any(node_amc.get(n, False) for n in pnodes)

        link_name = first["name"]
        group_id = None
        aliases = []
        for wid in wids:
            if wid in EXPLICIT_BRIDGE_WAYS:
                gid, en_name, gal, is_br = EXPLICIT_BRIDGE_WAYS[wid]
                group_id = gid
                if link_name == "Unnamed road":
                    link_name = en_name
                aliases = list(gal)
                if is_br:
                    kind = "bridge"
                break

        if group_id is None:
            low_name = link_name.lower()
            is_bridge_like = ("bridge" in low_name or "flyover" in low_name or "pul" in low_name or kind in ("bridge", "flyover"))
            if is_bridge_like:
                for gid, gname, gal in BRIDGE_ALIASES:
                    if gname.lower() in low_name or any(al.lower() in low_name for al in gal):
                        group_id = gid
                        aliases = gal
                        break

        link_obj = {
            "id": lid,
            "a": ensure_node(pnodes[0]),
            "b": ensure_node(pnodes[-1]),
            "name": link_name,
            "highway": hw,
            "kind": kind,
            "direction": direction,
            "lanes": lanes,
            "layer": first["layer"],
            "length_km": round(km, 5),
            "speed_kph": round(spd, 1),
            "capacity_vpm": cap_vpm,
            "exposure": prof[3],
            "in_amc": in_amc,
            "points": mid_xy,
            "lonlat_points": mid_lonlats,
            "osm_way_ids": wids,
        }
        if first["name_gu"]:
            link_obj["name_gu"] = first["name_gu"]
        if first["ref"]:
            link_obj["ref"] = first["ref"]
        if group_id:
            link_obj["group_id"] = group_id
            link_obj["aliases"] = aliases

        links.append(link_obj)
        for wid in wids:
            way_to_links[wid].append((lid, pnodes[0], pnodes[-1]))

    # 5. Map turn restrictions onto contracted links
    turn_restrictions = []
    for r in excerpt.get("restrictions", []):
        if r["via_node"] not in final_nodes_map:
            continue
        via_id = f"n_{r['via_node']}"
        from_cands = [lid for lid, u, v in way_to_links.get(r["from_way"], ()) if u == r["via_node"] or v == r["via_node"]]
        to_cands = [lid for lid, u, v in way_to_links.get(r["to_way"], ()) if u == r["via_node"] or v == r["via_node"]]
        for fl in from_cands:
            for tl in to_cands:
                turn_restrictions.append({
                    "via_node": via_id,
                    "from_link": fl,
                    "to_link": tl,
                    "kind": r["kind"],
                    "osm_relation": r["rel_id"],
                })

    # 6. Snap major arterial junctions using spatial grid index for Hospitals & AMC Ward / Buffer Zones
    major_node_ids = set()
    for l in links:
        if l["highway"] in ("trunk", "primary", "secondary", "tertiary"):
            major_node_ids.add(int(l["a"][2:]))
            major_node_ids.add(int(l["b"][2:]))
    major_nodes = sorted(major_node_ids) if major_node_ids else sorted(final_nodes_map.keys())
    cell_deg = 0.015
    node_grid = collections.defaultdict(list)
    for nid in major_nodes:
        nlon, nlat = coords[nid]
        node_grid[(int(nlon // cell_deg), int(nlat // cell_deg))].append(nid)

    def in_rings(pt_lon: float, pt_lat: float, rings: list[list[list[float]]]) -> bool:
        for ring in rings:
            inside = False
            for a, b in zip(ring, ring[1:]):
                if (a[1] > pt_lat) != (b[1] > pt_lat):
                    at_x = a[0] + (b[0] - a[0]) * (pt_lat - a[1]) / (b[1] - a[1])
                    if pt_lon < at_x:
                        inside = not inside
            if inside:
                return True
        return False

    def snap_to_node(lon: float, lat: float, max_km: float = 1.2, require_rings=None) -> int | None:
        gx, gy = int(lon // cell_deg), int(lat // cell_deg)
        rad = max(1, int(math.ceil(max_km / 1.4)))
        cands = []
        for dx in range(-rad, rad + 1):
            for dy in range(-rad, rad + 1):
                cands.extend(node_grid.get((gx + dx, gy + dy), ()))
        if not cands:
            cands = major_nodes
        best = None
        for nid in cands:
            pt = coords[nid]
            if require_rings is not None and not in_rings(pt[0], pt[1], require_rings):
                continue
            d = distance_km((lon, lat), tuple(pt))
            if best is None or d < best[0]:
                best = (d, nid)
        return best[1] if (best and best[0] <= max_km) else None

    hospitals = []
    seen_hosp_nodes = set()
    for h in excerpt.get("hospitals", []):
        snapped = snap_to_node(h["lon"], h["lat"], max_km=0.8)
        if snapped is None or snapped in seen_hosp_nodes:
            continue
        seen_hosp_nodes.add(snapped)
        nid_str = f"n_{snapped}"
        final_nodes_map[snapped]["kind"] = "hospital"
        final_nodes_map[snapped]["name"] = h["name"]
        hospitals.append({
            "id": h["osm_id"],
            "name": h["name"],
            "name_gu": h.get("name_gu"),
            "node_id": nid_str,
            "lon": final_nodes_map[snapped]["lon"],
            "lat": final_nodes_map[snapped]["lat"],
            "x": final_nodes_map[snapped]["x"],
            "y": final_nodes_map[snapped]["y"],
        })

    # Snap 48 AMC ward centroids (+ outer buffer ring centroids) as distributed citywide TAZs
    zones = []
    seen_zone_nodes = set()
    for wi, ward in enumerate(boundary_doc.get("wards", [])):
        snapped = snap_to_node(ward["lon"], ward["lat"], max_km=1.5)
        if snapped is None or snapped in seen_zone_nodes:
            continue
        seen_zone_nodes.add(snapped)
        nid_str = f"n_{snapped}"
        final_nodes_map[snapped]["population_weight"] = 100.0
        if final_nodes_map[snapped]["kind"] == "junction":
            final_nodes_map[snapped]["kind"] = "district"
            final_nodes_map[snapped]["name"] = ward["name"].title()
        zones.append({
            "id": f"ward_{wi+1}",
            "name": ward["name"].title(),
            "node_id": nid_str,
            "weight": 100.0,
            "in_amc": True,
        })

    # Add 8 outer buffer highway gates (N, NE, E, SE, S, SW, W, NW)
    cx = (w + e_lon) / 2.0
    cy = (s + n_lat) / 2.0
    for gi, (gx, gy, gname) in enumerate([
        (cx, n_lat - 0.020, "North Gate (Gandhinagar/Chandkheda)"),
        (e_lon - 0.045, n_lat - 0.045, "Northeast Gate (Chiloda NH48)"),
        (e_lon - 0.020, cy, "East Gate (Odhav/Ring Road)"),
        (e_lon - 0.045, s + 0.045, "Southeast Gate (Hathijan/Expressway)"),
        (cx, s + 0.020, "South Gate (Narol/Kheda NH48)"),
        (w + 0.045, s + 0.045, "Southwest Gate (Sarkhej/Changodar)"),
        (w + 0.020, cy, "West Gate (Bopal/Sanand)"),
        (w + 0.045, n_lat - 0.045, "Northwest Gate (Gota/Vaishnodevi)"),
    ]):
        snapped = snap_to_node(gx, gy, max_km=4.5, require_rings=boundary_doc["buffer_rings"])
        if snapped is not None and snapped not in seen_zone_nodes:
            seen_zone_nodes.add(snapped)
            nid_str = f"n_{snapped}"
            final_nodes_map[snapped]["population_weight"] = 120.0
            zones.append({"id": f"gate_{gi+1}", "name": gname, "node_id": nid_str, "weight": 120.0, "in_amc": False})

    # Project river context lines and boundary polygons
    river_lines = []
    for wid, rw in excerpt.get("water_ways", {}).items():
        pts = [project(coords[n]) for n in rw["nodes"] if n in coords]
        if len(pts) >= 2:
            river_lines.append(pts)

    places = []
    for p in excerpt.get("places", {}).values():
        px, py = project((p["lon"], p["lat"]))
        places.append({**p, "x": px, "y": py})

    amc_rings_xy = [[project(pt) for pt in ring] for ring in boundary_doc["amc_rings"]]
    buffer_rings_xy = [[project(pt) for pt in ring] for ring in boundary_doc["buffer_rings"]]

    nodes_list = sorted(final_nodes_map.values(), key=lambda n: n["id"])
    build_audit = {
        "osm_ways_imported": len(ways),
        "displayed_road_segments": len(links),
        "directed_routing_edges": total_directed_edges,
        "graph_nodes": len(nodes_list),
        "road_km_centerline": round(total_km_all, 2),
        "selectable_segments_pct": 100.0,
        "hospitals_mapped": len(hospitals),
        "zones_mapped": len(zones),
        "places_mapped": len(places),
        "excluded_disconnected_atomic_edges": excluded_disconnected_edges,
        **excerpt.get("audit", {}),
    }

    city_payload = {
        "id": "ahmedabad_citywide",
        "name": "Ahmedabad",
        "dataset_version": DATASET_VERSION,
        "scope": "Ahmedabad Municipal Corporation (AMC) + ~4 km routing buffer",
        "nodes": nodes_list,
        "links": links,
        "turn_restrictions": turn_restrictions,
        "zones": zones,
        "hospitals": hospitals,
        "places": sorted(places, key=lambda p: p["name"]),
        "map": {
            "width": width,
            "height": height,
            "bbox_lon_lat": [round(x, 6) for x in bounds],
            "amc_rings": amc_rings_xy,
            "buffer_rings": buffer_rings_xy,
            "amc_rings_lonlat": boundary_doc["amc_rings"],
            "buffer_rings_lonlat": boundary_doc["buffer_rings"],
            "river_lines": river_lines,
            "attribution": ATTRIBUTION,
        },
        "provenance": {
            "map_source": manifest["source"],
            "map_date": manifest["osm_replication_timestamp"],
            "license": manifest["license"],
            "source_sha256": manifest["excerpt_sha256"],
            "boundary": boundary_doc["metadata"],
            "build_audit": build_audit,
        },
    }
    city_sha = hashlib.sha256(json.dumps(city_payload, sort_keys=True, separators=(",", ":")).encode("utf8")).hexdigest()
    city_payload["provenance"]["city_sha256"] = city_sha
    return city_payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--import-pbf", type=Path, help="Path to Gujarat .osm.pbf")
    parser.add_argument("--wards", type=Path, default=RAW_DIR / "datameet_wards.geojson")
    parser.add_argument("--output", type=Path, default=OUTPUT_CITY)
    args = parser.parse_args()

    if args.import_pbf:
        excerpt, compressed, boundary_doc, manifest = import_from_pbf(args.import_pbf, args.wards)
        PINNED_EXCERPT.write_bytes(compressed)
        PINNED_BOUNDARY.write_text(json.dumps(boundary_doc, separators=(",", ":"), ensure_ascii=False), encoding="utf8")
        MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    else:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf8"))
        compressed = PINNED_EXCERPT.read_bytes()
        if hashlib.sha256(compressed).hexdigest() != manifest["excerpt_sha256"]:
            raise ValueError("Pinned OSM excerpt failed SHA-256 verification.")
        excerpt = json.loads(gzip.decompress(compressed).decode("utf8"))
        boundary_doc = json.loads(PINNED_BOUNDARY.read_text(encoding="utf8"))

    city = build_city_from_excerpt(excerpt, boundary_doc, manifest)
    out_bytes = (json.dumps(city, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf8")
    with tempfile.NamedTemporaryFile(dir=args.output.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        tmp.write(out_bytes)
    tmp_path.replace(args.output)
    # Also write gzip copy for fast static serving / archival
    gz_out = args.output.with_suffix(".json.gz")
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
        gz.write(out_bytes)
    gz_out.write_bytes(buf.getvalue())
    print("Built citywide graph:", json.dumps(city["provenance"]["build_audit"], indent=2))
    print(f"JSON size: {len(out_bytes)/1048576:.2f} MiB | GZ size: {len(buf.getvalue())/1048576:.2f} MiB")


if __name__ == "__main__":
    main()
