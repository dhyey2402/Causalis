"""Rebuild the offline Ahmedabad street map from the Gujarat OSM PBF (pyosmium)."""
import json
import sys
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape
import osmium

WEST, SOUTH, EAST, NORTH = 72.39, 22.86, 72.77, 23.19
WIDTH, HEIGHT = 1400, 1320
def inside(lon, lat):
    return WEST <= lon <= EAST and SOUTH <= lat <= NORTH
def point(lon, lat):
    return ((lon-WEST)/(EAST-WEST)*WIDTH, (NORTH-lat)/(NORTH-SOUTH)*HEIGHT)

class Map(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.layers = defaultdict(list)
        self.places = []
        self.count = 0
    def node(self, node):
        if node.tags.get("place") in ("suburb","neighbourhood","town","village","city"):
            name=node.tags.get("name:en") or node.tags.get("name")
            if name and inside(node.location.lon,node.location.lat):
                self.places.append([name,*point(node.location.lon,node.location.lat)])
    def way(self, way):
        kind = way.tags.get("highway","").replace("_link","")
        if way.tags.get("waterway")=="river": layer="river"
        elif kind in ("primary","motorway","trunk"): layer="arterial"
        elif kind in ("secondary","tertiary"): layer="main"
        elif kind in ("residential","service","unclassified","living_street"): layer="local"
        else: return
        parts=[]; in_path=False
        for node in way.nodes:
            loc=node.location
            if loc.valid() and inside(loc.lon,loc.lat):
                x,y=point(loc.lon,loc.lat)
                parts.append(f'{"L" if in_path else "M"}{x:.1f},{y:.1f}')
                in_path=True
            else: in_path=False
        path=''.join(parts)
        if 'L' in path:
            self.layers[layer].append(path)
            if layer!='river': self.count+=1

if __name__=="__main__":
    m=Map();m.apply_file(sys.argv[1],locations=True)
    out=Path(sys.argv[2]);out.mkdir(exist_ok=True,parents=True)
    svg=['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1400 1320"><rect width="1400" height="1320" fill="#f5f3eb"/>']
    for name,color,width in [('river','#9bc8cd',6),('local','#b0b6ae',.34),('main','#768b81',.75),('arterial','#ac733e',1.25)]:
        for i in range(0,len(m.layers[name]),250):
            svg.append(f'<path fill="none" stroke="{color}" stroke-width="{width}" d="{"".join(m.layers[name][i:i+250])}"/>')
    (out/'streets.svg').write_text(''.join(svg)+'</svg>')
    (out/'places.json').write_text(json.dumps(sorted(m.places),ensure_ascii=False))
    print(m.count,'mapped road ways;',len(m.places),'named places')
