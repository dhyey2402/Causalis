# Citywide Ahmedabad Geography, Municipal Boundary & Road Graph

This upgrade replaces the legacy 257-link central Sabarmati corridor with a citywide drivable road graph covering the **Ahmedabad Municipal Corporation (AMC)** and a ~4 km external routing buffer.

## 1. Municipal Boundary & Vintage

- **Municipal Boundary Dataset**: DataMeet Municipal Spatial Data (`Ahmedabad/Wards.geojson`, commit `46679b9c17`, dated **2016-08-12**), 48 municipal wards, WGS84 / EPSG:4326, area **438.57 km²**, licensed under **Creative Commons Attribution 4.0 International (CC BY 4.0)**.
- **Boundary Uncertainty**: In June 2020, the Government of Gujarat expanded AMC limits by merging Bopal–Ghuma and parts of Chiloda–Naroda (~39 km², bringing AMC to ~480–505 km²). Because no open-licensed post-2020 AMC ward polygon or OSM `local_authority` boundary relation is present in the inspected OSM snapshot, the **2016-08-12 48-ward AMC boundary** is visibly identified as the historical municipal polygon (`AMC Boundary (2016)`).
- **Routing Buffer (~4 km)**: A documented `0.038°` (~4 km) buffer around the AMC boundary extends the routable graph across Bopal–Ghuma, Chiloda–Naroda, Sardar Patel Ring Road, Indira Bridge, and Bhat–Koteshwar so plausible detours that leave and re-enter AMC limits remain routable. Both boundaries are drawn distinctly on the map.

## 2. OpenStreetMap Network Import & Attributes

- **Source**: OpenStreetMap France regional Gujarat extract (`gujarat.osm.pbf`, replication timestamp recorded in `data/ahmedabad/source.json`), distributed under **ODbL 1.0** (`© OpenStreetMap contributors`).
- **Included Drivable Classes**: `motorway`, `trunk`, `primary`, `secondary`, `tertiary` (including `*_link` ramps), `unclassified`, `residential`, `living_street`, and public `service` roads (e.g. frontage and riverfront service roads).
- **Explicit Exclusions** (audited in `provenance.build_audit`):
  - Pedestrian/cycle/construction ways and `area=yes` plazas
  - Private/driveway/parking-aisle service roads (`service=parking_aisle|driveway|drive-through|emergency_access`)
  - Dedicated BRTS bus-only lanes (`bus=designated` with `motor_vehicle=no` or `access=psv`)
  - Restricted access (`access=no|private|agricultural|forestry`) and unsupported alternating/reversible `oneway` flags
  - Tiny disconnected pockets outside the main drivable connected component
- **Preserved Attributes**:
  - One-way and bidirectional travel (`oneway`, `oneway:motorcar`, `oneway:motor_vehicle`, roundabouts)
  - Separately mapped carriageways (e.g. SG Highway northbound vs southbound, river bridges)
  - Bridges, flyovers, underpasses, ramps, and vertical `layer` separation (lines crossing on screen without sharing an OSM node never create a turn)
  - Motor-vehicle turn restrictions (`type=restriction` with `via` node, respecting `except=motorcar|motor_vehicle`)
  - Stable OSM way/node IDs, English names, Gujarati names (`name:gu`), and highway `ref` tags

## 3. Reproducibility

```powershell
# Rebuild data/city.json from the pinned compressed excerpt (Python stdlib only)
python scripts/build_citywide.py

# Re-import from a Gujarat OSM PBF (requires osmium and shapely)
python scripts/build_citywide.py --import-pbf path\to\gujarat.osm.pbf
```
