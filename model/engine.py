"""Sparse vehicle and emergency-service event simulation for a mapped corridor with hypothetical operations."""
from __future__ import annotations

from bisect import bisect
from collections import deque
from dataclasses import dataclass
from hashlib import sha256
from heapq import heappop, heappush
import json
import math
import random

from .corridor import bridge_catalog, bridge_id

TICKS_PER_MINUTE = 60_000
CLOCK_DESCRIPTION = ("Vehicle traversals and ambulance service events use millisecond timestamps. "
                     "Rain, request arrivals and directional gate budgets update each minute.")
HORIZON = 480
CLOSURE_START = 60
ROUTING_STEP = 5
ACCESS_LIMIT = 15
EVAC_LIMIT = 60
POLICIES = ("baseline", "closure", "detour", "staged")
INF = math.inf


@dataclass(frozen=True, slots=True)
class Request:
    """A requested ordinary/evacuation trip or a medical call, on the shared tape."""
    minute: int
    kind: str
    origin: int
    destination: int = -1
    scene_min: int = 0
    handover_min: int = 0


@dataclass(frozen=True, slots=True)
class DemandTape:
    requests: tuple[Request, ...]
    rain_multiplier: float
    fingerprint: str


def freeze_tape(requests, rain_multiplier=1.0):
    """Preserve ordered inputs and identify the exact exogenous history."""
    ordered = tuple(sorted(requests, key=lambda r: r.minute))
    rows = [(r.minute, r.kind, r.origin, r.destination, r.scene_min, r.handover_min)
            for r in ordered]
    payload = json.dumps([rain_multiplier, rows], separators=(",", ":")).encode()
    return DemandTape(ordered, rain_multiplier, sha256(payload).hexdigest())


def rain_at(minute, peak, multiplier=1.0):
    """A synthetic rainfall intensity profile, in mm/h. Peak time is 08:00."""
    times = (0, 60, 120, 210, 300, 420, 480)
    factors = (0.30, 0.74, 1.0, 0.93, 0.68, 0.34, 0.18)
    i = min(len(times) - 2, max(0, bisect(times, minute) - 1))
    fraction = min(1.0, max(0.0, (minute - times[i]) / (times[i + 1] - times[i])))
    return peak * multiplier * (factors[i] + fraction * (factors[i + 1] - factors[i]))


def _poisson(rng, mean):
    if mean <= 0:
        return 0
    bound, product, draws = math.exp(-mean), 1.0, 0
    while product > bound:
        product *= rng.random()
        draws += 1
    return draws - 1


def _distribution(indices, weights):
    candidates, cumulative, total = [], [], 0.0
    for i, w in zip(indices, weights):
        if w > 0:
            candidates.append(i)
            total += w
            cumulative.append(total)
    return candidates, cumulative, total


def _pick(rng, distribution):
    indices, cumulative, total = distribution
    return indices[bisect(cumulative, rng.random() * total)]


