import test from "node:test";
import assert from "node:assert/strict";
import {
  bearingDeg,
  buildSpatialGrid,
  cardinalFromBearing,
  findNearestLink,
  formatIstTime,
  localSearchCity,
  resolveStretchLocal,
  validDirectionsForLinks,
} from "../lib/city.ts";

const sampleCity = {
  id: "fixture",
  name: "Ahmedabad",
  dataset_version: "test",
  scope: "test",
  nodes: [
    { id: "n1", osm_node: 1, name: "South", kind: "junction", lon: 72.5, lat: 23.0, x: 100, y: 300, in_amc: true },
    { id: "n2", osm_node: 2, name: "Mid", kind: "junction", lon: 72.5, lat: 23.01, x: 100, y: 200, in_amc: true },
    { id: "n3", osm_node: 3, name: "North", kind: "junction", lon: 72.5, lat: 23.02, x: 100, y: 100, in_amc: true },
    { id: "n4", osm_node: 4, name: "East", kind: "junction", lon: 72.51, lat: 23.01, x: 200, y: 200, in_amc: true },
  ],
  links: [
    { id: "sg1", a: "n1", b: "n2", name: "Sarkhej - Gandhinagar Highway", highway: "trunk", kind: "road", direction: "a_to_b", lanes: 3, layer: 0, length_km: 1.11, speed_kph: 55, capacity_vpm: 36, in_amc: true, osm_way_ids: [10] },
    { id: "sg2", a: "n2", b: "n3", name: "Sarkhej - Gandhinagar Highway", highway: "trunk", kind: "road", direction: "a_to_b", lanes: 3, layer: 0, length_km: 1.11, speed_kph: 55, capacity_vpm: 36, in_amc: true, osm_way_ids: [11] },
    { id: "cross", a: "n2", b: "n4", name: "Sindhu Bhavan Road", highway: "primary", kind: "road", direction: "both", lanes: 2, layer: 0, length_km: 1.0, speed_kph: 40, capacity_vpm: 20, in_amc: true, osm_way_ids: [12] },
  ],
  turn_restrictions: [],
  zones: [],
  hospitals: [{ id: "h1", name: "Civil Hospital", node_id: "n4", lon: 72.51, lat: 23.01, x: 200, y: 200 }],
  places: [{ osm_node: 99, name: "Thaltej", place: "suburb", lon: 72.5, lat: 23.02, x: 100, y: 100 }],
  map: { width: 400, height: 400, bbox_lon_lat: [72.49, 22.99, 72.52, 23.03], amc_rings: [], buffer_rings: [], river_lines: [], attribution: "OSM" },
  provenance: { map_source: "OSM", map_date: "2026-11-25", license: "ODbL 1.0" },
};

test("spatial grid resolves clicked road segments cleanly", () => {
  const nodeMap = new Map(sampleCity.nodes.map((n) => [n.id, n]));
  const grid = buildSpatialGrid(sampleCity, nodeMap, 25);
  assert.equal(findNearestLink(grid, 102, 250, 20), 0);
  assert.equal(findNearestLink(grid, 150, 198, 20), 2);
  assert.equal(findNearestLink(grid, 350, 350, 15), null);
});

test("direction bearing and valid directions distinguish one-way vs two-way roads", () => {
  const nodeMap = new Map(sampleCity.nodes.map((n) => [n.id, n]));
  assert.equal(cardinalFromBearing(bearingDeg(sampleCity.nodes[0], sampleCity.nodes[1])), "northbound");
  assert.deepEqual(validDirectionsForLinks([sampleCity.links[0]], nodeMap), ["northbound"]);
  assert.deepEqual(validDirectionsForLinks([sampleCity.links[2]], nodeMap), ["eastbound", "westbound", "both"]);
});

test("alias search and junction-to-junction stretch resolution work across city graph", () => {
  const nodeMap = new Map(sampleCity.nodes.map((n) => [n.id, n]));
  const res = localSearchCity(sampleCity, nodeMap, "SG Highway");
  assert.equal(res.roads.length, 1);
  assert.deepEqual(res.roads[0].link_ids, ["sg1", "sg2"]);
  assert.deepEqual(resolveStretchLocal(sampleCity, "n1", "n3", "Sarkhej"), ["sg1", "sg2"]);
  assert.equal(formatIstTime("17:30", 120), "19:30");
  assert.equal(formatIstTime("17:30", -45), "16:45");
});
