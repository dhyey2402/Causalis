"""Inspect downloaded AMC boundary candidates and Gujarat OSM extract."""
from __future__ import annotations

import json
import math
from pathlib import Path

from shapely.geometry import MultiPolygon, Polygon, shape
from shapely.ops import polygonize, unary_union
import osmium

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "ahmedabad" / "raw"


def approx_area_km2(geom) -> float:
    mid_lat = geom.centroid.y
    kx = 111.320 * math.cos(math.radians(mid_lat))
    ky = 110.574
    return geom.area * kx * ky


def inspect_datameet() -> None:
    gj = json.loads((RAW / "datameet_wards.geojson").read_text(encoding="utf8"))
    commits = json.loads((RAW / "datameet_commits.json").read_text(encoding="utf8"))
    geoms = [shape(f["geometry"]) for f in gj["features"]]
    merged = unary_union(geoms)
    print(f"DataMeet Wards: {len(geoms)} features, bbox={[round(x, 4) for x in merged.bounds]}, area={approx_area_km2(merged):.2f} km2")
    if commits:
        c = commits[0]
        print("DataMeet latest commit:", c["sha"][:10], c["commit"]["committer"]["date"], c["commit"]["message"].splitlines()[0])


def inspect_overpass() -> None:
    data = json.loads((RAW / "overpass_boundaries.json").read_text(encoding="utf8"))
    nodes = {el["id"]: (el["lon"], el["lat"]) for el in data["elements"] if el["type"] == "node"}
    ways = {el["id"]: [nodes[nid] for nid in el.get("nodes", []) if nid in nodes] for el in data["elements"] if el["type"] == "way"}
    for el in data["elements"]:
        if el["type"] != "relation":
            continue
        tags = el.get("tags", {})
        lines = []
        for m in el.get("members", []):
            if m["type"] == "way" and m.get("role", "") in ("outer", ""):
                pts = ways.get(m["ref"], [])
                if len(pts) >= 2:
                    lines.append(pts)
        polys = list(polygonize(lines))
        if not polys:
            continue
        geom = unary_union(polys)
        area = approx_area_km2(geom)
        if area < 50:
            continue
        print(
            f"OSM Relation {el['id']}: name={tags.get('name')!r}, boundary={tags.get('boundary')}, "
            f"admin_level={tags.get('admin_level')}, local_authority:IN={tags.get('local_authority:IN')}, "
            f"ts={el.get('timestamp')}, area={area:.2f} km2, bbox={[round(x, 4) for x in geom.bounds]}"
        )


def inspect_nominatim() -> None:
    items = json.loads((RAW / "nominatim_amc.json").read_text(encoding="utf8"))
    for item in items:
        geom = shape(item["geojson"])
        print(
            f"Nominatim {item.get('osm_type')} {item.get('osm_id')}: name={item.get('display_name')}, "
            f"class={item.get('class')}/{item.get('type')}, area={approx_area_km2(geom):.2f} km2, "
            f"bbox={[round(x, 4) for x in geom.bounds]}"
        )


def inspect_pbf(pbf_path: Path) -> None:
    with osmium.io.Reader(str(pbf_path)) as reader:
        h = reader.header()
        print("PBF header:", h.get("osmosis_replication_timestamp"), h.get("osmosis_replication_sequence_number"))

    class Probe(osmium.SimpleHandler):
        def __init__(self):
            super().__init__()
            self.restrictions = 0
            self.via_ways = 0
            self.named_roads = set()
            self.subhash = []
            self.sg = []
            self.hospitals = 0

        def way(self, w):
            tags = {t.k: t.v for t in w.tags}
            name = tags.get("name", "")
            if "subhash" in name.lower():
                self.subhash.append((w.id, name, tags.get("highway"), tags.get("oneway"), tags.get("bridge"), tags.get("layer")))
            if "sarkhej" in name.lower() and "gandhinagar" in name.lower() or name.lower() in ("sg highway", "s.g. highway"):
                if len(self.sg) < 8:
                    self.sg.append((w.id, name, tags.get("highway"), tags.get("oneway")))
            if tags.get("amenity") == "hospital" or tags.get("healthcare") == "hospital":
                self.hospitals += 1
            if "highway" in tags and name:
                self.named_roads.add(name)

        def relation(self, r):
            if r.tags.get("type") == "restriction" or any(t.k.startswith("restriction:") for t in r.tags):
                self.restrictions += 1
                if any(m.type == "w" and m.role == "via" for m in r.members):
                    self.via_ways += 1

    p = Probe()
    p.apply_file(str(pbf_path), locations=False)
    print(f"PBF stats: named_roads={len(p.named_roads)}, hospitals={p.hospitals}, restrictions={p.restrictions} (via_ways={p.via_ways})")
    print("Subhash ways:", p.subhash[:10])
    print("SG Highway sample:", p.sg)


if __name__ == "__main__":
    import sys
    inspect_datameet()
    inspect_overpass()
    inspect_nominatim()
    if len(sys.argv) > 1:
        inspect_pbf(Path(sys.argv[1]))