def make_tape(city, config, seed):
    """Generate all arrivals, incident handling durations and rain before applying policy."""
    rng = random.Random(seed)
    weather = rng.uniform(0.92, 1.08)
    volume = float(config["demand_scale"]) * rng.uniform(0.94, 1.06)
    cars = random.Random(rng.getrandbits(64))
    evacuations = random.Random(rng.getrandbits(64))
    incidents = random.Random(rng.getrandbits(64))
    nodes = city["nodes"]
    residents = [i for i, n in enumerate(nodes) if n.get("population", 0) > 0]
    origins = _distribution(residents, [nodes[i]["population"] for i in residents])
    evac_origins = [i for i in residents if nodes[i].get("evac_origin")]
    if not evac_origins:
        evac_origins = [i for i in residents if nodes[i].get("bank") == "west"] or residents
    threatened = _distribution(evac_origins, [nodes[i]["population"] for i in evac_origins])
    destinations = {}
    for origin in residents:
        eligible = [i for i, n in enumerate(nodes)
                    if i != origin and (n.get("population", 0) > 0 or n["kind"] == "hospital"
                                        or n.get("employment", 0) > 0)]
        if not eligible:
            eligible = [i for i in range(len(nodes)) if i != origin]
        def make_options(options):
            return _distribution(options, [1.0 + nodes[i].get("population", 0) / 5000
                                           + nodes[i].get("employment", 0) / 3000
                                           for i in options])
        other = [i for i in eligible if nodes[i].get("bank") != nodes[origin].get("bank")]
        same = [i for i in eligible if nodes[i].get("bank") == nodes[origin].get("bank")]
        destinations[origin] = (make_options(same or eligible), make_options(other or eligible))

    events = []
    if not residents or volume == 0:
        return freeze_tape(events, weather)
    for t in range(HORIZON):
        commuter_peak = math.exp(-0.5 * ((t - 125) / 83) ** 2)
        regular_rate = volume * (6.5 + 7.5 * commuter_peak)
        for _ in range(_poisson(cars, regular_rate)):
            origin = _pick(cars, origins)
            same, other = destinations[origin]
            candidates = other if cars.random() < 0.71 else same
            if candidates[0]:
                events.append(Request(t, "car", origin, _pick(cars, candidates)))
        rain = rain_at(t, config["rain_mm_h"], weather)
        if t >= CLOSURE_START and rain >= 18:
            evac_peak = math.exp(-0.5 * ((t - 170) / 64) ** 2)
            evac_rate = volume * min(1.45, rain / 55) * 6.2 * evac_peak
            for _ in range(_poisson(evacuations, evac_rate)):
                events.append(Request(t, "evac", _pick(evacuations, threatened)))
        incident_rate = volume * (0.052 + min(100, rain) * 0.00075)
        for _ in range(_poisson(incidents, incident_rate)):
            events.append(Request(t, "call", _pick(incidents, origins),
                                  scene_min=incidents.randint(5, 10), handover_min=incidents.randint(5, 12)))
    return freeze_tape(events, weather)


class Network:
    """Two arcs per physical link. Arc 2*i follows a→b and arc 2*i+1 follows b→a."""
    def __init__(self, city):
        nodes = city["nodes"]
        self.ids = [n["id"] for n in nodes]
        self.index = {name: i for i, name in enumerate(self.ids)}
        if len(self.index) != len(nodes) or not nodes:
            raise ValueError("The city needs unique node IDs")
        self.links = city["links"]
        self.link_ids = [e["id"] for e in self.links]
        self.detour_multiplier = city.get("detour_multiplier", 1.35)
        gain = self.detour_multiplier
        if isinstance(gain, bool) or not isinstance(gain, (int, float)) or not 1.0 <= gain <= 2.0:
            raise ValueError("The detour capacity multiplier must be between 1.0 and 2.0")
        self.banks = [n.get("bank") for n in nodes]
        if len(set(self.link_ids)) != len(self.links):
            raise ValueError("The city needs unique link IDs")
        self.crossings = bridge_catalog(city)
        self.crossing_links = {key: set() for key in self.crossings}
        self.incoming = [[] for _ in nodes]
        self.active_arcs = []
        self.src, self.dst = [], []
        self.dry_minutes, self.capacity, self.exposure = [], [], []
        self.threshold, self.detour, self.node_pop = [], [], []
        for i, e in enumerate(self.links):
            if e["a"] not in self.index or e["b"] not in self.index or e["a"] == e["b"]:
                raise ValueError("Road endpoints must be distinct city nodes")
            a, b = self.index[e["a"]], self.index[e["b"]]
            if any(not math.isfinite(e[k]) or e[k] <= 0 for k in
                   ("length_km", "speed_kph", "capacity_vpm")):
                raise ValueError("Road length, speed and capacity must be positive and finite")
            if not 0 <= e["exposure"] <= 1:
                raise ValueError("Road exposure must be in [0, 1]")
            threshold = e.get("flood_threshold")
            if threshold is not None and (not math.isfinite(threshold) or threshold <= 0):
                raise ValueError("A road flood threshold must be positive or null")
            direction = e.get("direction", "both")
            if direction not in ("both", "a_to_b", "b_to_a"):
                raise ValueError(f"Unknown direction for link {e['id']}.")
            if direction != "b_to_a":
                self.incoming[b].append(2 * i)
                self.active_arcs.append(2 * i)
            if direction != "a_to_b":
                self.incoming[a].append(2 * i + 1)
                self.active_arcs.append(2 * i + 1)
            group = e.get("bridge_id") or (e["id"] if e["id"] in self.crossings else None)
            if group in self.crossing_links:
                self.crossing_links[group].add(i)
            self.src.extend([a, b])
            self.dst.extend([b, a])
            self.dry_minutes.append(60 * e["length_km"] / e["speed_kph"])
            self.capacity.append(e["capacity_vpm"])
            self.exposure.append(e["exposure"])
            self.threshold.append(threshold)
            self.detour.append(bool(e.get("detour")))
        if any(not links for links in self.crossing_links.values()):
            raise ValueError("Every selectable crossing needs at least one road segment.")
        for n in nodes:
            p = n.get("population", 0)
            if not isinstance(p, int) or p < 0:
                raise ValueError("Population must be a nonnegative integer")
            self.node_pop.append(p)
        self.hospitals = [i for i, n in enumerate(nodes) if n["kind"] == "hospital"]
        self.shelters = [i for i, n in enumerate(nodes) if n["kind"] == "shelter"]
        if not self.hospitals or not self.shelters:
            raise ValueError("The scenario needs at least one hospital and one shelter")
        try:
            self.bases = [self.index[base] for base in city["fleet"]]
            self.staging = self.index[city["staging_node"]]
        except KeyError as exc:
            raise ValueError("Fleet bases and the staging node must exist") from exc


