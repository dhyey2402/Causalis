"""Fetch dated AMC municipal boundary candidates and Gujarat OSM extract."""
from __future__ import annotations

import hashlib
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "ahmedabad" / "raw"


def download(url: str, dest: Path, timeout: int = 120) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Causalis-Ahmedabad-Research/2.0 (geospatial build)"},
    )
    h = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        last_modified = resp.headers.get("Last-Modified")
        etag = resp.headers.get("ETag")
        with dest.open("wb") as out:
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
                size += len(chunk)
    return {
        "requested_url": url,
        "final_url": final_url,
        "bytes": size,
        "sha256": h.hexdigest(),
        "last_modified": last_modified,
        "etag": etag,
    }


def main() -> None:
    pbf_dest = Path(sys.argv[1]) if len(sys.argv) > 1 else RAW / "gujarat.osm.pbf"
    RAW.mkdir(parents=True, exist_ok=True)

    meta = {}
    print("Downloading DataMeet Ahmedabad Wards.geojson...", flush=True)
    meta["datameet_wards"] = download(
        "https://raw.githubusercontent.com/datameet/Municipal_Spatial_Data/master/Ahmedabad/Wards.geojson",
        RAW / "datameet_wards.geojson",
    )
    meta["datameet_commits"] = download(
        "https://api.github.com/repos/datameet/Municipal_Spatial_Data/commits?path=Ahmedabad/Wards.geojson&per_page=5",
        RAW / "datameet_commits.json",
    )

    print("Querying Nominatim and Overpass for AMC boundary relations...", flush=True)
    nom_url = (
        "https://nominatim.openstreetmap.org/search?"
        + urllib.parse.urlencode(
            {
                "q": "Ahmedabad Municipal Corporation, Gujarat, India",
                "format": "jsonv2",
                "polygon_geojson": 1,
                "extratags": 1,
                "limit": 10,
            }
        )
    )
    meta["nominatim_amc"] = download(nom_url, RAW / "nominatim_amc.json")

    overpass_query = (
        "[out:json][timeout:60];"
        "(relation(22.80,72.35,23.22,72.80)[\"boundary\"];"
        "relation[\"name\"~\"Ahmedabad\",i][\"boundary\"](22.70,72.20,23.30,72.90););"
        "out meta;>;out skel qt;"
    )
    overpass_url = "https://overpass-api.de/api/interpreter?data=" + urllib.parse.quote(overpass_query)
    meta["overpass_boundaries"] = download(overpass_url, RAW / "overpass_boundaries.json", timeout=90)

    print(f"Downloading Gujarat OSM PBF to {pbf_dest}...", flush=True)
    meta["gujarat_pbf"] = download(
        "https://download.openstreetmap.fr/extracts/asia/india/gujarat.osm.pbf",
        pbf_dest,
        timeout=300,
    )
    (RAW / "fetch_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf8")
    print("Done:", json.dumps(meta, indent=2), flush=True)


if __name__ == "__main__":
    main()
