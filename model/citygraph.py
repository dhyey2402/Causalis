"""Common citywide road graph, spatial/name resolution, direction validation, and turn-aware routing."""
from __future__ import annotations

from functools import lru_cache
import gzip
from heapq import heappop, heappush
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
INF = math.inf
EARTH_KM = 6371.0088

CARDINAL_ANGLES = {
    "northbound": 0.0,
    "north": 0.0,
    "nb": 0.0,
    "eastbound": 90.0,
    "east": 90.0,
    "eb": 90.0,
    "southbound": 180.0,
    "south": 180.0,
    "sb": 180.0,
    "westbound": 270.0,
    "west": 270.0,
    "wb": 270.0,
}

ROAD_ALIASES = {
    "sg highway": ["sarkhej gandhinagar highway", "sarkhej gandhinagar", "s.g. highway", "sg road", "nh147", "nh 147"],
    "sp ring road": ["sardar patel ring road"],
    "132 feet ring road": ["132 ft ring road", "132ft ring road"],
    "cg road": ["chimanlal girdharlal road", "c.g. road"],
    "subhash bridge": ["subhash chandra bose bridge", "subhas bridge"],
    "ellis bridge": ["swami vivekananda bridge", "swami vivekanand bridge", "ellis flyover"],
    "nehru bridge": ["jawaharlal nehru bridge"],
    "gandhi bridge": ["mahatma gandhi bridge", "gandhi pul"],
    "sardar bridge": ["sardar patel bridge"],
    "dadhichi bridge": ["maharshi dadhichi bridge", "rishi dadhichi bridge", "vadaj bridge"],
    "chimanbhai patel bridge": ["chimanbhai bridge", "chimanbhai patel flyover"],
    "ambedkar bridge": ["dr ambedkar bridge", "doctor ambedkar bridge"],
}


class DirectionError(ValueError):
    """Raised when a requested closure direction does not legally exist on the selection."""

    def __init__(self, message: str, *, valid_choices: list[str] | None = None, details: dict | None = None):
        super().__init__(message)
        self.valid_choices = valid_choices or []
        self.details = details or {}


class AmbiguousRoadError(ValueError):
    """Raised when a road query matches multiple candidate stretches or carriageways."""

    def __init__(self, message: str, *, candidates: list[dict] | None = None):
        super().__init__(message)
        self.candidates = candidates or []


def normalize_text(text: str) -> str:
    cleaned = re.sub(r"[.\-_/]+", " ", (text or "").strip().casefold())
    return " ".join(cleaned.split())


def haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    rlon1, rlat1, rlon2, rlat2 = map(math.radians, (lon1, lat1, lon2, lat2))
    a = math.sin((rlat2 - rlat1) / 2.0) ** 2 + math.cos(rlat1) * math.cos(rlat2) * math.sin((rlon2 - rlon1) / 2.0) ** 2
    return 2.0 * EARTH_KM * math.asin(math.sqrt(min(1.0, a)))