def road_state(net, rain, crossing_links, policy, active):
    """Return free-flow traversal minutes and entry service rates for each physical road."""
    wetness = min(1.0, max(0.0, rain / 70))
    travel, rates, closed = [], [], []
    for i, base in enumerate(net.dry_minutes):
        exposure = net.exposure[i]
        speed_fraction = 1 - (0.10 + 0.15 * exposure) * wetness
        cap_fraction = 1 - (0.12 + 0.18 * exposure) * wetness
        flooded = net.threshold[i] is not None and rain >= net.threshold[i]
        blocked = flooded or (active and policy != "baseline" and i in crossing_links)
        managed = active and policy in ("detour", "staged") and net.detour[i]
        travel.append(max(1, math.ceil(TICKS_PER_MINUTE * base / speed_fraction - 1e-9)) / TICKS_PER_MINUTE)
        rates.append(0.0 if blocked else net.capacity[i] * cap_fraction * (net.detour_multiplier if managed else 1))
        closed.append(blocked)
    return travel, rates, closed


class Router:
    """Destination-based shortest paths on a snapshot of directional queue costs."""
    def __init__(self, net, travel, rates, queues):
        self.net = net
        self.cost = []
        for arc, q in enumerate(queues):
            i = arc // 2
            self.cost.append(travel[i] + len(q) / rates[i] if rates[i] > 0 else INF)
        self.cache = {}

    def tree(self, target):
        if target in self.cache:
            return self.cache[target]
        net, cost = self.net, self.cost
        dist = [INF] * len(net.ids)
        way = [-1] * len(net.ids)
        dist[target] = 0.0
        heap = [(0.0, target)]
        while heap:
            d, at = heappop(heap)
            if d != dist[at]:
                continue
            for arc in net.incoming[at]:
                neighbor = net.src[arc]
                candidate = d + cost[arc]
                if candidate < dist[neighbor]:
                    dist[neighbor], way[neighbor] = candidate, arc
                    heappush(heap, (candidate, neighbor))
        self.cache[target] = (dist, way)
        return dist, way

    def distance(self, source, dest):
        return self.tree(dest)[0][source]

    def path(self, source, dest):
        dist, way = self.tree(dest)
        if dist[source] == INF:
            return None
        route = []
        while source != dest:
            arc = way[source]
            route.append(arc)
            source = self.net.dst[arc]
        return tuple(route)

    def nearest(self, source, options):
        best, best_time = -1, INF
        for dest in options:
            d = self.distance(source, dest)
            if d < best_time:
                best, best_time = dest, d
        return best


@dataclass(slots=True)
class Trip:
    uid: int
    kind: str
    requested: int
    node: int
    dest: int
    unit: int = -1
    route: tuple[int, ...] = ()
    index: int = 0


