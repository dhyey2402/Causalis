"""Synthetic neighbourhood travel opportunities. Never uses closure IDs or selected probes."""
from collections import defaultdict
from heapq import heappop, heappush
import math
from threading import Lock

_LOCK = Lock()
# Relative access weights and activity-centre scores. These are hypotheses, not counts.
ACCESS = {"residential": (1.0, 1), "living_street": (0.8, 1), "service": (0.55, 2),
          "unclassified": (0.7, 2), "tertiary": (0.6, 4), "secondary": (0.4, 5),
          "primary": (0.22, 5)}
CELL_KM = 1.6


def _xy(n):
    return n["lon"]*102.4, n["lat"]*111.1


def atlas(graph):
    """One stable attractor per occupied grid cell, independent of experiment geometry."""
    with _LOCK:
        if hasattr(graph, "_access_atlas"):
            return graph._access_atlas
        hospitals = {h["node_id"] for h in graph.city.get("hospitals", [])}
        scores, nodes = {}, {}
        for i,n in enumerate(graph.nodes):
            if not graph.node_out_arcs[i] or not graph.node_in_arcs[i]:
                continue
            access, attraction, length = 0., 0, 0.
            for idx in sorted({a//2 for a in graph.node_out_arcs[i]+graph.node_in_arcs[i]}):
                l = graph.links[idx]
                if l.get("kind","road") not in ("road","service") or l.get("layer",0)!=0:
                    continue
                weight, jobs = ACCESS.get(l.get("highway"), (0.,0))
                if weight:
                    access = max(access,weight)
                    attraction = max(attraction,jobs)
                    length += min(0.25, l["length_km"])*0.5
            if not access:
                continue
            x,y = _xy(n)
            cell = (math.floor(x/CELL_KM),math.floor(y/CELL_KM))
            centre = math.hypot(x/CELL_KM-cell[0]-0.5,y/CELL_KM-cell[1]-0.5)
            score = (attraction + min(5,len(graph.node_out_arcs[i])) +
                     2*int(n["id"] in hospitals) - 4*centre,-i)
            scores[cell] = max(scores.get(cell,score),score)
            nodes[i] = (cell,x,y,access*max(0.25,min(2.,length/0.15)))
        graph._access_atlas = nodes,{k:-v[1] for k,v in scores.items()}
        return graph._access_atlas


def paths(graph,hub,targets,reverse=False,avoid=frozenset(),cutoff=math.inf):
    """One full-graph turn-aware tree for many trips to or from a shared centre."""
    adj = graph.router_rev if reverse else graph.router_adj
    root = graph.dest_state(hub) if reverse else hub
    goals = {(n if reverse else graph.dest_state(n)):n for n in targets if n!=hub}
    best, prev, heap = {root:0.}, {}, [(0.,root)]
    while heap and goals:
        cost,u = heappop(heap)
        if cost!=best[u]: continue
        if u in goals:
            path,at = [],u
            while at!=root:
                at,a = prev[at]
                if a>=0: path.append(a)
            if not reverse: path.reverse()
            yield goals.pop(u),cost,path
        for v,a in adj[u]:
            if a in avoid: continue
            alt = cost+(graph.arc_dry_min[a] if a>=0 else 0.)
            if alt<=cutoff and alt<best.get(v,math.inf):
                best[v]=alt
                prev[v]=(u,a)
                heappush(heap,(alt,v))


def opportunities(graph,local_nodes):
    """Group access points by nearby hub. Both directions are tested separately."""
    nodes,hubs = atlas(graph)
    grouped = defaultdict(list)
    for i in sorted(local_nodes):
        if i not in nodes: continue
        (cx,cy),x,y,w = nodes[i]
        nearby=[]
        for dx in (-1,0,1):
            for dy in (-1,0,1):
                hub=hubs.get((cx+dx,cy+dy))
                if hub is None or hub==i: continue
                _,hx,hy,_=nodes[hub]
                dist=math.hypot(x-hx,y-hy)
                if dist<=2.8: nearby.append((dist,hub))
        for _,hub in sorted(nearby)[:2]:
            grouped[hub].append(i)
    seen=set()
    for hub,targets in sorted(grouped.items()):
        for inbound in (True,False):
            trips=[]
            for node,cost,path in paths(graph,hub,targets,inbound,cutoff=5.0):
                od=(node,hub) if inbound else (hub,node)
                if od in seen: continue
                seen.add(od)
                trips.append((node,od,nodes[node][3]*math.exp(-0.28*cost),path))
            if trips: yield hub,inbound,trips
