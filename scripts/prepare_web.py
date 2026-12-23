"""Assemble the built citywide Next.js frontend, citywide road graph, and Pyodide worker into dist/."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def assemble() -> None:
    source = ROOT / "frontend" / "out"
    pyodide = ROOT / "runtime" / "node_modules" / "pyodide"
    city_gz = ROOT / "data" / "city.json.gz"
    city_json = ROOT / "data" / "city.json"
    if not (source / "index.html").is_file():
        raise SystemExit(f"Missing built frontend at {source}. Run npm --prefix frontend run build first.")
    if not (pyodide / "pyodide.asm.wasm").is_file():
        raise SystemExit(f"Missing Pyodide runtime at {pyodide}. Run npm --prefix runtime ci first.")
    if not city_json.is_file() and not city_gz.is_file():
        raise SystemExit("Missing data/city.json. Run scripts/build_citywide.py first.")

    dist = ROOT / "dist"
    stage = ROOT / ".delivery" / "web-stage"
    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(source, stage)

    # Ensure legacy /ahmedabad-map/ entry point redirects cleanly to unified citywide app
    legacy_dir = stage / "ahmedabad-map"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "index.html").write_text(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta http-equiv="refresh" content="0; url=../">'
        '<script>window.location.replace("../");</script>'
        '<title>Redirecting to CAUSALIS · Urban Decision Intelligence &amp; Traffic Simulation Platform</title></head>'
        '<body>Redirecting to <a href="../">CAUSALIS — Urban Decision Intelligence &amp; Traffic Simulation Platform</a>...</body></html>\n',
        encoding="utf8",
    )

    runtime = stage / "runtime"
    (runtime / "python").mkdir(parents=True, exist_ok=True)
    for name in ("client.js", "worker.js"):
        shutil.copy2(ROOT / "runtime" / name, runtime / name)
    for name in ("pyodide.js", "pyodide.asm.js", "pyodide.asm.wasm", "pyodide-lock.json", "python_stdlib.zip"):
        shutil.copy2(pyodide / name, runtime / "python" / name)

    files = []
    for f in sorted((ROOT / "model").glob("*.py")):
        dest = runtime / "source" / "model" / f.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dest)
        files.append({"url": "runtime/source/model/" + f.name, "path": "model/" + f.name})
    for f in ("__init__.py", "traffic.py"):
        src_api = ROOT / "api" / f
        if src_api.is_file():
            dest = runtime / "source" / "api" / f
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_api, dest)
            files.append({"url": "runtime/source/api/" + f, "path": "api/" + f})

    data_dir = stage / "data"
    data_dir.mkdir(exist_ok=True)
    if city_json.is_file():
        shutil.copy2(city_json, data_dir / "city.json")
    if city_gz.is_file():
        shutil.copy2(city_gz, data_dir / "city.json.gz")
        files.append({"url": "data/city.json.gz", "path": "data/city.json.gz"})
    else:
        files.append({"url": "data/city.json", "path": "data/city.json"})

    ahm_dest = data_dir / "ahmedabad"
    ahm_dest.mkdir(parents=True, exist_ok=True)
    for item in ("NOTICE.md", "ODbL-1.0.txt", "source.json", "historical_examples.json", "amc_boundary.geojson", "osm-ahmedabad.json.gz"):
        p = ROOT / "data" / "ahmedabad" / item
        if p.is_file():
            shutil.copy2(p, ahm_dest / item)

    (runtime / "manifest.json").write_text(json.dumps({"files": files}, indent=2), encoding="utf8")

    if dist.exists():
        shutil.rmtree(dist)
    stage.replace(dist)
    total_mib = sum(f.stat().st_size for f in dist.rglob("*") if f.is_file()) / (1024 * 1024)
    print(f"Prepared {total_mib:.1f} MiB in {dist}")


if __name__ == "__main__":
    assemble()