@dataclass(slots=True)
class Call:
    request: Request
    dispatched: float | None = None
    scene: float | None = None
    hospital: float | None = None


@dataclass(slots=True)
class Unit:
    base: int
    node: int
    mode: str = "idle"
    call: int = -1


def percentile90(values):
    return sorted(values)[math.ceil(0.9 * len(values)) - 1] if values else None


def _ratio(numerator, denominator):
    return 100.0 * numerator / denominator if denominator else None


class Simulation:
    def __init__(self, net, config, strategy, tape, horizon, capture):
        self.net, self.config, self.policy, self.tape = net, config, strategy, tape
        self.horizon, self.capture = horizon, capture
        crossing = bridge_id(config["bridge"], net.crossings)
        self.bridge = net.crossing_links[crossing]
        self.end = CLOSURE_START + config["closure_hours"] * 60
        self.queues = [deque() for _ in net.src]
        self.credits = [0.0] * len(net.src)
        self.flows = [0] * len(net.links)
        self.entries = [0] * len(net.links)
        self.held = []
        self.moving = {}
        self.events = []
        self.event_id = 0
        self.ready = set()
        self.slots = [0] * len(net.src)
        self.horizon_tick = horizon * TICKS_PER_MINUTE
        self.queue_size = self.queue_area_ticks = self.previous_tick = 0
        self.external = [[] for _ in range(horizon)]
        for uid, req in enumerate(tape.requests):
            if not 0 <= req.minute < horizon:
                continue
            self.external[req.minute].append((uid, req))
        bases = list(net.bases)
        # Pre-position one existing unit from the opposite bank before the recorded day.
        if strategy == "staged" and config["closure_hours"] > 0:
            case = next((i for i, base in enumerate(bases)
                         if net.banks[base] != net.banks[net.staging]), None)
            if case is not None:
                bases[case] = net.staging
        self.units = [Unit(b, b) for b in bases]
        self.pending, self.calls = [], []
        self.trip_times, self.evac_times, self.evac_start_times = [], [], []
        self.regular_start_times = []
        self.evac_arrivals = []
        self.access_num = self.access_denom = 0
        self.reachable_weight = 0
        self.access_weighted_time = 0.0
        self.frames, self.closed = [], [False] * len(net.links)
        self.peak_q = 0

    def update_network(self):
        t = self.time
        self.rain = rain_at(t, self.config["rain_mm_h"], self.tape.rain_multiplier)
        active = CLOSURE_START <= t < self.end
        self.travel, self.rates, blocked = road_state(self.net, self.rain, self.bridge, self.policy, active)
        recalc = t % ROUTING_STEP == 0 or blocked != self.closed
        if not recalc:
            return
        shifted = self.held
        self.held = []
        for i, (old, new) in enumerate(zip(self.closed, blocked)):
            if new and not old:
                for a in (2 * i, 2 * i + 1):
                    self.credits[a] = 0.0
                    shifted.extend(self.queues[a])
                    self.queue_size -= len(self.queues[a])
                    self.queues[a].clear()
        self.closed = blocked
        self.router = Router(self.net, self.travel, self.rates, self.queues)
        for v in shifted:
            v.route, v.index = (), 0
            self.enqueue(v)

    def enqueue(self, v):
        if v.node == v.dest:
            self.finish(v)
            return
        if v.index == len(v.route) or self.closed[v.route[v.index] // 2]:
            # Evacuation and patient transport may switch to another reachable facility.
            if v.kind == "evac":
                v.dest = self.router.nearest(v.node, self.net.shelters)
            elif v.unit >= 0 and self.units[v.unit].mode == "transport":
                v.dest = self.router.nearest(v.node, self.net.hospitals)
            path = self.router.path(v.node, v.dest) if v.dest >= 0 else None
            if path is None:
                self.held.append(v)
                return
            if not path:
                self.finish(v)
                return
            v.route, v.index = path, 0
        arc = v.route[v.index]
        self.queues[arc].append(v)
        self.queue_size += 1
        if self.slots[arc]:
            self.ready.add(arc)

    def schedule(self, tick, phase, payload):
        if tick <= self.horizon_tick:
            self.event_id += 1
            heappush(self.events, (tick, phase, self.event_id, payload))

    def schedule_service(self, unit_id, duration):
        self.schedule(self.tick + duration * TICKS_PER_MINUTE, 1, unit_id)

    def finish(self, v):
        t = self.time
        if v.kind == "car":
            self.trip_times.append((v.requested, t - v.requested))
            return
        if v.kind == "evac":
            self.evac_times.append(t - v.requested)
            self.evac_arrivals.append((v.requested, t))
            return
        u = self.units[v.unit]
        u.node = v.node
        if u.mode == "respond":
            c = self.calls[u.call]
            c.scene = t
            u.mode = "scene"
            self.schedule_service(v.unit, c.request.scene_min)
        elif u.mode == "transport":
            c = self.calls[u.call]
            c.hospital = t
            u.mode = "handover"
            self.schedule_service(v.unit, c.request.handover_min)
        else:
            u.mode = "idle"

    def request_arrivals(self):
        for uid, req in self.external[self.time]:
            if req.kind == "call":
                self.pending.append(len(self.calls))
                self.calls.append(Call(req))
            else:
                if req.kind == "car":
                    self.regular_start_times.append(req.minute)
                else:
                    self.evac_start_times.append(req.minute)
                self.enqueue(Trip(uid, req.kind, req.minute, req.origin, req.destination))

    def arrive(self, v):
        arc = v.route[v.index - 1]
        del self.moving[v.uid]
        v.node = self.net.dst[arc]
        if v.unit >= 0:
            u = self.units[v.unit]
            u.node = v.node
            if u.mode == "return" and self.pending:
                u.mode = "idle"
                return
        self.enqueue(v)

    def unit_travel(self, i, mode, target):
        u = self.units[i]
        u.mode = mode
        self.enqueue(Trip(-1 - i, "ambulance", self.time, u.node, target, unit=i))

    def finish_service(self, i):
        u = self.units[i]
        if u.mode == "scene":
            self.unit_travel(i, "transport", -1)
        else:
            u.mode, u.call = "idle", -1

    def dispatch(self):
        idle = [i for i, u in enumerate(self.units) if u.mode == "idle"]
        if not idle:
            return
        waiting = []
        for pos, call_id in enumerate(self.pending):
            if not idle:
                waiting.extend(self.pending[pos:])
                break
            call = self.calls[call_id]
            node = call.request.origin
            eta, i = min((self.router.distance(self.units[i].node, node), i) for i in idle)
            if eta == INF:
                waiting.append(call_id)
                continue
            idle.remove(i)
            call.dispatched = self.time
            self.units[i].call = call_id
            self.unit_travel(i, "respond", node)
        self.pending = waiting
        for i in idle:
            u = self.units[i]
            if u.node != u.base and self.router.distance(u.node, u.base) != INF:
                self.unit_travel(i, "return", u.base)

    def open_gates(self):
        # Unused whole slots expire at the end of a minute. A late arrival may
        # immediately use remaining slots without waiting for the next minute.
        self.ready.clear()
        for arc in self.net.active_arcs:
            quota = self.rates[arc // 2] + self.credits[arc]
            self.slots[arc] = slots = int(quota + 1e-10)
            self.credits[arc] = max(0.0, quota - slots)
            if slots and self.queues[arc]:
                self.ready.add(arc)

    def admit(self):
        for arc in sorted(self.ready):
            q = self.queues[arc]
            link = arc // 2
            count = min(self.slots[arc], len(q))
            self.slots[arc] -= count
            self.queue_size -= count
            self.flows[link] += count
            self.entries[link] += count
            for _ in range(count):
                v = q.popleft()
                v.index += 1
                due = self.tick + self.travel_ticks[link]
                self.moving[v.uid] = (arc, self.tick, due, v.kind)
                self.schedule(due, 0, v)
        self.ready.clear()
        self.peak_q = max(self.peak_q, self.queue_size)

    def advance(self, tick):
        self.queue_area_ticks += (tick - self.previous_tick) * self.queue_size
        self.tick = self.previous_tick = tick
        self.time = tick / TICKS_PER_MINUTE

    def process_events(self):
        unit_changed = False
        while self.events and self.events[0][0] == self.tick:
            _, phase, _, payload = heappop(self.events)
            if phase == 0:
                self.arrive(payload)
                unit_changed |= payload.unit >= 0
            else:
                self.finish_service(payload)
                unit_changed = True
        return unit_changed

    def observe(self):
        t = self.time
        nq = self.queue_size
        self.peak_q = max(self.peak_q, nq)
        if t % ROUTING_STEP != 0 and t != self.horizon:
            return
        access = reachable = 0
        weighted_time = 0.0
        for node, weight in enumerate(self.net.node_pop):
            if weight:
                eta = min(self.router.distance(node, dest) for dest in self.net.hospitals)
                if math.isfinite(eta):
                    reachable += weight
                    weighted_time += weight * eta
                    if eta <= ACCESS_LIMIT:
                        access += weight
        population = sum(self.net.node_pop)
        during = CLOSURE_START <= t < self.end
        if t < self.horizon and (during or self.end == CLOSURE_START):
            self.access_num += access
            self.access_denom += population
            self.reachable_weight += reachable
            self.access_weighted_time += weighted_time
        if not self.capture:
            return
        # Keep deterministic samples of real movements and every moving ambulance.
        # Stable IDs allow the replay to match vehicles across frames.
        vehicles = []
        for uid, (arc, entered, due, kind) in self.moving.items():
            if uid >= 0 and (uid % 11 or len(vehicles) >= 36):
                continue
            progress = (self.tick - entered) / (due - entered)
            link = arc // 2
            vehicles.append({"id": f"unit{-uid}" if uid < 0 else f"v{uid}",
                             "link": self.net.link_ids[link],
                             "progress": round(1 - progress if arc % 2 else progress, 3),
                             "kind": kind})
        self.frames.append({
            "minute": t, "rain": round(self.rain, 2), "flows": self.flows[:],
            "queues": [len(self.queues[2*i]) + len(self.queues[2*i+1])
                       for i in range(len(self.net.links))],
            "closed": [self.net.link_ids[i] for i, value in enumerate(self.closed) if value],
            "closed_bridges": [key for key, links in self.net.crossing_links.items()
                               if all(self.closed[i] for i in links)],
            "vehicles": vehicles, "live": {
                "on_network": len(self.moving) + nq + len(self.held), "queue_total": nq,
                "ambulances_busy": sum(u.mode in ("respond","scene","transport","handover") for u in self.units),
                "calls_waiting": len(self.pending), "evac_arrived": len(self.evac_times),
                "hospital_access_pct": _ratio(access, population)}})
        self.flows = [0] * len(self.flows)

    def run(self):
        for minute in range(self.horizon + 1):
            boundary = minute * TICKS_PER_MINUTE
            self.advance(boundary)
            self.time = minute
            self.update_network()
            self.travel_ticks = [round(travel * TICKS_PER_MINUTE) for travel in self.travel]
            if minute < self.horizon:
                self.open_gates()
                self.request_arrivals()
            self.process_events()
            if minute < self.horizon:
                self.dispatch()
                self.admit()
            self.observe()
            next_minute = boundary + TICKS_PER_MINUTE
            while self.events and self.events[0][0] < next_minute:
                self.advance(self.events[0][0])
                if self.process_events():
                    self.dispatch()
                self.admit()
        return self.summarize()

    def summarize(self):
        h = self.horizon
        responses = [c.scene - c.request.minute for c in self.calls if c.scene is not None]
        waits = [c.dispatched - c.request.minute for c in self.calls if c.dispatched is not None]
        transfers = [c.hospital - c.request.minute for c in self.calls if c.hospital is not None]
        recent_calls = [c for c in self.calls if c.request.minute <= h - ACCESS_LIMIT]
        response_met = sum(c.scene is not None and c.scene - c.request.minute <= ACCESS_LIMIT
                           for c in recent_calls)
        eligible = sum(t <= h - EVAC_LIMIT for t in self.evac_start_times)
        on_time = sum(start <= h - EVAC_LIMIT and end - start <= EVAC_LIMIT
                      for start, end in self.evac_arrivals)
        sum_times = sum(duration for _, duration in self.trip_times)
        # Difference of all exposure and completed-trip post-arrival time gives
        # the accrued travel time of every requested trip, including unfinished ones.
        exposure = sum(h - t for t in self.regular_start_times)
        after_completion = sum(h - start - duration for start, duration in self.trip_times)
        outstanding = {"car": 0, "evac": 0, "ambulance": 0}
        for _, _, _, kind in self.moving.values():
            outstanding[kind] += 1
        for q in self.queues:
            for vehicle in q:
                outstanding[vehicle.kind] += 1
        for vehicle in self.held:
            outstanding[vehicle.kind] += 1
        unanswered = len(self.pending) + sum(u.mode == "respond" for u in self.units)
        if (outstanding["car"] + len(self.trip_times) != len(self.regular_start_times)
                or outstanding["evac"] + len(self.evac_times) != len(self.evac_start_times)
                or unanswered + len(responses) != len(self.calls)):
            raise RuntimeError("End-of-horizon vehicle or incident conservation failed")
        counts = {
            "traffic_started": len(self.regular_start_times), "traffic_completed": len(self.trip_times),
            "traffic_unfinished": outstanding["car"],
            "traffic_observed_minutes": exposure - after_completion,
            "calls_total": len(self.calls), "calls_answered": len(responses),
            "calls_unanswered": unanswered, "calls_dispatched": len(waits),
            "calls_delivered": len(transfers), "calls_15min_eligible": len(recent_calls),
            "calls_15min_met": response_met, "evac_requested": len(self.evac_start_times),
            "evac_completed": len(self.evac_times), "evac_unfinished": outstanding["evac"],
            "evac_eligible": eligible, "evac_on_time": on_time,
            "hospital_access_population_samples": self.access_denom,
            "hospital_access_within15_samples": self.access_num,
            "hospital_reachable_weight_samples": self.reachable_weight,
            "peak_queued": self.peak_q, "vehicle_queue_minutes": self.queue_area_ticks / TICKS_PER_MINUTE,
            "entries": sum(self.entries), "fleet_size": len(self.units),
            "in_motion_end": len(self.moving), "in_queue_end": sum(map(len, self.queues)),
            "at_unreachable_node_end": len(self.held)}
        metrics = {
            "traffic_min": sum_times / len(self.trip_times) if self.trip_times else None,
            "ambulance_p90_min": percentile90(responses),
            "hospital_access_pct": _ratio(self.access_num, self.access_denom),
            "evacuation_pct": _ratio(on_time, eligible)}
        diagnostics = {
            "hospital_access_mean_min": self.access_weighted_time / self.reachable_weight
                if self.reachable_weight else None,
            "hospital_reachable_pct": _ratio(self.reachable_weight, self.access_denom),
            "traffic_accrued_min": counts["traffic_observed_minutes"] / len(self.regular_start_times)
                if self.regular_start_times else None,
            "ambulance_within15_pct": _ratio(response_met, len(recent_calls)),
            "dispatch_wait_mean_min": sum(waits) / len(waits) if waits else None,
            "call_to_hospital_mean_min": sum(transfers) / len(transfers) if transfers else None,
            "evacuation_mean_min": sum(self.evac_times) / len(self.evac_times) if self.evac_times else None}
        return {"metrics": metrics, "counts": counts, "diagnostics": diagnostics,
                "demand_hash": self.tape.fingerprint, "frames": self.frames}


def simulate(city, config, strategy, seed, capture=False, *, tape=None, horizon=HORIZON):
    """Run one policy on one exogenous demand history. Horizon override supports analytic fixtures."""
    if strategy not in POLICIES:
        raise ValueError(f"Unknown strategy {strategy!r}")
    for k in ("rain_mm_h", "closure_hours", "demand_scale"):
        value = config[k]
        if isinstance(value, bool) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{k} must be a nonnegative finite number")
    if not isinstance(horizon, int) or horizon <= 0:
        raise ValueError("Horizon must be a positive integer")
    if config["demand_scale"] > 4 or config["rain_mm_h"] > 200 or config["closure_hours"] > 7:
        raise ValueError("Inputs exceed the supported city envelope")
    net = Network(city)
    history = tape if tape is not None else make_tape(city, config, seed)
    return Simulation(net, config, strategy, history, horizon, capture).run()
