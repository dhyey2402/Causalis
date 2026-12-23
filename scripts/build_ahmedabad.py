"""Build the Ahmedabad exercise network from a pinned OpenStreetMap extract.

The ordinary build uses only the standard library. The optional PBF ingestion
step needs pyosmium. See docs/GEOGRAPHY.md for provenance and conventions.
"""

from __future__ import annotations

import argparse
import collections
import gzip
import hashlib
import heapq
import io
import json
import math
import tempfile
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "ahmedabad"
SCENARIO = DATA / "scenario.json"
SOURCE = DATA / "osm-corridor.json.gz"
MANIFEST = DATA / "source.json"
OUTPUT = ROOT / "data" / "city.json"
SOURCE_URL = "https://download.openstreetmap.fr/extracts/asia/india/gujarat.osm.pbf"
ATTRIBUTION = "© OpenStreetMap contributors"
COPYRIGHT = "https://www.openstreetmap.org/copyright"
LICENSE = "https://opendatacommons.org/licenses/odbl/1-0/"
MAJOR = {"primary", "secondary", "tertiary"}
ROAD_CLASSES = MAJOR | {"unclassified", "residential", "living_street"}
KEEP_TAGS = {
    "name",
    "name:en",
    "highway",
    "bridge",
    "water",
    "waterway",
    "natural",
    "motor_vehicle",
    "motorcar",
    "vehicle",
    "access",
    "oneway",
    "oneway:motor_vehicle",
    "oneway:motorcar",
    "junction",
    "area",
    "place",
    "amenity",
    "healthcare",
}
EARTH_KM = 6371.0088
DIMENSIONS = (1000, 640)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def json_bytes(item):
    return (json.dumps(item, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def in_box(point, bbox):
    x, y = point
    w, s, e, n = bbox
    return w <= x <= e and s <= y <= n


def road_class(tags):
    return tags.get("highway", "").removesuffix("_link")


def can_drive(tags):
    road = road_class(tags)
    access = next(
        (tags[k] for k in ("motorcar", "motor_vehicle", "vehicle", "access") if k in tags), "yes"
    )
    return (
        road in ROAD_CLASSES
        and tags.get("area") != "yes"
        and access in {"yes", "designated", "permissive", "official"}
    )


def way_direction(tags):
    flag = next(
        (tags[k] for k in ("oneway:motorcar", "oneway:motor_vehicle", "oneway") if k in tags), None
    )
    if flag == "-1":
        return -1
    if flag in {"yes", "1", "true"} or (
        flag is None and tags.get("junction") in {"roundabout", "circular"}
    ):
        return 1
    if flag in {None, "no", "0", "false"}:
        return 0
    # Reversible, alternating and exceptional traffic orders need timed rules.
    return None


def extract(pbf, spec):
    """Produce a redistributable attributed excerpt, including full source ways.

    The road graph is clipped again during the build, at both ends of each
    consecutive OSM node pair. The context-line clip can interpolate at edges.
    """
    try:
        import osmium
    except ImportError as exc:
        raise SystemExit("PBF import needs the optional osmium==4.3.2 package.") from exc
    bbox = spec["bbox_lon_lat"]
    kept_nodes = {anchor["place_node"] for anchor in spec["anchors"] if "place_node" in anchor}
    kept_ways = {anchor["facility_way"] for anchor in spec["anchors"] if "facility_way" in anchor}
    kept_ways.update((spec["water_area_way"], spec["water_line_way"], spec["excluded_pedestrian_way"]))
    kept_ways.update(w for bridge in spec["crossings"] for w in bridge["ways"])
    points, ways, places = {}, {}, {}

    class Handler(osmium.SimpleHandler):
        def node(self, node):
            if node.id in kept_nodes:
                points[node.id] = [node.location.lon, node.location.lat]
                places[node.id] = {t.k: t.v for t in node.tags if t.k in KEEP_TAGS}

        def way(self, way):
            forced = way.id in kept_ways
            if not forced and road_class(way.tags) not in ROAD_CLASSES:
                return
            vertices = way.nodes
            if not vertices or not vertices[0].location.valid():
                return
            if not forced and not any(
                v.location.valid() and in_box((v.lon, v.lat), bbox) for v in vertices
            ):
                return
            if not all(v.location.valid() for v in vertices):
                raise ValueError(f"Missing geometry in OSM way {way.id}")
            tags = {t.k: t.v for t in way.tags if t.k in KEEP_TAGS}
            if not forced and not can_drive(tags):
                return
            ways[way.id] = {"tags": tags, "nodes": [v.ref for v in vertices]}
            for vertex in vertices:
                points[vertex.ref] = [vertex.lon, vertex.lat]

    with osmium.io.Reader(str(pbf)) as reader:
        header = reader.header()
        stamp = header.get("osmosis_replication_timestamp")
        sequence = header.get("osmosis_replication_sequence_number")
    if not stamp:
        raise ValueError("PBF is missing its source replication timestamp")
    Handler().apply_file(str(pbf), locations=True, idx="flex_mem")
    if kept_nodes.difference(places) or kept_ways.difference(ways):
        raise ValueError(
            "One or more referenced map objects changed. Review this snapshot before importing."
        )
    excerpt = {"nodes": points, "ways": ways, "places": places}
    # CPython's gzip header can expose a platform-specific OS byte. GzipFile
    # writes a reproducible header without embedding filename or modification time.
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0) as target:
        target.write(json_bytes(excerpt))
    compressed = buffer.getvalue()
    manifest = {
        "source": "OpenStreetMap France regional extract, Gujarat",
        "source_url": SOURCE_URL,
        "osm_replication_timestamp": stamp,
        "osm_replication_sequence": sequence,
        "regional_pbf_sha256": sha256(pbf),
        "regional_pbf_bytes": pbf.stat().st_size,
        "excerpt": SOURCE.name,
        "excerpt_sha256": hashlib.sha256(compressed).hexdigest(),
        "excerpt_bytes": len(compressed),
        "excerpt_node_count": len(points),
        "excerpt_way_count": len(ways),
        "attribution": ATTRIBUTION,
        "copyright_url": COPYRIGHT,
        "license": "ODbL 1.0",
        "license_url": LICENSE,
    }
    return excerpt, compressed, manifest


def distance(p, q):
    lon1, lat1, lon2, lat2 = map(math.radians, (*p, *q))
    a = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_KM * math.asin(math.sqrt(min(1, a)))


def point_line_distance(p, a, b):
    """Squared Euclidean distance to a line segment, in input coordinates."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    if not dx and not dy:
        return (p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2
    t = min(1, max(0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return (p[0] - a[0] - t * dx) ** 2 + (p[1] - a[1] - t * dy) ** 2


def clip_segment(a, b, box):
    w, s, e, n = box
    dx, dy = b[0] - a[0], b[1] - a[1]
    start, end = 0.0, 1.0
    for p, q in ((-dx, a[0] - w), (dx, e - a[0]), (-dy, a[1] - s), (dy, n - a[1])):
        if not p and q < 0:
            return None
        if p < 0:
            start = max(start, q / p)
        elif p > 0:
            end = min(end, q / p)
        if start > end:
            return None
    return [(a[0] + start * dx, a[1] + start * dy), (a[0] + end * dx, a[1] + end * dy)]


def clip_line(points, box):
    sections = []
    for a, b in zip(points, points[1:]):
        part = clip_segment(a, b, box)
        if part and part[0] != part[1]:
            if (
                sections
                and abs(sections[-1][-1][0] - part[0][0]) < 1e-9
                and abs(sections[-1][-1][1] - part[0][1]) < 1e-9
            ):
                sections[-1].append(part[1])
            else:
                sections.append(part)
    return sections


def clip_ring(points, box):
    """Sutherland–Hodgman clipping for the single selected river exterior."""
    pts = list(points[:-1] if points[0] == points[-1] else points)
    for axis, bound, sign in ((0, box[0], 1), (1, box[1], 1), (0, box[2], -1), (1, box[3], -1)):
        out = []
        for a, b in zip(pts[-1:] + pts[:-1], pts):
            inside_a = sign * (a[axis] - bound) >= 0
            inside_b = sign * (b[axis] - bound) >= 0
            if inside_a != inside_b:
                t = (bound - a[axis]) / (b[axis] - a[axis])
                out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
            if inside_b:
                out.append(b)
        pts = out
    return pts + pts[:1]


def map_projection(box):
    w, s, e, n = box
    ratio = math.cos(math.radians((s + n) / 2))
    scale = min(DIMENSIONS[0] / ((e - w) * ratio), DIMENSIONS[1] / (n - s))

    def project(p):
        return [
            round(DIMENSIONS[0] / 2 + (p[0] - (e + w) / 2) * ratio * scale, 2),
            round(DIMENSIONS[1] / 2 - (p[1] - (s + n) / 2) * scale, 2),
        ]

    return project


def simplify(pts, tolerance):
    if len(pts) < 3:
        return pts
    distances = [point_line_distance(p, pts[0], pts[-1]) for p in pts[1:-1]]
    i = max(range(len(distances)), key=distances.__getitem__)
    if distances[i] <= tolerance**2:
        return [pts[0], pts[-1]]
    i += 1
    return simplify(pts[: i + 1], tolerance)[:-1] + simplify(pts[i:], tolerance)


def find_bank(point, river):
    """Compare longitude with the mapped Sabarmati centreline at this latitude."""
    x, y = point
    for a, b in zip(river, river[1:]):
        if min(a[1], b[1]) <= y <= max(a[1], b[1]) and a[1] != b[1]:
            middle = a[0] + (y - a[1]) / (b[1] - a[1]) * (b[0] - a[0])
            return "west" if x < middle else "east"
    raise ValueError(f"No river transect at {y} degrees north")


def edge_key(a, b):
    return (a, b) if a < b else (b, a)


def road_network(ways, coords, spec, bridge_of):
    entries = {}
    neighbours = collections.defaultdict(set)
    graph = collections.defaultdict(dict)
    bbox = spec["bbox_lon_lat"]
    profiles = spec["operational_parameters"]["class_profiles"]
    for wid, way in sorted(ways.items()):
        tags = way["tags"]
        if not can_drive(tags):
            continue
        orient = way_direction(tags)
        if orient is None:
            continue
        road = road_class(tags)
        for a, b in zip(way["nodes"], way["nodes"][1:]):
            if a == b or not in_box(coords[a], bbox) or not in_box(coords[b], bbox):
                continue
            key = edge_key(a, b)
            km = distance(coords[a], coords[b])
            if km <= 0:
                continue
            forward, backward = orient >= 0, orient <= 0
            if key != (a, b):
                forward, backward = backward, forward
            # A duplicate pair of OSM node IDs means the same physical line.
            # Retain the lower-ID way as lineage and union permitted directions.
            if key in entries:
                old = entries[key]
                old["forward"] |= forward
                old["backward"] |= backward
            else:
                entries[key] = dict(wid=wid, road=road, km=km, forward=forward, backward=backward)
            neighbours[a].add(b)
            neighbours[b].add(a)
            if wid in bridge_of:
                continue
            cost = km / profiles[road][0]
            if orient >= 0:
                graph[a][b] = min(cost, graph[a].get(b, math.inf))
            if orient <= 0:
                graph[b][a] = min(cost, graph[b].get(a, math.inf))
    return entries, neighbours, graph


def tree(graph, start):
    distances = {start: 0.0}
    parent = {}
    work = [(0.0, start)]
    while work:
        dist, at = heapq.heappop(work)
        if dist != distances[at]:
            continue
        for other, cost in graph.get(at, {}).items():
            alt = dist + cost
            if alt < distances.get(other, math.inf):
                distances[other], parent[other] = alt, at
                heapq.heappush(work, (alt, other))
    return parent


def choose_anchors(spec, ways, coords, river, neighbours, entries):
    """Snap public neighbourhood labels and exercise sites to adjacent road nodes."""
    junctions = [
        n
        for n, adj in neighbours.items()
        if len(adj) >= 3 and any(entries[edge_key(n, m)]["road"] in MAJOR for m in adj)
    ]
    anchors = {}
    for item in spec["anchors"]:
        if "facility_way" in item:
            wid = item["facility_way"]
            ring = [coords[n] for n in ways[wid]["nodes"]]
            centre = tuple(sum(p[i] for p in ring[:-1]) / (len(ring) - 1) for i in (0, 1))
            bank = find_bank(centre, river)
            # Nearest retained public street junction to the edge of the campus.
            # The access point is a proxy, without a claimed gate or driveway.
            ratio = math.cos(math.radians(centre[1]))
            ring_scaled = [(p[0] * ratio, p[1]) for p in ring]

            def score(n):
                p = coords[n][0] * ratio, coords[n][1]
                return min(point_line_distance(p, a, b) for a, b in zip(ring_scaled, ring_scaled[1:]))

            source = {
                "facility_osm_way": wid,
                "facility_name": ways[wid]["tags"]["name"],
                "role_source": "Mapped hospital campus; road-junction access and service availability are modeled.",
            }
        else:
            centre = coords[item["place_node"]] if "place_node" in item else item["sample_lon_lat"]
            bank = find_bank(centre, river)

            def score(n):
                return distance(centre, coords[n])

            if "place_node" in item:
                source = {
                    "place_osm_node": item["place_node"],
                    "role_source": "Mapped neighbourhood; demand and exercise assignments are synthetic.",
                }
            else:
                source = {
                    "role_source": "Hypothetical exercise site at an ordinary mapped road junction."
                }
        candidates = [n for n in junctions if n not in anchors and find_bank(coords[n], river) == bank]
        snap = min(candidates, key=lambda n: (score(n), n))
        fields = {
            k: v
            for k, v in item.items()
            if k in {"id", "name", "kind", "population", "evac_origin", "employment"}
        }
        anchors[snap] = {**fields, **source}
    return anchors


def select_roads(spec, ways, coords, river, anchors, graph):
    """Union of direction-respecting, bank-local feeder paths and mapped bridge decks."""
    selected = set()
    terminals = {"west": {}, "east": {}}
    crossings = spec["crossings"]
    for crossing in crossings:
        for wid in crossing["ways"]:
            nodes = ways[wid]["nodes"]
            orient = way_direction(ways[wid]["tags"])
            if orient not in (1, -1):
                raise ValueError("The selected carriageway changed its direction")
            if orient == -1:
                nodes = nodes[::-1]
            selected.update(edge_key(a, b) for a, b in zip(nodes, nodes[1:]))
            start, end = nodes[0], nodes[-1]
            b1, b2 = find_bank(coords[start], river), find_bank(coords[end], river)
            if b1 == b2:
                raise ValueError("A crossing did not span the mapped Sabarmati")
            terminals[b1].setdefault(crossing["id"], {})["arrive"] = start
            terminals[b2].setdefault(crossing["id"], {})["depart"] = end
    for node, anchor in anchors.items():
        bank = find_bank(coords[node], river)
        terminals[bank][anchor["id"]] = {"arrive": node, "depart": node}
    for bank, points in terminals.items():
        # Use only roads on this bank. Paths can join another road only at a
        # shared OSM node ID; a line crossing on the map is not a junction.
        local = {
            n: {m: c for m, c in out.items() if find_bank(coords[m], river) == bank}
            for n, out in graph.items()
            if find_bank(coords[n], river) == bank
        }
        bridge_ids = {c["id"] for c in crossings}
        others = sorted(set(points).difference(bridge_ids))
        # Link crossings in north-to-south order and to nearby study anchors.
        # Link local anchors to their two nearest peers. If the resulting
        # backbone is disconnected, the final invariant below fails explicitly.
        bank_bridges = sorted(bridge_ids, key=lambda k: coords[points[k]["arrive"]][1])
        pairs = {tuple(sorted((a, b))) for a, b in zip(bank_bridges, bank_bridges[1:])}
        for ident in sorted(points):
            origin = coords[points[ident]["depart"]]
            near = sorted(
                (k for k in others if k != ident),
                key=lambda k: (distance(origin, coords[points[k]["arrive"]]), k),
            )
            pairs.update(tuple(sorted((ident, k))) for k in near[:2])
        starts = {}
        for a, b in sorted(pairs):
            for here, there in ((a, b), (b, a)):
                start, end = points[here]["depart"], points[there]["arrive"]
                if start not in starts:
                    starts[start] = tree(local, start)
                parent = starts[start]
                if end != start and end not in parent:
                    raise ValueError(
                        f"No {bank}-bank road path from {here} to {there} ({start}, {end})"
                    )
                while start != end:
                    previous = parent[end]
                    selected.add(edge_key(previous, end))
                    end = previous
    return selected


def permits(entries, a, b):
    key = edge_key(a, b)
    return entries[key]["forward" if key == (a, b) else "backward"]


def chains(selected, entries, anchors, bridge_of):
    """Contract degree-two geometry while preserving direction changes and bridge extents."""
    adjacency = collections.defaultdict(set)
    for a, b in selected:
        adjacency[a].add(b)
        adjacency[b].add(a)
    keep = set(anchors)
    for n, near in adjacency.items():
        if len(near) != 2:
            keep.add(n)
            continue
        a, b = near
        if (
            permits(entries, a, n) != permits(entries, n, b)
            or permits(entries, b, n) != permits(entries, n, a)
            or bridge_of.get(entries[edge_key(a, n)]["wid"])
            != bridge_of.get(entries[edge_key(n, b)]["wid"])
        ):
            keep.add(n)
    seen = set()
    for first in sorted(keep):
        for nxt in sorted(adjacency[first]):
            if edge_key(first, nxt) in seen:
                continue
            path = [first, nxt]
            seen.add(edge_key(first, nxt))
            while nxt not in keep:
                left = adjacency[nxt].difference({path[-2]})
                if len(left) != 1:
                    raise ValueError("Ambiguous internal chain node")
                following = next(iter(left))
                seen.add(edge_key(nxt, following))
                path.append(following)
                nxt = following
            if first == nxt:
                # An isolated loop at one junction cannot advance an origin-to-
                # destination trip with positive travel costs.
                continue
            yield path
    if seen != selected:
        raise ValueError("Untraversed contracted OSM segments")


def map_layers(spec, ways, coords):
    box = spec["bbox_lon_lat"]
    project = map_projection(box)
    line = [coords[i] for i in ways[spec["water_line_way"]]["nodes"]]
    shore = [coords[i] for i in ways[spec["water_area_way"]]["nodes"]]
    context = []
    # Display a bounded sample. All simulated ways are rendered separately.
    # Draw context for way sections outside the selected graph as well.
    for wid, way in ways.items():
        tags = way["tags"]
        if not can_drive(tags):
            continue
        pts = [coords[i] for i in way["nodes"]]
        for section in clip_line(pts, box):
            d = sum(distance(a, b) for a, b in zip(section, section[1:]))
            if d < 0.1 or (road_class(tags) not in MAJOR and d < 0.24):
                continue
            rank = (0 if road_class(tags) in MAJOR else 1, -d, wid)
            context.append((rank, simplify([project(p) for p in section], 1.4)))
    labels = []
    for anchor in spec["anchors"]:
        if "place_node" in anchor:
            x, y = project(coords[anchor["place_node"]])
            labels.append({"name": anchor["name"], "x": x, "y": y, "osm_node": anchor["place_node"]})
    return {
        "width": DIMENSIONS[0],
        "height": DIMENSIONS[1],
        "bbox_lon_lat": box,
        "projection": "Local equirectangular, north up, centred on bounding box",
        "attribution": ATTRIBUTION,
        "attribution_url": COPYRIGHT,
        "river_polygons": [simplify([project(p) for p in clip_ring(shore, box)], 0.45)],
        "river_lines": [simplify([project(p) for p in part], 0.45) for part in clip_line(line, box)],
        "river_area_osm_way": spec["water_area_way"],
        "river_centreline_osm_way": spec["water_line_way"],
        "context_roads": [points for _, points in sorted(context, key=lambda item: item[0])[:520]],
        "context_road_osm_ways": [
            rank[-1] for rank, _ in sorted(context, key=lambda item: item[0])[:520]
        ],
        "labels": labels,
    }


def connected(links, protected, excluded):
    """Strong reachability of exercise origins and endpoints under a selected stress case."""
    graph, reverse = collections.defaultdict(set), collections.defaultdict(set)
    for l in links:
        if l["id"] in excluded or l.get("bridge_id") in excluded:
            continue
        a, b = l["a"], l["b"]
        for start, end in ((a, b), (b, a)):
            if (start == a and l["direction"] == "b_to_a") or (
                start == b and l["direction"] == "a_to_b"
            ):
                continue
            graph[start].add(end)
            reverse[end].add(start)

    def visit(adjacency):
        todo = [min(protected)]
        seen = set(todo)
        while todo:
            for nxt in adjacency[todo.pop()].difference(seen):
                seen.add(nxt)
                todo.append(nxt)
        return protected <= seen

    return visit(graph) and visit(reverse)


def build(spec, excerpt, manifest):
    coords = {int(n): c for n, c in excerpt["nodes"].items()}
    ways = {int(w): v for w, v in excerpt["ways"].items()}
    bridge_of = {w: c["id"] for c in spec["crossings"] for w in c["ways"]}
    bridge_names = {c["id"]: c["name"] for c in spec["crossings"]}
    river = [coords[n] for n in ways[spec["water_line_way"]]["nodes"]]
    project = map_projection(spec["bbox_lon_lat"])
    entries, neighbours, graph = road_network(ways, coords, spec, bridge_of)
    anchors = choose_anchors(spec, ways, coords, river, neighbours, entries)
    selected = select_roads(spec, ways, coords, river, anchors, graph)
    profiles = spec["operational_parameters"]["class_profiles"]
    links, places = [], {}
    crossing_counts = collections.Counter()

    def place(n):
        if n not in places:
            lon, lat = coords[n]
            x, y = project((lon, lat))
            places[n] = {
                "id": f"osm_{n}",
                "name": "Road junction",
                "kind": "junction",
                "population": 0,
                **anchors.get(n, {}),
                "osm_node": n,
                "lon": lon,
                "lat": lat,
                "x": x,
                "y": y,
                "bank": find_bank((lon, lat), river),
            }
        return places[n]["id"]

    for path in chains(selected, entries, anchors, bridge_of):
        start, end = path[0], path[-1]
        # A one-way polyline is always oriented in the traffic direction.
        both = permits(entries, start, path[1]) and permits(entries, path[1], start)
        if not permits(entries, start, path[1]):
            path.reverse()
            start, end = path[0], path[-1]
        segments = [entries[edge_key(a, b)] for a, b in zip(path, path[1:])]
        km = sum(e["km"] for e in segments)
        wids = list(dict.fromkeys(e["wid"] for e in segments))
        group = bridge_of.get(wids[0])
        name_length = collections.Counter()
        for e in segments:
            tags = ways[e["wid"]]["tags"]
            name_length[tags.get("name:en") or tags.get("name") or "Local road"] += e["km"]
        ident = f"road_{start}_{end}"
        if group:
            crossing_counts[group] += 1
            ident = group if crossing_counts[group] == 1 else f"{group}_{crossing_counts[group]}"
        types = ["river_crossing" if group else e["road"] for e in segments]
        speed = km / sum(e["km"] / profiles[t][0] for e, t in zip(segments, types))
        cap = min(profiles[t][1] for t in types)
        exposure = sum(e["km"] * profiles[t][2] for e, t in zip(segments, types)) / km
        # Distinct parallel paths can have identical retained endpoints.
        if any(l["id"] == ident for l in links):
            ident += f"_via_{wids[0]}"
        link = {
            "id": ident,
            "name": bridge_names[group] if group else name_length.most_common(1)[0][0],
            "a": place(start),
            "b": place(end),
            "kind": "bridge" if group else "road",
            "direction": "both" if both else "a_to_b",
            "length_km": round(km, 6),
            "speed_kph": round(speed, 2),
            "capacity_vpm": cap,
            "exposure": round(exposure, 3),
            "flood_threshold": None,
            "detour": bool(group or set(types) <= {"primary", "secondary"}),
            "points": [project(coords[n]) for n in path[1:-1]],
            "osm_way_ids": wids,
            "osm_node_ids": path,
        }
        if group:
            link["bridge_id"] = group
        links.append(link)
    nodes = sorted(places.values(), key=lambda n: n["id"])
    if len({l["id"] for l in links}) != len(links):
        raise ValueError("Duplicate reduced-link IDs")
    if not connected(links, {n["id"] for n in nodes}, set()):
        raise ValueError("The reduced graph is disconnected in dry conditions")
    required = {n["id"] for n in anchors.values()}
    # Stress-test arbitrary feasible non-bridge closures. Ranking is independent
    # of neighbourhood names or site risk and is not a local flood hazard map.
    chosen = set()
    eligible = [l for l in links if l["kind"] == "road" and l["length_km"] >= 0.15]
    eligible.sort(key=lambda l: hashlib.sha256(("exercise-" + l["id"]).encode()).hexdigest())
    for threshold in spec["operational_parameters"]["exercise_disruption_thresholds_mm_h"]:
        for l in eligible:
            if l["id"] in chosen:
                continue
            omit = chosen | {l["id"]}
            if all(
                connected(links, required, omit | {c["id"]})
                for c in spec["crossings"]
                if c["selectable"]
            ):
                l["flood_threshold"] = threshold
                chosen.add(l["id"])
                break
        else:
            raise ValueError("Cannot choose redundant exercise disruption links")
    return {
        "id": "ahmedabad_sabarmati",
        "name": "Ahmedabad",
        "river": "Sabarmati River",
        "scope": spec["scope"],
        "provenance": {
            "map_source": "OpenStreetMap contributors",
            "map_url": COPYRIGHT,
            "map_date": manifest["osm_replication_timestamp"],
            "license": "ODbL 1.0",
            "extract_url": manifest["source_url"],
            "source_sha256": manifest["excerpt_sha256"],
            "geography": "Roads, carriageway directions, riverbanks, neighbourhood labels and hospital-area features are mapped in OSM. The graph represents selected corridors.",
            "operations": spec["operational_parameters"]["interpretation"],
            "hospital_access": "Street-junction proxies near mapped facility footprints; entrances, specialties, emergency acceptance and current status are unverified.",
        },
        "selectable_bridges": [
            {k: c[k] for k in ("id", "name", "aliases")} for c in spec["crossings"] if c["selectable"]
        ],
        "nodes": nodes,
        "links": links,
        "fleet": spec["fleet"],
        "staging_node": spec["staging_node"],
        "detour_multiplier": spec["detour_multiplier"],
        "map": map_layers(spec, ways, coords),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--import-pbf", type=Path, help="Replace the pinned excerpt from a local Gujarat OSM PBF"
    )
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    spec = read_json(SCENARIO)
    if args.output.resolve() in {SOURCE, MANIFEST, SCENARIO}:
        parser.error("Choose a city output path distinct from the pinned inputs.")
    pending = {}
    if args.import_pbf:
        excerpt, compressed, manifest = extract(args.import_pbf, spec)
        pending[SOURCE] = compressed
        pending[MANIFEST] = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode()
    else:
        manifest = read_json(MANIFEST)
        compressed = SOURCE.read_bytes()
        if hashlib.sha256(compressed).hexdigest() != manifest["excerpt_sha256"]:
            raise ValueError("Pinned OpenStreetMap excerpt failed SHA-256 verification")
        excerpt = json.loads(gzip.decompress(compressed))
    city = build(spec, excerpt, manifest)
    pending[args.output] = json_bytes(city)
    # A failed import or an unwritable destination leaves existing inputs intact.
    # Stage all files first. Each reader sees a complete file at each path.
    with ExitStack() as cleanup:
        staged = []
        for path, content in pending.items():
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
                tmp = Path(handle.name)
                cleanup.callback(tmp.unlink, missing_ok=True)
                handle.write(content)
            tmp.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o644)
            staged.append((tmp, path))
        for tmp, path in staged:
            tmp.replace(path)
    print(
        f"{len(city['nodes'])} model nodes, {len(city['links'])} links, {len(city['map']['context_roads'])} context road lines."
    )


if __name__ == "__main__":
    main()
