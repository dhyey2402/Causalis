import type { CityData, CityLink, CityNode, Point, RoadStretchCandidate, SearchResponse } from "./types";

export function bearingDeg(a: { lon: number; lat: number }, b: { lon: number; lat: number }): number {
  const midLat = ((a.lat + b.lat) / 2) * (Math.PI / 180);
  const dx = (b.lon - a.lon) * Math.cos(midLat);
  const dy = b.lat - a.lat;
  if (Math.abs(dx) < 1e-12 && Math.abs(dy) < 1e-12) return 0;
  return ((Math.atan2(dx, dy) * 180) / Math.PI + 360) % 360;
}

export function cardinalFromBearing(deg: number): string {
  const idx = Math.floor(((deg + 45) % 360) / 90);
  return ["northbound", "eastbound", "southbound", "westbound"][idx];
}

export function validDirectionsForLinks(links: CityLink[], nodeMap: Map<string, CityNode>): string[] {
  const dirs = new Set<string>();
  let hasFwd = false;
  let hasRev = false;
  for (const l of links) {
    const a = nodeMap.get(l.a);
    const b = nodeMap.get(l.b);
    if (!a || !b) continue;
    const deg = bearingDeg(a, b);
    if (l.direction !== "b_to_a") {
      hasFwd = true;
      dirs.add(cardinalFromBearing(deg));
    }
    if (l.direction !== "a_to_b") {
      hasRev = true;
      dirs.add(cardinalFromBearing((deg + 180) % 360));
    }
  }
  if (hasFwd && hasRev) dirs.add("both");
  return Array.from(dirs);
}

export function linkPointsXY(link: CityLink, nodeMap: Map<string, CityNode>): Point[] {
  const a = nodeMap.get(link.a);
  const b = nodeMap.get(link.b);
  if (!a || !b) return [];
  return [[a.x, a.y], ...(link.points ?? []), [b.x, b.y]];
}

export function lonLatToXY(city: CityData, lon: number, lat: number): Point {
  const [w, s, e, n] = city.map.bbox_lon_lat;
  const width = city.map.width;
  const height = city.map.height;
  const cosLat = Math.cos((((s + n) / 2) * Math.PI) / 180);
  const scale = Math.min(width / ((e - w) * cosLat), height / (n - s));
  return [
    width / 2 + (lon - (w + e) / 2) * cosLat * scale,
    height / 2 - (lat - (s + n) / 2) * scale,
  ];
}

export type SpatialGrid = {
  cellSize: number;
  cells: Map<string, number[]>;
  polylines: Point[][];
};

function pointSegDistSq(px: number, py: number, ax: number, ay: number, bx: number, by: number): number {
  const dx = bx - ax;
  const dy = by - ay;
  const len2 = dx * dx + dy * dy;
  if (len2 <= 1e-9) return (px - ax) ** 2 + (py - ay) ** 2;
  const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / len2));
  return (px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2;
}

export function buildSpatialGrid(city: CityData, nodeMap: Map<string, CityNode>, cellSize = 18): SpatialGrid {
  const cells = new Map<string, number[]>();
  const polylines: Point[][] = new Array(city.links.length);
  for (let i = 0; i < city.links.length; i++) {
    const pts = linkPointsXY(city.links[i], nodeMap);
    polylines[i] = pts;
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const [x, y] of pts) {
      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (x > maxX) maxX = x;
      if (y > maxY) maxY = y;
    }
    const gx0 = Math.floor(minX / cellSize);
    const gx1 = Math.floor(maxX / cellSize);
    const gy0 = Math.floor(minY / cellSize);
    const gy1 = Math.floor(maxY / cellSize);
    for (let gx = gx0; gx <= gx1; gx++) {
      for (let gy = gy0; gy <= gy1; gy++) {
        const key = `${gx},${gy}`;
        let arr = cells.get(key);
        if (!arr) {
          arr = [];
          cells.set(key, arr);
        }
        arr.push(i);
      }
    }
  }
  return { cellSize, cells, polylines };
}

export function findNearestLink(
  grid: SpatialGrid,
  x: number,
  y: number,
  maxDistWorld: number
): number | null {
  const gx = Math.floor(x / grid.cellSize);
  const gy = Math.floor(y / grid.cellSize);
  const r = Math.max(1, Math.ceil(maxDistWorld / grid.cellSize));
  const seen = new Set<number>();
  let bestIdx: number | null = null;
  let bestD2 = maxDistWorld * maxDistWorld;
  for (let dx = -r; dx <= r; dx++) {
    for (let dy = -r; dy <= r; dy++) {
      const bucket = grid.cells.get(`${gx + dx},${gy + dy}`);
      if (!bucket) continue;
      for (const idx of bucket) {
        if (seen.has(idx)) continue;
        seen.add(idx);
        const pts = grid.polylines[idx];
        for (let k = 0; k < pts.length - 1; k++) {
          const d2 = pointSegDistSq(x, y, pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1]);
          if (d2 < bestD2) {
            bestD2 = d2;
            bestIdx = idx;
          }
        }
      }
    }
  }
  return bestIdx;
}

export function connectedJunctionLinks(city: CityData, nodeId: string): CityLink[] {
  return city.links.filter((l) => l.a === nodeId || l.b === nodeId);
}

const LOCAL_ROAD_ALIASES: Record<string, string[]> = {
  "sg highway": ["sarkhej gandhinagar highway", "sarkhej - gandhinagar highway", "nh147", "s.g. highway"],
  "sp ring road": ["sardar patel ring road", "ring road"],
  "cg road": ["chimanlal girdharlal road", "c.g. road"],
  "subhash bridge": ["subhash chandra bose bridge"],
  "ellis bridge": ["swami vivekananda bridge"],
};