def bearing_deg(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    mid_lat = math.radians((lat1 + lat2) / 2.0)
    dx = (lon2 - lon1) * math.cos(mid_lat)
    dy = lat2 - lat1
    if abs(dx) < 1e-12 and abs(dy) < 1e-12:
        return 0.0
    ang = math.degrees(math.atan2(dx, dy))
    return (ang + 360.0) % 360.0


def cardinal_from_bearing(deg: float) -> str:
    idx = int(((deg + 45.0) % 360.0) // 90.0)
    return ("northbound", "eastbound", "southbound", "westbound")[idx]


def angle_diff_deg(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return 360.0 - d if d > 180.0 else d


@lru_cache(maxsize=4)
def load_city(path: str | Path | None = None) -> dict:
    if path is None:
        gz = ROOT / "data" / "city.json.gz"
        plain = ROOT / "data" / "city.json"
        target = plain if plain.is_file() else gz
    else:
        target = Path(path)
    if target.suffix == ".gz":
        return json.loads(gzip.decompress(target.read_bytes()).decode("utf8"))
    return json.loads(target.read_text(encoding="utf8"))


def normalize_direction_token(token: str | None) -> str | None:
    if not token:
        return None
    norm = normalize_text(token)
    if norm in ("both", "both directions", "all", "full", "two way", "bidirectional"):
        return "both"
    if norm in ("a_to_b", "a to b", "forward"):
        return "a_to_b"
    if norm in ("b_to_a", "b to a", "reverse", "backward"):
        return "b_to_a"
    if norm in CARDINAL_ANGLES:
        deg = CARDINAL_ANGLES[norm]
        return cardinal_from_bearing(deg)
    return None


def link_bearing(link: dict, node_by_id: dict[str, dict]) -> float:
    a, b = node_by_id[link["a"]], node_by_id[link["b"]]
    return bearing_deg(a["lon"], a["lat"], b["lon"], b["lat"])


def valid_directions_for_links(
    selected_links: list[dict], node_by_id: dict[str, dict]
) -> dict:
    """Summarize exact legal travel directions present on the selected links."""
    has_fwd = any(l.get("direction", "both") in ("both", "a_to_b") for l in selected_links)
    has_rev = any(l.get("direction", "both") in ("both", "b_to_a") for l in selected_links)
    fwd_angles = [link_bearing(l, node_by_id) for l in selected_links if l.get("direction", "both") in ("both", "a_to_b")]
    rev_angles = [(link_bearing(l, node_by_id) + 180.0) % 360.0 for l in selected_links if l.get("direction", "both") in ("both", "b_to_a")]

    choices = []
    if has_fwd:
        avg_fwd = math.degrees(math.atan2(
            sum(math.sin(math.radians(a)) for a in fwd_angles),
            sum(math.cos(math.radians(a)) for a in fwd_angles),
        )) % 360.0
        choices.append({"id": "a_to_b", "cardinal": cardinal_from_bearing(avg_fwd), "bearing_deg": round(avg_fwd, 1)})
    if has_rev:
        avg_rev = math.degrees(math.atan2(
            sum(math.sin(math.radians(a)) for a in rev_angles),
            sum(math.cos(math.radians(a)) for a in rev_angles),
        )) % 360.0
        choices.append({"id": "b_to_a", "cardinal": cardinal_from_bearing(avg_rev), "bearing_deg": round(avg_rev, 1)})
    cardinals = list(dict.fromkeys(c["cardinal"] for c in choices))
    if len(choices) >= 2:
        cardinals.append("both")
    return {"legal_arcs": choices, "valid_choices": cardinals, "is_one_way": not (has_fwd and has_rev)}


def resolve_direction_arcs(
    selected_indices: list[int],
    requested_direction: str | None,
    links: list[dict],
    node_by_id: dict[str, dict],
) -> tuple[list[int], str]:
    """Map selected physical link indices and requested direction to exact directed arc indices (2*i, 2*i+1)."""
    if not selected_indices:
        raise ValueError("Select at least one road segment.")
    selected_links = [links[i] for i in selected_indices]
    info = valid_directions_for_links(selected_links, node_by_id)
    req_raw = normalize_direction_token(requested_direction)
    if requested_direction and req_raw is None:
        raise DirectionError(
            f"Unsupported direction {requested_direction!r}. Valid choices for this road: {', '.join(info['valid_choices'])}.",
            valid_choices=info["valid_choices"],
            details=info,
        )

    if req_raw is None or req_raw == "both":
        arcs = []
        for idx in selected_indices:
            d = links[idx].get("direction", "both")
            if d in ("both", "a_to_b"):
                arcs.append(2 * idx)
            if d in ("both", "b_to_a"):
                arcs.append(2 * idx + 1)
        resolved_dir = "both" if (info["valid_choices"] and "both" in info["valid_choices"]) else info["valid_choices"][0]
        return arcs, resolved_dir

    if req_raw in ("a_to_b", "b_to_a"):
        arcs = []
        for idx in selected_indices:
            d = links[idx].get("direction", "both")
            if req_raw == "a_to_b" and d in ("both", "a_to_b"):
                arcs.append(2 * idx)
            elif req_raw == "b_to_a" and d in ("both", "b_to_a"):
                arcs.append(2 * idx + 1)
        if not arcs:
            raise DirectionError(
                f"Direction {req_raw} is not permitted on this one-way road. Valid choices: {', '.join(info['valid_choices'])}.",
                valid_choices=info["valid_choices"],
                details=info,
            )
        return arcs, req_raw

    # Cardinal direction requested (northbound / southbound / eastbound / westbound)
    target_deg = CARDINAL_ANGLES[req_raw]
    # First verify overall selection orientation vs requested cardinal
    matching_arcs = []
    for idx in selected_indices:
        link = links[idx]
        d = link.get("direction", "both")
        fwd_deg = link_bearing(link, node_by_id)
        rev_deg = (fwd_deg + 180.0) % 360.0
        fwd_diff = angle_diff_deg(fwd_deg, target_deg)
        rev_diff = angle_diff_deg(rev_deg, target_deg)
        if d == "both":
            if fwd_diff <= 65.0 and fwd_diff <= rev_diff:
                matching_arcs.append(2 * idx)
            elif rev_diff <= 65.0 and rev_diff < fwd_diff:
                matching_arcs.append(2 * idx + 1)
        elif d == "a_to_b":
            if fwd_diff <= 65.0:
                matching_arcs.append(2 * idx)
        elif d == "b_to_a":
            if rev_diff <= 65.0:
                matching_arcs.append(2 * idx + 1)

    if not matching_arcs:
        road_name = selected_links[0].get("name", "Selected road")
        raise DirectionError(
            f"{road_name} does not carry legal {req_raw} traffic on the selected carriageway. "
            f"Valid choices here: {', '.join(info['valid_choices'])}.",
            valid_choices=info["valid_choices"],
            details=info,
        )
    return matching_arcs, req_raw


class CityGraph:
    """Turn-restriction-aware directed road network built from the common city JSON."""

    def __init__(self, city: dict):
        self.city = city
        self.nodes = city["nodes"]
        self.links = city["links"]
        self.node_by_id = {n["id"]: n for n in self.nodes}
        self.node_index = {n["id"]: i for i, n in enumerate(self.nodes)}
        self.link_index = {l["id"]: i for i, l in enumerate(self.links)}
        self.num_nodes = len(self.nodes)

        # Physical link arrays: 2*i is a->b, 2*i+1 is b->a
        num_arcs = 2 * len(self.links)
        self.arc_src = [0] * num_arcs
        self.arc_dst = [0] * num_arcs
        self.arc_active = [False] * num_arcs
        self.arc_dry_min = [INF] * num_arcs
        self.arc_capacity_vpm = [0.0] * num_arcs
        self.arc_storage_veh = [10] * num_arcs
        self.arc_lanes = [1] * num_arcs

        for i, l in enumerate(self.links):
            u = self.node_index[l["a"]]
            v = self.node_index[l["b"]]
            d = l.get("direction", "both")
            km = float(l["length_km"])
            spd = max(5.0, float(l["speed_kph"]))
            dry_min = 60.0 * km / spd
            cap = float(l["capacity_vpm"])
            lanes = max(1, int(l.get("lanes", 1)))
            storage = max(3, int(round(km * lanes * 140.0)))
            for arc, s, t, ok in ((2 * i, u, v, d != "b_to_a"), (2 * i + 1, v, u, d != "a_to_b")):
                self.arc_src[arc] = s
                self.arc_dst[arc] = t
                self.arc_active[arc] = ok
                if ok:
                    self.arc_dry_min[arc] = dry_min
                    self.arc_capacity_vpm[arc] = cap
                    self.arc_lanes[arc] = lanes
                    self.arc_storage_veh[arc] = storage

        # Turn restrictions: map restricted via_node -> forbidden (in_arc, out_arc)
        self.forbidden_turns: dict[int, set[int]] = {}
        self.restricted_nodes: set[int] = set()
        raw_out = [[] for _ in range(self.num_nodes)]
        raw_in = [[] for _ in range(self.num_nodes)]
        for arc in range(num_arcs):
            if self.arc_active[arc]:
                raw_out[self.arc_src[arc]].append(arc)
                raw_in[self.arc_dst[arc]].append(arc)
        self.node_out_arcs = raw_out
        self.node_in_arcs = raw_in

        for tr in city.get("turn_restrictions", []):
            via_id = tr.get("via_node")
            if via_id not in self.node_index:
                continue
            via_idx = self.node_index[via_id]
            from_li = self.link_index.get(tr.get("from_link"))
            to_li = self.link_index.get(tr.get("to_link"))
            if from_li is None or to_li is None:
                continue
            in_arcs = [a for a in (2 * from_li, 2 * from_li + 1) if self.arc_active[a] and self.arc_dst[a] == via_idx]
            out_arcs = [a for a in (2 * to_li, 2 * to_li + 1) if self.arc_active[a] and self.arc_src[a] == via_idx]
            if not in_arcs or not out_arcs:
                continue
            kind = (tr.get("kind") or "").lower()
            self.restricted_nodes.add(via_idx)
            if kind.startswith("only_"):
                allowed = set(out_arcs)
                for ia in in_arcs:
                    for oa in raw_out[via_idx]:
                        if oa not in allowed:
                            self.forbidden_turns.setdefault(ia, set()).add(oa)
            else:
                for ia in in_arcs:
                    self.forbidden_turns.setdefault(ia, set()).update(out_arcs)

        # Build expanded router topology where restricted junctions map to:
        #   - node_idx: origin-only state (can take all out_arcs)
        #   - sink_state[node_idx]: destination-only state (receives 0-cost from port states)
        #   - port_state[in_arc]: receives in_arc, emits allowed out_arcs + 0-cost to sink_state[via]
        self.sink_state: dict[int, int] = {}
        self.port_state: dict[int, int] = {}
        next_state = self.num_nodes
        for v in sorted(self.restricted_nodes):
            self.sink_state[v] = next_state
            next_state += 1
            for ia in raw_in[v]:
                self.port_state[ia] = next_state
                next_state += 1
        self.num_router_states = next_state

        # Router adjacency: list of (target_state, arc_idx_or_neg1_for_zero)
        self.router_adj: list[list[tuple[int, int]]] = [[] for _ in range(next_state)]
        self.router_rev: list[list[tuple[int, int]]] = [[] for _ in range(next_state)]
        for u in range(self.num_nodes):
            for arc in raw_out[u]:
                v = self.arc_dst[arc]
                target = self.port_state[arc] if v in self.restricted_nodes else v
                self.router_adj[u].append((target, arc))
                self.router_rev[target].append((u, arc))

        for v in sorted(self.restricted_nodes):
            sink = self.sink_state[v]
            for ia in raw_in[v]:
                pstate = self.port_state[ia]
                self.router_adj[pstate].append((sink, -1))
                self.router_rev[sink].append((pstate, -1))
                banned = self.forbidden_turns.get(ia, ())
                for oa in raw_out[v]:
                    if oa in banned:
                        continue
                    nxt_v = self.arc_dst[oa]
                    nxt_target = self.port_state[oa] if nxt_v in self.restricted_nodes else nxt_v
                    self.router_adj[pstate].append((nxt_target, oa))
                    self.router_rev[nxt_target].append((pstate, oa))

    def dest_state(self, node_idx: int) -> int:
        return self.sink_state.get(node_idx, node_idx)

    def astar_path(
        self,
        source_idx: int,
        target_idx: int,
        arc_costs: list[float] | None = None,
        max_speed_kph: float = 80.0,
    ) -> tuple[float, list[int]]:
        """Turn-aware A* shortest path on the common graph. Returns (cost_min, arc_indices)."""
        if source_idx == target_idx:
            return 0.0, []
        costs = arc_costs or self.arc_dry_min
        goal_state = self.dest_state(target_idx)
        tnode = self.nodes[target_idx]
        tlon, tlat = tnode["lon"], tnode["lat"]
        min_per_km = 60.0 / max_speed_kph

        # Map every router state to its physical node index for admissible heuristic
        state_node = list(range(self.num_nodes)) + [0] * (self.num_router_states - self.num_nodes)
        for v, s in self.sink_state.items():
            state_node[s] = v
        for ia, p in self.port_state.items():
            state_node[p] = self.arc_dst[ia]

        def heur(st: int) -> float:
            n = self.nodes[state_node[st]]
            return haversine_km(n["lon"], n["lat"], tlon, tlat) * min_per_km

        dist = {source_idx: 0.0}
        prev: dict[int, tuple[int, int]] = {}
        heap = [(heur(source_idx), 0.0, source_idx)]
        adj = self.router_adj
        while heap:
            _, d, u = heappop(heap)
            if u == goal_state:
                arcs = []
                cur = goal_state
                while cur != source_idx:
                    p_state, arc = prev[cur]
                    if arc >= 0:
                        arcs.append(arc)
                    cur = p_state
                arcs.reverse()
                return d, arcs
            if d > dist.get(u, INF):
                continue
            for v, arc in adj[u]:
                c = 0.0 if arc < 0 else costs[arc]
                if not math.isfinite(c):
                    continue
                nd = d + c
                if nd < dist.get(v, INF):
                    dist[v] = nd
                    prev[v] = (u, arc)
                    heappush(heap, (nd + heur(v), nd, v))
        return INF, []

    def shortest_tree(
        self,
        source_idx: int,
        arc_costs: list[float] | None = None,
        cutoff_min: float = INF,
        reverse: bool = False,
    ) -> tuple[list[float], list[int]]:
        """Single-source (or reverse to target) Dijkstra returning physical node distances."""
        costs = arc_costs or self.arc_dry_min
        start_st = self.dest_state(source_idx) if reverse else source_idx
        dist = [INF] * self.num_router_states
        dist[start_st] = 0.0
        heap = [(0.0, start_st)]
        adj = self.router_rev if reverse else self.router_adj
        while heap:
            d, u = heappop(heap)
            if d > dist[u] or d > cutoff_min:
                continue
            for v, arc in adj[u]:
                c = 0.0 if arc < 0 else costs[arc]
                if not math.isfinite(c):
                    continue
                nd = d + c
                if nd < dist[v] and nd <= cutoff_min:
                    dist[v] = nd
                    heappush(heap, (nd, v))
        if reverse:
            node_dist = [dist[i] if i != source_idx else 0.0 for i in range(self.num_nodes)]
        else:
            node_dist = [dist[self.dest_state(i)] if i != source_idx else 0.0 for i in range(self.num_nodes)]
        return node_dist, dist


def expand_aliases(query: str) -> list[str]:
    norm = normalize_text(query)
    variants = [norm]
    for canon, aliases in ROAD_ALIASES.items():
        all_forms = [canon, *(normalize_text(a) for a in aliases)]
        for form in all_forms:
            if form in norm:
                for alt in all_forms:
                    if alt != form:
                        variants.append(norm.replace(form, alt))
    return list(dict.fromkeys(variants))


def group_named_road_stretches(city: dict, query: str) -> list[dict]:
    """Find connected stretches/carriageways matching a road query for disambiguation."""
    variants = expand_aliases(query)
    links = city["links"]
    nodes = {n["id"]: n for n in city["nodes"]}

    matched_indices = []
    for i, l in enumerate(links):
        fields = [l.get("name", ""), l.get("name_gu", ""), l.get("ref", ""), l.get("group_id", ""), *(l.get("aliases") or [])]
        hay = " ".join(normalize_text(f) for f in fields if f)
        if any(v and v in hay for v in variants):
            matched_indices.append(i)
    if not matched_indices:
        return []

    # Partition by (group_id or road base name, coarse direction bucket / connected component)
    by_comp: list[dict] = []
    adj = {}
    for i in matched_indices:
        l = links[i]
        adj.setdefault(l["a"], []).append(i)
        adj.setdefault(l["b"], []).append(i)

    # Group separate carriageways vs two-way stretches
    visited = set()
    for i in matched_indices:
        if i in visited:
            continue
        l0 = links[i]
        d0 = l0.get("direction", "both")
        # For one-way carriageways, stay on same orientation hemisphere so NB and SB stay distinct!
        bearing0 = link_bearing(l0, nodes)
        stack = [i]
        comp = []
        visited.add(i)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            lc = links[cur]
            for end in (lc["a"], lc["b"]):
                for nb in adj.get(end, ()):
                    if nb in visited:
                        continue
                    lnb = links[nb]
                    if (lnb.get("direction", "both") == "both") != (d0 == "both"):
                        continue
                    if d0 != "both" and angle_diff_deg(link_bearing(lnb, nodes), bearing0) > 75.0:
                        continue
                    visited.add(nb)
                    stack.append(nb)
        comp.sort()
        total_km = sum(links[k]["length_km"] for k in comp)
        info = valid_directions_for_links([links[k] for k in comp], nodes)
        comp_nodes = [nodes[links[k]["a"]] for k in comp] + [nodes[links[k]["b"]] for k in comp]
        cx = sum(n["lon"] for n in comp_nodes) / len(comp_nodes)
        cy = sum(n["lat"] for n in comp_nodes) / len(comp_nodes)
        label = links[comp[0]].get("name", "Road")
        if info["is_one_way"]:
            label += f" ({info['valid_choices'][0]})"
        by_comp.append({
            "label": label,
            "link_indices": comp,
            "link_ids": [links[k]["id"] for k in comp],
            "length_km": round(total_km, 2),
            "segment_count": len(comp),
            "valid_directions": info["valid_choices"],
            "is_one_way": info["is_one_way"],
            "centroid": [round(cx, 5), round(cy, 5)],
        })
    by_comp.sort(key=lambda c: (-c["length_km"], c["label"]))
    return by_comp


def resolve_stretch_between_nodes(
    city: dict,
    from_node_id: str,
    to_node_id: str,
    *,
    preferred_name: str | None = None,
    prefer_oneway_match: bool = True,
) -> list[int]:
    """Resolve a continuous stretch of road links between two clicked junctions."""
    node_idx = {n["id"]: i for i, n in enumerate(city["nodes"])}
    if from_node_id not in node_idx or to_node_id not in node_idx:
        raise ValueError("Selected start or end junction does not exist in the city graph.")
    if from_node_id == to_node_id:
        raise ValueError("Start and end junctions must be distinct.")

    links = city["links"]
    adj = {}
    pref_norm = normalize_text(preferred_name) if preferred_name else ""
    for i, l in enumerate(links):
        name_hit = pref_norm and pref_norm in normalize_text(l.get("name", ""))
        w = l["length_km"] * (0.25 if name_hit else 3.0 if pref_norm else 1.0)
        d = l.get("direction", "both")
        # Allow traversing along legal forward direction first; if prefer_oneway_match=False also undirected
        if d in ("both", "a_to_b") or not prefer_oneway_match:
            adj.setdefault(l["a"], []).append((l["b"], i, w))
        if d in ("both", "b_to_a") or not prefer_oneway_match:
            adj.setdefault(l["b"], []).append((l["a"], i, w))

    dist = {from_node_id: 0.0}
    parent = {}
    heap = [(0.0, from_node_id)]
    while heap:
        d, u = heappop(heap)
        if u == to_node_id:
            indices = []
            cur = to_node_id
            while cur != from_node_id:
                p, li = parent[cur]
                indices.append(li)
                cur = p
            indices.reverse()
            return indices
        if d > dist.get(u, INF):
            continue
        for v, li, w in adj.get(u, ()):
            nd = d + w
            if nd < dist.get(v, INF):
                dist[v] = nd
                parent[v] = (u, li)
                heappush(heap, (nd, v))
    if prefer_oneway_match:
        return resolve_stretch_between_nodes(city, from_node_id, to_node_id, preferred_name=preferred_name, prefer_oneway_match=False)
    raise ValueError("No connected road stretch found between those two junctions.")
