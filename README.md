<div align="center">

<img src="docs/causalis-3d-banner.svg" alt="CAUSALIS — 3D Urban Decision Intelligence & Traffic Simulation Platform" width="100%" />

# CAUSALIS
### Urban Decision Intelligence &amp; Traffic Simulation Platform

**Engine `2.4.0`** · **Ahmedabad AMC + 4 km Buffer** · **Local Municipal Pilot**

[![Interactive 3D Twin](https://img.shields.io/badge/3D_Interactive_Walkthrough-docs%2Fcausalis--3d--readme.html-0d9488?style=for-the-badge)](docs/causalis-3d-readme.html)
[![Engine Specs](https://img.shields.io/badge/Engine_%26_Validation-docs%2FENGINE.md-065f46?style=for-the-badge)](docs/ENGINE.md)
[![Verification](https://img.shields.io/badge/Verification_Results-docs%2FVERIFICATION.md-0369a1?style=for-the-badge)](docs/VERIFICATION.md)

</div>

---

## Interactive 3D Walkthrough (`docs/causalis-3d-readme.html`)

Explore how **CAUSALIS** models urban road closures, queue spillback, hospital access, and managed diversions in an interactive **3D Digital Twin &amp; Exploded Architecture Explorer**:

- **3D Traffic Digital Twin**: Orbit (`drag`), zoom (`scroll`), and click any Sabarmati River crossing in 3D to trigger a closure, compare **Open Baseline**, **Ordinary Closure + Spillback**, and **Managed Diversion**, scrub the **255-minute IST timeline** (`45m warm-up → 120m closure → 90m recovery`), and test monsoon rainfall &amp; demand scaling.
- **3D Exploded Architecture Stack**: Expand all 5 vertical layers of CAUSALIS in 3D space, send animated simulation request pulses through the stack, and click any layer to inspect its exact modules and verified metrics.

> **Open it immediately (zero dependencies, works offline):** double-click [`docs/causalis-3d-readme.html`](docs/causalis-3d-readme.html) in your file explorer or open it in any modern browser.

---

## How CAUSALIS Works — 3D Architecture Stack

<div align="center">
  <img src="docs/causalis-3d-architecture.svg" alt="CAUSALIS 3D Isometric System Stack" width="100%" />
</div>

<details>
<summary><b>Interactive Pipeline Walkthrough: What happens during a single simulation run?</b></summary>

```mermaid
flowchart LR
    A["1. Select Road / IST Query<br/>(Dashboard or /api/plan)"] --> B["2. Directed CityGraph<br/>(69,541 nodes · 163,170 arcs)"]
    B --> C["3. Traffic &amp; Weather Evidence<br/>(TomTom / HERE or IST Diurnal)"]
    C --> D["4. Paired Subnetwork Simulation<br/>(Identical Seeded Demand)"]
    D --> E1["Open-Road Baseline"]
    D --> E2["Closure + Physical Spillback"]
    D --> E3["Managed Diversion Trial"]
    E1 & E2 & E3 --> F["5. Replay, Hospital Probes,<br/>Print/PDF Brief &amp; JSON Export"]
```

1. **Corridor &amp; Direction Resolution (`model/citygraph.py`)**: Resolves clicked road segments, start→end junction stretches, or plain-English IST date/time queries into exact directed arcs while enforcing grade separation (flyovers/underpasses never falsely intersect) and OSM turn restrictions.
2. **Traffic Evidence (`api/traffic.py`)**: Uses live server-side TomTom Flow v4 or HERE Traffic v7 speeds when configured, or falls back to a clearly labeled **Modeled IST Diurnal** profile.
3. **Subnetwork Extraction (`model/neighbourhood.py`)**: Dynamically extracts affected origin–destination corridors and detour envelopes (`G_city \ closed_arcs`) alongside background capacity loads.
4. **Mesoscopic FIFO + Spillback Simulation (`model/city_engine.py`)**: Simulates each vehicle along turn-aware A* shortest paths with finite FIFO headway admission, upstream storage (`140 vehicles per lane-km`, minimum 3), blocking transfers when downstream links fill, and 10-minute dynamic routing refreshes across all three policies.
5. **Honest Exposure &amp; Brief Generation (`model/city_experiment.py`, `frontend/components/Brief.tsx`)**: Counts actual baseline users entering the closed direction per seed, evaluates nearest-hospital travel time probes, and renders an executive Print/PDF brief and SHA-256 cached JSON report.

</details>

<details>
<summary><b>Three-Policy Comparison Matrix (Identical Seeded Departures)</b></summary>

| Policy | Routing &amp; Capacity Rules | What It Measures |
| :--- | :--- | :--- |
| **1. Open-Road Baseline** | All roads open; turn-aware A* shortest paths + diurnal demand + FIFO queues | Reference travel time, baseline corridor exposure, and dry/open hospital access |
| **2. Closure with Ordinary Rerouting** | Selected directed arcs blocked during closure window; 10-min replanning; upstream spillback | Queue buildup, blocked upstream transfers, unreachable trips, and post-reopen recovery |
| **3. Managed Diversion Trial** | Heuristic diversion guidance (`75%` compliance) + junction capacity shift (`15%`) for exposed trips | Potential queue and delay reduction under coordinated corridor diversion |

</details>

<details>
<summary><b>Ahmedabad Citywide Network Scale &amp; Data Provenance</b></summary>

| Metric | Verified Value | Source / Scope |
| :--- | :--- | :--- |
| **Graph Nodes** | `69,541` | OpenStreetMap Gujarat PBF excerpt (`40,062` ways imported) |
| **Selectable Road Segments** | `89,979` | Drivable motor-vehicle network (`8,260.83 km` centerline) |
| **Directed Routing Arcs** | `163,170` | One-way &amp; bidirectional carriageways with grade separation |
| **Mapped Hospitals** | `603` | Citywide hospital access probes |
| **Zone Anchors &amp; Places** | `56` zones · `112` places | Regional &amp; local trip generation anchors |
| **Municipal Boundary** | `438.57 km²` + `~4 km` buffer | DataMeet 2016-08-12 48-ward AMC boundary + `0.038°` routing buffer |

</details>

---

## Shortest Windows Quick Launch

1. Extract or clone the `Causalis_AI` folder.
2. Double-click **`Start_Pilot.bat`** (or open PowerShell / Terminal in `Causalis_AI` and run `py -3 launch.py` or `python launch.py`).
3. Keep the terminal window open. The launcher verifies release checksums (`CHECKSUMS.sha256`), starts the local application on a free `127.0.0.1` port (or `--port 8000` via `Start_Pilot.bat`), prints the URL, and opens the citywide Ahmedabad dashboard at `/`.

For full backend persistence (SQLite/PostgreSQL), server-side live traffic adapters, and fastest simulation speed:
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python launch.py
```
If FastAPI/Uvicorn are not installed, `launch.py` automatically starts a static server using the bundled WebAssembly CPython (Pyodide) worker in `dist/`.

## Traffic Feeds &amp; Environment Configuration

Copy `.env.example` to `.env` to configure optional live traffic providers (`TOMTOM_API_KEY` or `HERE_API_KEY`). Secrets stay strictly server-side and are never written to browser bundles, exports, or logs.

Without traffic API credentials, the simulator runs in a clearly labeled **Modeled-Only Mode** using IST weekday/weekend diurnal profiles.

## Rebuilding Geography &amp; Web Assets

```powershell
# Rebuild citywide graph from pinned excerpt (Python stdlib only)
python scripts/build_citywide.py

# Or re-import directly from a Gujarat OSM PBF (requires osmium and shapely)
python scripts/build_citywide.py --import-pbf path\to\gujarat.osm.pbf

# Build frontend and assemble dist/
npm --prefix runtime ci
npm --prefix frontend ci
npm --prefix frontend run build
python scripts/prepare_web.py
```

## Running Tests

```powershell
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -v
npm --prefix frontend test
npm --prefix frontend run typecheck
```

## Data Sources &amp; Licenses

- **Road Network, Places, Hospitals &amp; River Geometry**: © OpenStreetMap contributors, licensed under **ODbL 1.0** (`data/ahmedabad/ODbL-1.0.txt`).
- **Municipal Ward Boundaries**: DataMeet India Community (`datameet/Municipal_Spatial_Data`, Ahmedabad 48-ward boundary, vintage 2016-08-12), licensed under **CC BY 4.0**. Note that the June 2020 AMC expansion (Bopal-Ghuma and parts of Chiloda-Naroda) is covered within the 4 km routing buffer.
- **Launch &amp; Technical Documentation**: [START_HERE.txt](START_HERE.txt) · [Engine &amp; Validation](docs/ENGINE.md) · [Geography &amp; Boundaries](docs/GEOGRAPHY.md) · [Verification Results](docs/VERIFICATION.md).