function normText(s: string): string {
  return s.toLowerCase().replace(/[.\-_/]+/g, " ").replace(/\s+/g, " ").trim();
}

export function localSearchCity(city: CityData, nodeMap: Map<string, CityNode>, query: string): SearchResponse {
  const q = normText(query);
  const terms = [q];
  for (const [k, al] of Object.entries(LOCAL_ROAD_ALIASES)) {
    const all = [k, ...al.map(normText)];
    if (all.some((f) => q.includes(f))) {
      for (const f of all) terms.push(f);
    }
  }
  const hitIndices: number[] = [];
  for (let i = 0; i < city.links.length; i++) {
    const l = city.links[i];
    const hay = normText(`${l.name} ${l.name_gu ?? ""} ${l.ref ?? ""} ${l.group_id ?? ""} ${(l.aliases ?? []).join(" ")}`);
    if (terms.some((t) => t && hay.includes(t))) hitIndices.push(i);
  }

  const adj = new Map<string, number[]>();
  for (const idx of hitIndices) {
    const l = city.links[idx];
    if (!adj.has(l.a)) adj.set(l.a, []);
    if (!adj.has(l.b)) adj.set(l.b, []);
    adj.get(l.a)!.push(idx);
    adj.get(l.b)!.push(idx);
  }
  const visited = new Set<number>();
  const roads: RoadStretchCandidate[] = [];
  for (const startIdx of hitIndices) {
    if (visited.has(startIdx)) continue;
    const l0 = city.links[startIdx];
    const oneway0 = l0.direction !== "both";
    const stack = [startIdx];
    const comp: number[] = [];
    visited.add(startIdx);
    while (stack.length) {
      const cur = stack.pop()!;
      comp.push(cur);
      const lc = city.links[cur];
      for (const end of [lc.a, lc.b]) {
        for (const nb of adj.get(end) ?? []) {
          if (visited.has(nb)) continue;
          if ((city.links[nb].direction !== "both") !== oneway0) continue;
          visited.add(nb);
          stack.push(nb);
        }
      }
    }
    comp.sort((a, b) => a - b);
    const links = comp.map((k) => city.links[k]);
    const valid = validDirectionsForLinks(links, nodeMap);
    const totalKm = links.reduce((s, l) => s + l.length_km, 0);
    let sx = 0, sy = 0;
    for (const l of links) {
      const na = nodeMap.get(l.a)!;
      sx += na.lon;
      sy += na.lat;
    }
    roads.push({
      label: links[0].name + (oneway0 ? ` (${valid[0] ?? "one-way"})` : ""),
      link_indices: comp,
      link_ids: links.map((l) => l.id),
      length_km: Number(totalKm.toFixed(2)),
      segment_count: links.length,
      valid_directions: valid,
      is_one_way: oneway0,
      centroid: [sx / links.length, sy / links.length],
    });
  }
  roads.sort((a, b) => b.length_km - a.length_km);

  const places = city.places.filter((p) => terms.some((t) => normText(`${p.name} ${p.name_gu ?? ""}`).includes(t))).slice(0, 12);
  const hospitals = city.hospitals.filter((h) => terms.some((t) => normText(`${h.name} ${h.name_gu ?? ""}`).includes(t))).slice(0, 10);
  return { query, roads: roads.slice(0, 16), places, hospitals };
}

export function formatIstTime(startHm: string, addMinutes: number): string {
  const [h, m] = startHm.split(":").map(Number);
  const total = ((h * 60 + m + addMinutes) % 1440 + 1440) % 1440;
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}

export function resolveStretchLocal(
  city: CityData,
  fromNodeId: string,
  toNodeId: string,
  preferredName?: string
): string[] {
  if (fromNodeId === toNodeId) throw new Error("Start and end junctions must be distinct.");
  const adj = new Map<string, { to: string; id: string; w: number }[]>();
  const pref = preferredName ? normText(preferredName) : "";
  for (const l of city.links) {
    const hit = pref && normText(l.name).includes(pref);
    const w = l.length_km * (hit ? 0.25 : pref ? 3.0 : 1.0);
    if (!adj.has(l.a)) adj.set(l.a, []);
    if (!adj.has(l.b)) adj.set(l.b, []);
    if (l.direction !== "b_to_a") adj.get(l.a)!.push({ to: l.b, id: l.id, w });
    if (l.direction !== "a_to_b") adj.get(l.b)!.push({ to: l.a, id: l.id, w });
  }
  const dist = new Map<string, number>([[fromNodeId, 0]]);
  const parent = new Map<string, { prev: string; id: string }>();
  const pq: [number, string][] = [[0, fromNodeId]];
  while (pq.length) {
    pq.sort((x, y) => x[0] - y[0]);
    const [d, u] = pq.shift()!;
    if (u === toNodeId) {
      const out: string[] = [];
      let cur = toNodeId;
      while (cur !== fromNodeId) {
        const p = parent.get(cur)!;
        out.push(p.id);
        cur = p.prev;
      }
      return out.reverse();
    }
    if (d > (dist.get(u) ?? Infinity)) continue;
    for (const e of adj.get(u) ?? []) {
      const nd = d + e.w;
      if (nd < (dist.get(e.to) ?? Infinity)) {
        dist.set(e.to, nd);
        parent.set(e.to, { prev: u, id: e.id });
        pq.push([nd, e.to]);
      }
    }
  }
  throw new Error("No legal connected stretch found between those two junctions.");
}
