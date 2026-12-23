"""Dynamic citywide mesoscopic traffic simulator with spatial queue spillback and turn restrictions."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from hashlib import sha256
from heapq import heappop, heappush
import json
import math
import random
import threading

from .neighbourhood import opportunities, paths
from .citygraph import CityGraph, INF, haversine_km

_SKIM_LOCK = threading.Lock()

POLICIES = ("baseline", "closure", "managed_diversion")
POLICY_META = {
    "baseline": (
        "Open-road baseline",
        "No planned closure. Same demand, weather, and traffic snapshot.",
    ),
    "closure": (
        "Closure (ordinary rerouting)",
        "Applies closure during the selected window; drivers reroute reactively onto open roads and consume capacity.",
    ),
    "managed_diversion": (
        "Managed diversion trial",
        "Modeled arterial guidance and junction capacity adjustment.",
    ),
}


@dataclass(slots=True)
class SimTrip:
    uid: int
    depart_min: int
    origin_node: int
    dest_node: int
    pre_min: float
    post_min: float
    cur_node: int
    cur_in_arc: int = -1
    route: tuple[int, ...] = ()
    route_idx: int = 0
    finish_at: float = 0.0
    spillback_since: int = -1
    aware: bool = True
    is_probe: bool = False


class SubNetwork:
    """Turn-aware extracted simulation subnetwork embedded inside the full CityGraph."""

    def __init__(
        self,
        graph: CityGraph,
        sub_link_indices: list[int],
        closed_arcs: set[int],
        diversion_arcs: set[int],
        diversion_junctions: set[int],
    ):
        self.graph = graph
        self.sub_links = sorted(set(sub_link_indices))
        self.sub_link_set = set(self.sub_links)
        self.closed_arcs = set(closed_arcs)
        self.diversion_arcs = set(diversion_arcs)
        self.diversion_junctions = set(diversion_junctions)

        sub_node_set: set[int] = set()
        for li in self.sub_links:
            sub_node_set.add(graph.arc_src[2 * li])
            sub_node_set.add(graph.arc_dst[2 * li])
        self.sub_nodes = sorted(sub_node_set)
        self.node_to_local = {n: i for i, n in enumerate(self.sub_nodes)}
        self.num_nodes = len(self.sub_nodes)

        self.arcs: list[int] = []  # global arc indices active in subnetwork
        self.arc_to_local: dict[int, int] = {}
        self.local_src: list[int] = []
        self.local_dst: list[int] = []
        self.dry_min: list[float] = []
        self.cap_vpm: list[float] = []
        self.storage_veh: list[int] = []
        self.exposure: list[float] = []
        self.highway: list[str] = []

        for li in self.sub_links:
            link = graph.links[li]
            exp = float(link.get("exposure", 0.35))
            hw = link.get("highway", "residential")
            for g_arc in (2 * li, 2 * li + 1):
                if not graph.arc_active[g_arc]:
                    continue
                la = len(self.arcs)
                self.arcs.append(g_arc)
                self.arc_to_local[g_arc] = la
                self.local_src.append(self.node_to_local[graph.arc_src[g_arc]])
                self.local_dst.append(self.node_to_local[graph.arc_dst[g_arc]])
                self.dry_min.append(graph.arc_dry_min[g_arc])
                self.cap_vpm.append(graph.arc_capacity_vpm[g_arc])
                self.storage_veh.append(graph.arc_storage_veh[g_arc])
                self.exposure.append(exp)
                self.highway.append(hw)

        self.num_arcs = len(self.arcs)
        self.out_arcs: list[list[int]] = [[] for _ in range(self.num_nodes)]
        self.in_arcs: list[list[int]] = [[] for _ in range(self.num_nodes)]
        for la in range(self.num_arcs):
            self.out_arcs[self.local_src[la]].append(la)
            self.in_arcs[self.local_dst[la]].append(la)

        # Map forbidden turns inside subnetwork using local arc indices
        self.forbidden: dict[int, set[int]] = {}
        self.restricted_local_nodes: set[int] = set()
        for la, g_in in enumerate(self.arcs):
            banned_global = graph.forbidden_turns.get(g_in)
            if not banned_global:
                continue
            banned_local = {self.arc_to_local[ga] for ga in banned_global if ga in self.arc_to_local}
            if banned_local:
                self.forbidden[la] = banned_local
                self.restricted_local_nodes.add(self.local_dst[la])

        # Port expansion for reverse Dijkstra on subnetwork
        self.sink_state: dict[int, int] = {}
        self.port_state: dict[int, int] = {}
        next_st = self.num_nodes
        for ln in sorted(self.restricted_local_nodes):
            self.sink_state[ln] = next_st
            next_st += 1
            for ia in self.in_arcs[ln]:
                self.port_state[ia] = next_st
                next_st += 1
        self.num_states = next_st

        self.rev_adj: list[list[tuple[int, int]]] = [[] for _ in range(next_st)]
        self.fwd_adj: list[list[tuple[int, int]]] = [[] for _ in range(next_st)]
        for u in range(self.num_nodes):
            for la in self.out_arcs[u]:
                v = self.local_dst[la]
                tgt = self.port_state[la] if v in self.restricted_local_nodes else v
                self.fwd_adj[u].append((tgt, la))
                self.rev_adj[tgt].append((u, la))
        for ln in sorted(self.restricted_local_nodes):
            sink = self.sink_state[ln]
            for ia in self.in_arcs[ln]:
                pst = self.port_state[ia]
                self.fwd_adj[pst].append((sink, -1))
                self.rev_adj[sink].append((pst, -1))
                banned = self.forbidden.get(ia, ())
                for oa in self.out_arcs[ln]:
                    if oa in banned:
                        continue
                    nv = self.local_dst[oa]
                    ntgt = self.port_state[oa] if nv in self.restricted_local_nodes else nv
                    self.fwd_adj[pst].append((ntgt, oa))
                    self.rev_adj[ntgt].append((pst, oa))


class SubRouter:
    """Turn-aware destination shortest-path tree over SubNetwork."""

    def __init__(self, sub: SubNetwork, costs: list[float]):
        self.sub = sub
        self.costs = costs
        self.cache: dict[int, tuple[list[float], list[int], list[int]]] = {}

    def tree(self, dest_local: int, forward=False):
        key = ~dest_local if forward else dest_local
        if key in self.cache:
            return self.cache[key]
        sub = self.sub
        costs = self.costs
        rev = sub.fwd_adj if forward else sub.rev_adj
        goal = dest_local if forward else sub.sink_state.get(dest_local, dest_local)
        dist = [INF] * sub.num_states
        next_st = [-1] * sub.num_states
        next_arc = [-1] * sub.num_states
        dist[goal] = 0.0
        heap = [(0.0, goal)]
        while heap:
            d, at = heappop(heap)
            if d != dist[at]:
                continue
            for prev_st, la in rev[at]:
                c = 0.0 if la < 0 else costs[la]
                if not math.isfinite(c):
                    continue
                nd = d + c
                if nd < dist[prev_st]:
                    dist[prev_st] = nd
                    next_st[prev_st] = at
                    next_arc[prev_st] = la
                    heappush(heap, (nd, prev_st))
        res = (dist, next_st, next_arc)
        if len(self.cache)>=max(4,min(128,400000//sub.num_states)):
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = res
        return res

    def path(self, start_local: int, start_in_arc: int, dest_local: int) -> tuple[int, ...] | None:
        if start_local == dest_local:
            return ()
        sub = self.sub
        st = sub.port_state.get(start_in_arc, start_local) if start_in_arc >= 0 and start_local in sub.restricted_local_nodes else start_local
        if start_in_arc<0 and start_local in getattr(sub,"hubs",()):
            dist,prev,via=self.tree(start_local,True)
            cur=sub.sink_state.get(dest_local,dest_local)
            if not math.isfinite(dist[cur]): return None
            path=[]
            while cur!=start_local:
                if via[cur]>=0: path.append(via[cur])
                cur=prev[cur]
            return tuple(reversed(path))
        dist, next_st, next_arc = self.tree(dest_local)
        if not math.isfinite(dist[st]):
            return None
        route: list[int] = []
        cur = st
        guard = 0
        max_hops = sub.num_states + 5
        while cur != sub.sink_state.get(dest_local, dest_local) and cur != dest_local:
            la = next_arc[cur]
            nxt = next_st[cur]
            if nxt < 0 or guard > max_hops:
                return None
            if la >= 0:
                route.append(la)
            cur = nxt
            guard += 1
        return tuple(route)


def _baseline_zone_skims(graph: CityGraph, zone_nodes: list[int]) -> dict[int, tuple[dict[int,float], dict[int, tuple[int, int]]]]:
    """Compute or retrieve cached dry shortest-path trees for citywide TAZs on full CityGraph."""
    key = tuple(zone_nodes)
    cache = getattr(graph, "_zone_skim_cache", None)
    if cache is not None and cache.get("key") == key:
        return cache["trees"]
    with _SKIM_LOCK:
        cache = getattr(graph, "_zone_skim_cache", None)
        if cache is not None and cache.get("key") == key:
            return cache["trees"]

        goal_states = {graph.dest_state(z): z for z in zone_nodes}
        trees: dict[int, tuple[dict[int,float], dict[int, tuple[int, int]]]] = {}
        costs = graph.arc_dry_min
        adj = graph.router_adj
        for znode in zone_nodes:
            dist = [INF] * graph.num_router_states
            parent: dict[int, tuple[int, int]] = {}
            remaining = set(goal_states) - {graph.dest_state(znode)}
            dist[znode] = 0.0
            heap = [(0.0, znode)]
            while heap:
                d, u = heappop(heap)
                if d != dist[u]:
                    continue
                if u in remaining:
                    remaining.discard(u)
                    if not remaining:
                        break
                for v, arc in adj[u]:
                    c = 0.0 if arc < 0 else costs[arc]
                    if not math.isfinite(c):
                        continue
                    nd = d + c
                    if nd < dist[v]:
                        dist[v] = nd
                        parent[v] = (u, arc)
                        heappush(heap, (nd, v))
            # Cache only paths ending at zone destinations, not millions
            # of unrelated citywide Dijkstra states per server worker.
            kept = {}
            for state in goal_states:
                while state != znode and state not in kept and state in parent:
                    kept[state] = parent[state]
                    state = parent[state][0]
            trees[znode] = ({goal:dist[goal] for goal in goal_states}, kept)
        graph._zone_skim_cache = {"key": key, "trees": trees}
        return trees


def _reconstruct_global_path(graph: CityGraph, parent: dict[int, tuple[int, int]], src_node: int, dst_node: int) -> list[int] | None:
    if src_node == dst_node:
        return []
    goal = graph.dest_state(dst_node)
    if goal not in parent:
        return None
    arcs: list[int] = []
    cur = goal
    while cur != src_node:
        p, arc = parent[cur]
        if arc >= 0:
            arcs.append(arc)
        cur = p
    arcs.reverse()
    return arcs


def prepare_citywide_scenario(
    graph: CityGraph,
    closed_arcs: set[int],
    *,
    od_origin_id: str | None = None,
    od_dest_id: str | None = None,
    hospital_id: str | None = None,
    local_radius_min: float = 3.5,
    od_counts=None,
    activity_weights=None,
) -> dict:
    """Select active subnetwork dynamically on the full citywide graph and audit detour containment."""
    city = graph.city
    zones = city.get("zones") or []
    zone_nodes = [graph.node_index[z["node_id"]] for z in zones if z.get("node_id") in graph.node_index]
    if not zone_nodes:
        # Fallback if a small test fixture has no explicit zones
        zone_nodes = [i for i, n in enumerate(graph.nodes) if n.get("population", 0) > 0 or n.get("kind") in ("district", "hospital", "shelter")]
        if not zone_nodes:
            zone_nodes = list(range(min(20, graph.num_nodes)))

    hospitals = [graph.node_index[h["node_id"]] for h in (city.get("hospitals") or []) if h.get("node_id") in graph.node_index]
    if not hospitals:
        hospitals = [i for i, n in enumerate(graph.nodes) if n.get("kind") == "hospital"]

    od_src = graph.node_index.get(od_origin_id) if od_origin_id else None
    od_dst = graph.node_index.get(od_dest_id) if od_dest_id else None
    if od_src is None and zone_nodes:
        od_src = zone_nodes[0]
    if od_dst is None and len(zone_nodes) > 1:
        od_dst = zone_nodes[len(zone_nodes) // 2]

    hosp_target = graph.node_index.get(hospital_id) if (hospital_id and hospital_id in graph.node_index) else None

    # 1. Local spillback neighborhood around closed arcs (both forward downstream and reverse upstream)
    local_nodes: set[int] = set()
    closure_seeds: list[int] = []
    for ga in closed_arcs:
        closure_seeds.append(graph.arc_src[ga])
        closure_seeds.append(graph.arc_dst[ga])
        local_nodes.add(graph.arc_src[ga])
        local_nodes.add(graph.arc_dst[ga])

    candidates = sorted(set(closure_seeds))
    # Include both ends even on long stretches.
    if len(candidates) > 6:
        ends = {graph.arc_src[a] for a in closed_arcs} ^ {graph.arc_dst[a] for a in closed_arcs}
        candidates = sorted(ends)[:6] + [n for n in candidates if n not in ends][:max(0,6-len(ends))]
    for seed_n in candidates:
        fdist, _ = graph.shortest_tree(seed_n, cutoff_min=local_radius_min, reverse=False)
        rdist, _ = graph.shortest_tree(seed_n, cutoff_min=local_radius_min, reverse=True)
        for i, d in enumerate(fdist):
            if d <= local_radius_min:
                local_nodes.add(i)
        for i, d in enumerate(rdist):
            if d <= local_radius_min:
                local_nodes.add(i)

    sub_link_set: set[int] = set()
    for li, _ in enumerate(graph.links):
        u, v = graph.arc_src[2 * li], graph.arc_dst[2 * li]
        if u in local_nodes and v in local_nodes:
            sub_link_set.add(li)
    # Also ensure closed links themselves are included
    for ga in closed_arcs:
        sub_link_set.add(ga // 2)

    # 2. Baseline zone skims & affected OD identification on FULL citywide graph
    base_trees = _baseline_zone_skims(graph, zone_nodes)
    affected_pairs: list[tuple[int, int, list[int], float]] = []
    background_paths: list[tuple[int, int, list[int], float]] = []

    for oz in zone_nodes:
        dist_arr, parent = base_trees[oz]
        for dz in zone_nodes:
            if oz == dz:
                continue
            path = _reconstruct_global_path(graph, parent, oz, dz)
            if not path:
                continue
            touches_closure = any(a in closed_arcs for a in path)
            near_corridor = (oz in local_nodes and dz in local_nodes)
            t_min = dist_arr[graph.dest_state(dz)]
            if touches_closure or near_corridor:
                affected_pairs.append((oz, dz, path, t_min))
                for a in path:
                    sub_link_set.add(a // 2)
            else:
                background_paths.append((oz, dz, path, t_min))

    # 3. Compute citywide detour paths on (G_city \ closed_arcs) only for origins whose baseline crossed closure
    detour_costs = list(graph.arc_dry_min)
    for ga in closed_arcs:
        detour_costs[ga] = INF

    detour_link_freq: dict[int, int] = {}
    detour_targets_by_origin: dict[int, list[int]] = {}
    for oz, dz, base_path, _ in affected_pairs:
        if any(a in closed_arcs for a in base_path):
            lst = detour_targets_by_origin.setdefault(oz, [])
            if dz not in lst:
                lst.append(dz)

    detour_paths_all: list[list[int]] = []
    adj = graph.router_adj
    for oz in sorted(detour_targets_by_origin):
        dz_list = detour_targets_by_origin[oz]
        if len(dz_list) <= 3:
            for dz in dz_list:
                _, dpath = graph.astar_path(oz, dz, detour_costs)
                if dpath:
                    detour_paths_all.append(dpath)
                    for a in dpath:
                        sub_link_set.add(a // 2)
                        if a not in closed_arcs:
                            detour_link_freq[a] = detour_link_freq.get(a, 0) + 1
            continue

        dist = [INF] * graph.num_router_states
        parent: dict[int, tuple[int, int]] = {}
        remaining = {graph.dest_state(dz) for dz in dz_list}
        dist[oz] = 0.0
        heap = [(0.0, oz)]
        while heap:
            d, u = heappop(heap)
            if d != dist[u]:
                continue
            if u in remaining:
                remaining.discard(u)
                if not remaining:
                    break
            for v, arc in adj[u]:
                c = 0.0 if arc < 0 else detour_costs[arc]
                if not math.isfinite(c):
                    continue
                nd = d + c
                if nd < dist[v]:
                    dist[v] = nd
                    parent[v] = (u, arc)
                    heappush(heap, (nd, v))
        for dz in dz_list:
            dpath = _reconstruct_global_path(graph, parent, oz, dz)
            if dpath:
                detour_paths_all.append(dpath)
                for a in dpath:
                    sub_link_set.add(a // 2)
                    if a not in closed_arcs:
                        detour_link_freq[a] = detour_link_freq.get(a, 0) + 1

    # Generate from a fixed spatial atlas, independent of closure masks and probes.
    local_pairs = []
    # Only the dry open-road candidate paths diagnose potential coverage.
    # They never condition sampling on a closure.
    potential = set() if od_counts else {(o,d) for o,d,path,_ in affected_pairs if closed_arcs.intersection(path)}
    weights = {graph.node_index[n]:(home,activity) for n,home,activity in (activity_weights or [])}
    applied_weights=set()
    hubs = set()
    if not od_counts:
        for hub,inbound,trips in opportunities(graph,local_nodes):
            hubs.add(hub)
            alternate_targets=[]
            for node,(o,d),weight,route in trips:
                home,centre=(o,d) if inbound else (d,o)
                if home in weights:
                    weight*=weights[home][0]
                    applied_weights.add(home)
                if centre in weights:
                    weight*=weights[centre][1]
                    applied_weights.add(centre)
                if weight<=0: continue
                local_pairs.append((o,d,weight,inbound))
                sub_link_set.update(a//2 for a in route)
                if closed_arcs.intersection(route):
                    potential.add((o,d))
                    alternate_targets.append(node)
            if alternate_targets:
                for _,_,alt in paths(graph,hub,alternate_targets,inbound,closed_arcs):
                    detour_paths_all.append(alt)
                    for a in alt:
                        sub_link_set.add(a//2)
                        detour_link_freq[a]=detour_link_freq.get(a,0)+1

    if od_counts:
        # Include both routes for every imported pair even beyond the local radius.
        detour_link_freq.clear()
        for o,d in sorted({(o,d) for _,o,d,_ in od_counts}):
            src,dst = graph.node_index[o],graph.node_index[d]
            _, base = graph.astar_path(src,dst,graph.arc_dry_min)
            if not base:
                raise ValueError(f"No open-road route from {o} to {d}.")
            if closed_arcs.intersection(base): potential.add((src,dst))
            _, alternate = graph.astar_path(src,dst,detour_costs)
            sub_link_set.update(a//2 for a in (*base,*alternate))
            if alternate and closed_arcs.intersection(base):
                detour_paths_all.append(alternate)
                for a in alternate:
                    detour_link_freq[a] = detour_link_freq.get(a,0)+1

    # Hospital and journey probes are read-only full-graph queries. Adding
    # their paths here used to change the demand rate and the available routes.
    # Check detour containment: every link of every citywide detour path is inside sub_link_set
    contained_paths = sum(1 for dp in detour_paths_all if all((a // 2) in sub_link_set for a in dp))
    containment_pct = (100.0 * contained_paths / len(detour_paths_all)) if detour_paths_all else 100.0

    # 4. Identify designated arterial diversion corridor & signalized junctions for managed_diversion
    diversion_arcs: set[int] = set()
    diversion_junctions: set[int] = set()
    for ga, freq in sorted(detour_link_freq.items(), key=lambda kv: -kv[1]):
        link = graph.links[ga // 2]
        if link.get("highway") in ("trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link", "tertiary"):
            diversion_arcs.add(ga)
            diversion_junctions.add(graph.arc_dst[ga])
        if len(diversion_arcs) >= 120:
            break

    sub = SubNetwork(graph, sorted(sub_link_set), closed_arcs, diversion_arcs, diversion_junctions)

    sub.hubs={sub.node_to_local[i] for i in hubs}
    # Project background flow onto subnetwork arcs, bounded to reserve >= 65% capacity headroom for modeled corridor demand
    bg_arc_load = [0.0] * sub.num_arcs
    for _, _, path, _ in background_paths:
        for ga in path:
            la = sub.arc_to_local.get(ga)
            if la is not None:
                bg_arc_load[la] += 0.025
    for la in range(sub.num_arcs):
        bg_arc_load[la] = min(sub.cap_vpm[la] * 0.35, bg_arc_load[la])

    return {
        "sub": sub,
        "od_counts": od_counts,
        "zone_nodes": zone_nodes,
        "hospitals": hospitals,
        "od_src": od_src,
        "od_dst": od_dst,
        "hosp_target": hosp_target,
        "affected_pairs": affected_pairs,
        "local_pairs": local_pairs,
        "dry_crossing_pairs": len(potential),
        "activity_nodes": [graph.nodes[i]["id"] for i in sorted(applied_weights)],
        "bg_arc_load": [0.0]*sub.num_arcs if od_counts else bg_arc_load,
        "detour_containment_pct": round(containment_pct, 2),
        "detour_paths_count": len(detour_paths_all),
        "diversion_arcs_count": len(diversion_arcs),
        "diversion_junctions_count": len(diversion_junctions),
    }


def _poisson(rng: random.Random, mean: float) -> int:
    if mean <= 0:
        return 0
    if mean > 30:
        # Normal approx for large rates keeps O(1) runtime
        val = rng.gauss(mean, math.sqrt(mean))
        return max(0, int(round(val)))
    bound, product, draws = math.exp(-mean), 1.0, 0
    while product > bound:
        product *= rng.random()
        draws += 1
    return draws - 1


def generate_citywide_demand(
    prep: dict,
    *,
    warmup_min: int,
    duration_min: int,
    recovery_min: int,
    demand_scale: float,
    diurnal_factor: float,
    rain_mm_h: float,
    seed: int,
    minute_factors=None,
    start_clock=0,
) -> dict:
    """Generate deterministic paired exogenous trip tape shared across baseline, closure, and managed_diversion."""
    sub: SubNetwork = prep["sub"]
    graph = sub.graph
    rng = random.Random(seed)
    weather_mult = rng.uniform(0.93, 1.07)
    horizon = warmup_min + duration_min + recovery_min

    if prep.get("od_counts"):
        arrivals = [[] for _ in range(horizon)]
        uid = 0
        for minute,origin,destination,count in prep["od_counts"]:
            lo = sub.node_to_local[graph.node_index[origin]]
            ld = sub.node_to_local[graph.node_index[destination]]
            for _ in range(count):
                arrivals[minute].append((uid,lo,ld,0.0,True))
                uid += 1
        return {"arrivals": arrivals, "total_trips":uid, "weather_mult":weather_mult,
                "horizon": horizon, "fingerprint":sha256(json.dumps([weather_mult,prep["od_counts"]]).encode()).hexdigest()}

    # Each pair was checked on the open network during extraction. Rates are
    # assumed trips per minute, independent of the number of added detour arcs.
    from bisect import bisect
    groups = {name: ([],[]) for name in ("inbound","outbound","regional")}
    def add(name,o,d,rate):
        pairs,cumulative=groups[name]
        pairs.append((sub.node_to_local[o],sub.node_to_local[d]))
        cumulative.append(rate+(cumulative[-1] if cumulative else 0.))
    for o,d,weight,inbound in prep["local_pairs"]:
        add("inbound" if inbound else "outbound",o,d,0.009*weight)
    for o,d,_,cost in prep["affected_pairs"]:
        pop=math.sqrt(max(1,graph.nodes[o].get("population_weight",1))*
                      max(1,graph.nodes[d].get("population_weight",1)))
        add("regional",o,d,0.14*min(2.,max(0.5,pop/100))*math.exp(-0.035*cost))
    arrivals=[[] for _ in range(horizon)]
    raw_rows=[]
    uid=0
    for t in range(horizon):
        clock=(start_clock+t-warmup_min)%1440
        tilt=0.35 if 420<=clock<660 else -0.35 if 960<=clock<1200 else 0.
        factor=minute_factors[t] if minute_factors is not None else diurnal_factor
        for name,shift in (("inbound",tilt),("outbound",-tilt),("regional",0.)):
            pairs,cumulative=groups[name]
            if not pairs: continue
            rate=cumulative[-1]*factor*demand_scale*(1+shift)
            for _ in range(_poisson(rng,rate)):
                lo,ld=pairs[min(len(pairs)-1,bisect(cumulative,rng.random()*cumulative[-1]))]
                arrivals[t].append((uid,lo,ld,0.,True))
                raw_rows.append((t,sub.sub_nodes[lo],sub.sub_nodes[ld]))
                uid+=1
    fp = sha256(json.dumps([weather_mult, raw_rows], separators=(",", ":")).encode()).hexdigest()
    return {
        "minute_factors": minute_factors,
        "horizon": horizon,
        "weather_mult": weather_mult,
        "arrivals": arrivals,
        "total_trips": uid,
        "fingerprint": fp,
    }


def _evaluate_probe_journey(
    graph: CityGraph,
    src_idx: int | None,
    dst_idx: int | None,
    *,
    sub: SubNetwork,
    arc_costs_sub: list[float],
    closed_arcs: set[int],
    active: bool,
) -> dict:
    """Compute exact citywide shortest path using simulated congested costs inside subnetwork."""
    if src_idx is None or dst_idx is None:
        return {"reachable": False, "travel_min": None, "length_km": None, "points": [], "link_ids": []}
    if src_idx == dst_idx:
        n = graph.nodes[src_idx]
        return {"reachable": True, "travel_min": 0.0, "length_km": 0.0, "points": [[n["lon"], n["lat"]]], "link_ids": []}

    costs = list(graph.arc_dry_min)
    for la, ga in enumerate(sub.arcs):
        costs[ga] = arc_costs_sub[la]
    if active:
        for ga in closed_arcs:
            costs[ga] = INF

    cost_min, arcs = graph.astar_path(src_idx, dst_idx, costs)
    if not math.isfinite(cost_min):
        return {"reachable": False, "travel_min": None, "length_km": None, "points": [], "link_ids": [], "reason": "Destination unreachable under active closure and turn restrictions."}

    pts: list[list[float]] = []
    link_ids: list[str] = []
    km = 0.0
    for i, ga in enumerate(arcs):
        li = ga // 2
        link = graph.links[li]
        link_ids.append(link["id"])
        km += float(link["length_km"])
        u_n = graph.nodes[graph.arc_src[ga]]
        v_n = graph.nodes[graph.arc_dst[ga]]
        if i == 0:
            pts.append([u_n["lon"], u_n["lat"]])
        mid_pts = link.get("lonlat_points") or []
        if ga % 2 == 1:
            mid_pts = list(reversed(mid_pts))
        for p in mid_pts:
            pts.append([p[0], p[1]])
        pts.append([v_n["lon"], v_n["lat"]])

    return {
        "reachable": True,
        "travel_min": round(cost_min, 2),
        "length_km": round(km, 3),
        "points": pts,
        "link_ids": link_ids,
    }


def _find_nearest_hospital_probe(
    graph: CityGraph,
    src_idx: int | None,
    hospital_nodes: list[int],
    *,
    sub: SubNetwork,
    arc_costs_sub: list[float],
    closed_arcs: set[int],
    active: bool,
) -> dict:
    """Single forward Dijkstra from src_idx stopping at the closest reachable mapped hospital."""
    if src_idx is None or not hospital_nodes:
        return {"reachable": False, "travel_min": None, "length_km": None, "points": [], "link_ids": []}

    costs = list(graph.arc_dry_min)
    for la, ga in enumerate(sub.arcs):
        costs[ga] = arc_costs_sub[la]
    if active:
        for ga in closed_arcs:
            costs[ga] = INF

    hosp_goals = {graph.dest_state(h): h for h in hospital_nodes}
    if graph.dest_state(src_idx) in hosp_goals:
        hnode = graph.nodes[src_idx]
        return {
            "reachable": True,
            "travel_min": 0.0,
            "length_km": 0.0,
            "points": [[hnode["lon"], hnode["lat"]]],
            "link_ids": [],
            "hospital_id": hnode["id"],
            "hospital_name": hnode.get("name", "Hospital"),
        }

    dist = [INF] * graph.num_router_states
    parent: dict[int, tuple[int, int]] = {}
    dist[src_idx] = 0.0
    heap = [(0.0, src_idx)]
    adj = graph.router_adj
    found_goal = None
    found_cost = INF
    while heap:
        d, u = heappop(heap)
        if d != dist[u]:
            continue
        if u in hosp_goals:
            found_goal = u
            found_cost = d
            break
        for v, arc in adj[u]:
            c = 0.0 if arc < 0 else costs[arc]
            if not math.isfinite(c):
                continue
            nd = d + c
            if nd < dist[v]:
                dist[v] = nd
                parent[v] = (u, arc)
                heappush(heap, (nd, v))

    if found_goal is None:
        return {
            "reachable": False,
            "travel_min": None,
            "length_km": None,
            "points": [],
            "link_ids": [],
            "reason": "No mapped hospital is reachable under active closure and turn restrictions.",
        }

    h_idx = hosp_goals[found_goal]
    arcs = _reconstruct_global_path(graph, parent, src_idx, h_idx) or []
    pts: list[list[float]] = []
    link_ids: list[str] = []
    km = 0.0
    for i, ga in enumerate(arcs):
        li = ga // 2
        link = graph.links[li]
        link_ids.append(link["id"])
        km += float(link["length_km"])
        u_n = graph.nodes[graph.arc_src[ga]]
        v_n = graph.nodes[graph.arc_dst[ga]]
        if i == 0:
            pts.append([u_n["lon"], u_n["lat"]])
        mid_pts = link.get("lonlat_points") or []
        if ga % 2 == 1:
            mid_pts = list(reversed(mid_pts))
        for p in mid_pts:
            pts.append([p[0], p[1]])
        pts.append([v_n["lon"], v_n["lat"]])

    hnode = graph.nodes[h_idx]
    return {
        "reachable": True,
        "travel_min": round(found_cost, 2),
        "length_km": round(km, 3),
        "points": pts,
        "link_ids": link_ids,
        "hospital_id": hnode["id"],
        "hospital_name": hnode.get("name", "Hospital"),
    }


def simulate_policy(
    prep: dict,
    tape: dict,
    policy: str,
    *,
    warmup_min: int,
    duration_min: int,
    recovery_min: int,
    rain_mm_h: float,
    diurnal_factor: float,
    managed_compliance: float = 0.75,
    managed_signal_shift: float = 0.15,
    capture_frames: bool = True,
    baseline_users=frozenset(),
) -> dict:
    """Run one dynamic mesoscopic policy simulation with spatial spillback on SubNetwork."""
    if policy not in POLICIES:
        raise ValueError(f"Unknown policy {policy!r}")

    sub: SubNetwork = prep["sub"]
    graph = sub.graph
    horizon = tape["horizon"]
    closure_start = warmup_min
    closure_end = warmup_min + duration_min
    bg_load = prep["bg_arc_load"]
    target_users=set()
    entries={a:0 for a in sorted(sub.closed_arcs)}
    designated = (policy=="managed_diversion" and bool(baseline_users) and bool(sub.diversion_arcs)
                  and (managed_compliance>0 or managed_signal_shift>0))
    wetness = min(1.0, max(0.0, rain_mm_h*tape["weather_mult"]/70.0))
    transfers = {}
    if designated and managed_signal_shift:
        max_factor=max(tape.get("minute_factors") or [diurnal_factor])
        # Shift only capacity available from competing open approaches.
        for junction in sorted(sub.diversion_junctions):
            incoming = sub.in_arcs[sub.node_to_local[junction]]
            available={a:max(0.,sub.cap_vpm[a]*(1-(.12+.18*sub.exposure[a])*wetness)-.4-bg_load[a]*max_factor)
                       for a in incoming if sub.arcs[a] not in sub.closed_arcs}
            take=[a for a in available if sub.arcs[a] not in sub.diversion_arcs]
            give=[a for a in available if sub.arcs[a] in sub.diversion_arcs]
            donor=sum(available[a] for a in take)
            receiver=sum(available[a] for a in give)
            amount=managed_signal_shift*min(donor,receiver)
            if amount>0:
                transfers.update({a:-amount*available[a]/donor for a in take})
                transfers.update({a:amount*available[a]/receiver for a in give})

    # FIFO entry queues. A waiting transfer continues occupying its previous
    # link until admitted. No vehicle may bypass storage, even at gridlock.
    queues = [deque() for _ in sub.arcs]
    moving = [0] * sub.num_arcs
    blocked = [0] * sub.num_arcs
    held_unreachable = []
    next_entry = [0.0] * sub.num_arcs
    scheduled = set()
    events = []
    waiting = set()
    wait_minutes = 0.0
    no_path_minutes = 0.0
    finished = {}
    peak_held = 0
    factors = tape.get("minute_factors")

    arc_flows = [0] * sub.num_arcs
    arc_interval_flows = [0] * sub.num_arcs
    arc_spillback_mins = [0] * sub.num_arcs
    arc_max_queue = [0] * sub.num_arcs
    node_queue_delay_score = [0.0] * sub.num_nodes

    completed_times: list[float] = []
    completed_during_closure: list[float] = []

    # Track per-minute queue curve for recovery analysis
    queue_series: list[int] = []
    frames: list[dict] = []
    probe_snapshots: dict[str, dict] = {}


    def compute_arc_state(active_closure: bool):
        travel = [0.0] * sub.num_arcs
        eff_rate = [0.0] * sub.num_arcs
        closed_mask = [False] * sub.num_arcs
        costs = [INF] * sub.num_arcs
        managed_costs = [INF] * sub.num_arcs

        for la in range(sub.num_arcs):
            ga = sub.arcs[la]
            exp = sub.exposure[la]
            spd_mult = 1.0 - (0.10 + 0.15 * exp) * wetness
            cap_mult = 1.0 - (0.12 + 0.18 * exp) * wetness

            is_closed = active_closure and policy != "baseline" and (ga in sub.closed_arcs)
            closed_mask[la] = is_closed
            t_free = sub.dry_min[la] / max(0.3, spd_mult)
            travel[la] = t_free

            if is_closed:
                eff_rate[la] = 0.0
                continue

            raw_cap = sub.cap_vpm[la] * cap_mult
            if active_closure and transfers:
                raw_cap += transfers.get(la,0.)
            # Subtract ambient citywide background traffic load from non-subnetwork OD pairs
            net_cap = max(0.4, raw_cap - bg_load[la] * (factors[min(t,horizon-1)] if factors else diurnal_factor))
            eff_rate[la] = net_cap

            q_wait = len(queues[la]) / max(0.25, net_cap)
            occ = moving[la] + blocked[la]
            spill_pen = 1.5 if occ >= sub.storage_veh[la] else 0.0
            c = t_free + q_wait + spill_pen
            costs[la] = c
            managed_costs[la] = c*0.90 if designated and active_closure and ga in sub.diversion_arcs else c
        return travel, eff_rate, closed_mask, costs, managed_costs

    last_router_costs: list[float] | None = None
    router: SubRouter | None = None
    managed_router: SubRouter | None = None

    def pick_route_for_trip(v: SimTrip, use_managed: bool) -> tuple[int, ...] | None:
        r_active = managed_router if (use_managed and managed_router is not None) else router
        return r_active.path(v.cur_node, v.cur_in_arc, v.dest_node)

    # Events are (minute, kind, key, payload). Exits precede admissions
    # at equal times. An entry event is unique for each directed link.
    def wake(a, now):
        if queues[a] and a not in scheduled and not closed_mask[a]:
            if moving[a] + blocked[a] < sub.storage_veh[a]:
                when = max(now, next_entry[a])
                if when < t + 1:
                    scheduled.add(a)
                    heappush(events, (when, 1, a, None))

    def place(v, now, incoming=-1, replan=False):
        if v.cur_node == v.dest_node:
            duration = now - v.depart_min + v.pre_min + v.post_min
            if v.uid in finished:
                raise RuntimeError("Duplicate trip completion")
            finished[v.uid] = duration
            completed_times.append(duration)
            if closure_start <= v.depart_min < closure_end:
                completed_during_closure.append(duration)
            return
        if replan or v.route_idx >= len(v.route) or closed_mask[v.route[v.route_idx]]:
            guided = (designated and active and v.uid in baseline_users and
                      ((v.uid+1)*2654435761 % 4294967296)/4294967296 < managed_compliance)
            path = pick_route_for_trip(v, guided)
            if not path:
                # Explicit off-network holding state, counted in elapsed burden.
                held_unreachable.append((v,now))
                return
            v.route, v.route_idx = path, 0
        a = v.route[v.route_idx]
        if incoming >= 0:
            blocked[incoming] += 1
        queues[a].append((v,incoming,now))
        waiting.add(a)
        arc_max_queue[a] = max(arc_max_queue[a],len(queues[a]))
        wake(a, now)

    def advance(until):
        nonlocal wait_minutes
        while events and events[0][0] < until:
            now, kind, key, payload = heappop(events)
            if kind == 0:
                a,v = payload
                moving[a] -= 1
                v.cur_node, v.cur_in_arc = sub.local_dst[a], a
                v.route_idx += 1
                place(v, now, a)
                wake(a, now)
                continue
            a = key
            scheduled.remove(a)
            if closed_mask[a] or not queues[a] or moving[a]+blocked[a] >= sub.storage_veh[a]:
                continue
            v, incoming, since = queues[a].popleft()
            if not queues[a]:
                waiting.discard(a)
            if incoming >= 0:
                blocked[incoming] -= 1
                wake(incoming, now)
            wait_minutes += now-since
            node_queue_delay_score[sub.local_src[a]] += now-since
            moving[a] += 1
            next_entry[a] = now + 1.0 / eff_rate[a]
            if closure_start<=now<closure_end and sub.arcs[a] in entries:
                if policy!="baseline":
                    raise RuntimeError("Closed direction admitted a trip")
                target_users.add(v.uid)
                entries[sub.arcs[a]]+=1
            arc_flows[a] += 1
            arc_interval_flows[a] += 1
            heappush(events,(now+max(1e-8,travel[a]),0,v.uid,(a,v)))
            wake(a, now)

    probe_minutes = {
        "before_closure": max(5, warmup_min - 5),
        "during_closure": min(closure_end - 1, closure_start + max(10, duration_min // 2)),
        "after_reopen": min(horizon - 1, closure_end + min(45, max(10, recovery_min // 2))),
    }

    for t in range(horizon):
        active = closure_start <= t < closure_end
        travel, eff_rate, closed_mask, costs, managed_costs = compute_arc_state(active)

        # All plans evaluate the same clock. Reuse a tree only for identical costs.
        if router is None or t in (closure_start,closure_end) or t%10==0:
            if last_router_costs!=costs:
                last_router_costs = costs
                router=SubRouter(sub,costs)
            if designated and (managed_router is None or managed_router.costs!=managed_costs):
                managed_router=SubRouter(sub,managed_costs)
            retry, held_unreachable = held_unreachable, []
            for v, since in retry:
                no_path_minutes += t-since
                place(v,t,replan=True)
            for a in sorted(waiting):
                if not closed_mask[a]:
                    continue
                waiting.discard(a)
                while queues[a]:
                    v, incoming, since = queues[a].popleft()
                    wait_minutes += t-since
                    node_queue_delay_score[sub.local_src[a]] += t-since
                    if incoming >= 0:
                        blocked[incoming] -= 1
                    place(v,t,incoming,True)
        for a in sorted(waiting):
            wake(a,t)

        # Record probe journeys (User O-D and Hospital) at exact evaluation minutes
        for tag, pmin in probe_minutes.items():
            if t == pmin:
                od_probe = _evaluate_probe_journey(
                    graph, prep["od_src"], prep["od_dst"],
                    sub=sub, arc_costs_sub=costs, closed_arcs=sub.closed_arcs, active=(active and policy != "baseline"),
                )
                if prep["hosp_target"] is not None:
                    h_probe = _evaluate_probe_journey(
                        graph, prep["od_src"], prep["hosp_target"],
                        sub=sub, arc_costs_sub=costs, closed_arcs=sub.closed_arcs, active=(active and policy != "baseline"),
                    )
                    hn = graph.nodes[prep["hosp_target"]]
                    h_probe = {**h_probe, "hospital_id": hn["id"], "hospital_name": hn.get("name", "Hospital")}
                else:
                    h_probe = _find_nearest_hospital_probe(
                        graph, prep["od_src"], prep["hospitals"],
                        sub=sub, arc_costs_sub=costs, closed_arcs=sub.closed_arcs, active=(active and policy != "baseline"),
                    )
                probe_snapshots[tag] = {"minute": t, "od": od_probe, "hospital": h_probe}

        for uid, lo, ld, pre_m, aware in tape["arrivals"][t]:
            place(SimTrip(uid, t, lo, ld, pre_m, 0.0, lo, aware=aware), t)
        # Simulate fractional journeys without rounding every OSM edge up to
        # one minute. Closures take effect before any admission at that minute.
        advance(t+1)
        # Count exact-cutoff completions without admitting any further trips.
        if t == horizon-1:
            while events and events[0][0] == horizon and events[0][1] == 0:
                now, _, _, (a,v) = heappop(events)
                moving[a] -= 1
                v.cur_node, v.cur_in_arc = sub.local_dst[a], a
                v.route_idx += 1
                place(v,now,a)
        total_q = sum(len(queues[a]) for a in waiting)
        peak_held = max(peak_held,len(held_unreachable))
        queue_series.append(total_q)
        for a, count in enumerate(blocked):
            if count:
                arc_spillback_mins[a] += 1

        # Capture replay frame every 5 minutes
        if capture_frames and (t % 5 == 0 or t == horizon - 1):
            phase = "warmup" if t < closure_start else ("closure" if t < closure_end else "recovery")
            # Emit sparse map overlay keyed by global link index for top active links
            link_state = {}
            for la in range(sub.num_arcs):
                q = len(queues[la])
                f = arc_interval_flows[la]
                if q or f or blocked[la] or closed_mask[la]:
                    lid = graph.links[sub.arcs[la] // 2]["id"]
                    prev_entry = link_state.get(lid)
                    if prev_entry is None:
                        link_state[lid] = [f, q, int(closed_mask[la]), blocked[la]]
                    else:
                        prev_entry[0] += f
                        prev_entry[1] += q
                        prev_entry[2] = prev_entry[2] or int(closed_mask[la])
                        prev_entry[3] += blocked[la]
            arc_interval_flows = [0] * sub.num_arcs
            frames.append({
                "minute": t,
                "phase": phase,
                "queued_total": total_q,
                "spillback_held": sum(blocked),
                "unreachable_held": len(held_unreachable),
                "moving_total": sum(moving),
                "completed_total": len(finished),
                "active_vehicles": sum(moving) + total_q + len(held_unreachable),
                "closed_links": [graph.links[sub.arcs[la] // 2]["id"] for la, c in enumerate(closed_mask) if c],
                "link_state": link_state,
            })

    # Conservation verification
    in_moving = sum(moving)
    in_queues = sum(len(q) for q in queues)
    # Blocked vehicles are already in the downstream FIFO.
    for a in waiting:
        for _, _, since in queues[a]:
            wait_minutes += horizon-since
            node_queue_delay_score[sub.local_src[a]] += horizon-since
    no_path_minutes += sum(horizon-since for _,since in held_unreachable)
    outstanding = [v for a in waiting for v,_,_ in queues[a]]
    outstanding.extend(v for v,_ in held_unreachable)
    outstanding.extend(event[3][1] for event in events if event[1]==0)
    elapsed = sum(completed_times)+sum(horizon-v.depart_min for v in outstanding)
    if len(set(finished).union(v.uid for v in outstanding)) != tape["total_trips"]:
        raise RuntimeError("Trip identity conservation failure")
    unreachable_end = len(held_unreachable)
    unfinished_end = in_moving + in_queues
    started = tape["total_trips"]
    if len(completed_times) + unfinished_end + unreachable_end != started:
        raise RuntimeError(
            f"Conservation check failed: completed={len(completed_times)}, unfinished={unfinished_end}, "
            f"unreachable={unreachable_end}, started={started}"
        )

    # Aggregate per-link flows and affected junctions
    link_flows_total: dict[str, int] = {}
    link_peak_q: dict[str, int] = {}
    link_spill_mins: dict[str, int] = {}
    for la in range(sub.num_arcs):
        lid = graph.links[sub.arcs[la] // 2]["id"]
        link_flows_total[lid] = link_flows_total.get(lid, 0) + arc_flows[la]
        link_peak_q[lid] = max(link_peak_q.get(lid, 0), arc_max_queue[la])
        link_spill_mins[lid] = link_spill_mins.get(lid, 0) + arc_spillback_mins[la]

    top_junctions = []
    for ln, score in sorted(enumerate(node_queue_delay_score), key=lambda kv: -kv[1])[:12]:
        if score <= 0:
            break
        gnode = graph.nodes[sub.sub_nodes[ln]]
        top_junctions.append({
            "node_id": gnode["id"],
            "name": gnode.get("name") or "Road junction",
            "lon": gnode["lon"],
            "lat": gnode["lat"],
            "queue_vehicle_minutes": round(score, 1),
        })

    mean_trip = sum(completed_times) / len(completed_times) if completed_times else None
    mean_during = sum(completed_during_closure) / len(completed_during_closure) if completed_during_closure else None

    return {
        "target_users": target_users,
        "target_entries": entries,
        "guidance_available": designated,
        "shifted_approaches": len(transfers),
        "finished": finished,
        "policy": policy,
        "label": POLICY_META[policy][0],
        "description": POLICY_META[policy][1],
        "metrics": {
            "mean_trip_min": round(mean_trip, 3) if mean_trip is not None else None,
            "during_closure_trip_min": round(mean_during, 3) if mean_during is not None else None,
            "peak_queued": max(queue_series) if queue_series else 0,
            "total_queue_vehicle_minutes": round(wait_minutes,3),
            "elapsed_per_start_min": round(elapsed/started,4) if started else None,
            "held_vehicle_minutes": round(no_path_minutes,3),
            "peak_held": peak_held,
            "total_spillback_link_minutes": sum(arc_spillback_mins),
            "completed_trips": len(completed_times),
            "unfinished_trips": unfinished_end,
            "unreachable_trips": unreachable_end,
            "started_trips": started,
            "completion_pct": round(100.0 * len(completed_times) / started, 2) if started else None,
            "unreachable_pct": round(100.0 * unreachable_end / started, 2) if started else 0.0,
        },
        "queue_series": queue_series,
        "link_flows": link_flows_total,
        "link_peak_queues": link_peak_q,
        "link_spillback_mins": link_spill_mins,
        "affected_junctions": top_junctions,
        "probes": probe_snapshots,
        "frames": frames,
        "demand_hash": tape["fingerprint"],
    }
