"use client";
import { corridorState, drawCorridor } from "../lib/corridor";
import { Imagery } from "../lib/imagery";
import { useEffect, useMemo, useRef, useState } from "react";
import type {
  CityData,
  CityLink,
  CityNode,
  CitywideReport,
  Point,
  ReplayFrame,
  RoadStretchCandidate,
  StrategyReport,
} from "../lib/types";
import { buildSpatialGrid, findNearestLink, linkPointsXY, lonLatToXY } from "../lib/city";

import { fitSearchGeometry, type SearchHighlight } from "../lib/searchHighlight";

export type MapPickMode =
  | "select_road"
  | "stretch_start"
  | "stretch_end"
  | "od_origin"
  | "od_dest";

type Props = {
  city: CityData;
  selectedLinkIds: string[];
  candidateStretches: RoadStretchCandidate[];
  stretchStartNodeId: string | null;
  stretchEndNodeId: string | null;
  odOriginId: string | null;
  odDestId: string | null;
  selectedHospitalId: string | null;
  pickMode: MapPickMode;
  report: CitywideReport | null;
  strategy: StrategyReport | null;
  frame: ReplayFrame | null;
  showBoundary: boolean;
  showBuffer: boolean;
  showPlaces: boolean;
  showProbeRoutes: boolean;
  highlight: SearchHighlight | null;
  onClearHighlight: () => void;
  focusCoords: [number, number] | null;
  onSelectLink: (link: CityLink, clickedNodeId: string) => void;
  onPickNode: (node: CityNode) => void;
};

export default function CitywideMap({
  city,
  selectedLinkIds,
  candidateStretches,
  stretchStartNodeId,
  stretchEndNodeId,
  odOriginId,
  odDestId,
  selectedHospitalId,
  pickMode,
  report,
  strategy,
  frame,
  showBoundary,
  showBuffer,
  showPlaces,
  showProbeRoutes,
  highlight,
  onClearHighlight,
  focusCoords,
  onSelectLink,
  onPickNode,
}: Props) {
  const buffer=useRef<HTMLCanvasElement|null>(null);
  const state=corridorState(frame,strategy?.id==="baseline");
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const [zoom, setZoom] = useState(1.05);
  const [center, setCenter] = useState<Point>([city.map.width * 0.5, city.map.height * 0.48]);
  const [hoverText, setHoverText] = useState<string>("");
  const dragRef = useRef<{ x: number; y: number; cx: number; cy: number; moved: boolean } | null>(null);

  const nodeMap = useMemo(() => new Map(city.nodes.map((n) => [n.id, n])), [city]);
  const linkMap = useMemo(() => new Map(city.links.map((l) => [l.id, l])), [city]);
  const grid = useMemo(() => buildSpatialGrid(city, nodeMap, 18), [city, nodeMap]);

  const bucketedLinks = useMemo(() => {
    const groups: Record<"local" | "tertiary" | "secondary" | "primary" | "trunk" | "bridge", number[]> = {
      local: [],
      tertiary: [],
      secondary: [],
      primary: [],
      trunk: [],
      bridge: [],
    };
    for (let i = 0; i < city.links.length; i++) {
      const l = city.links[i];
      if (l.kind === "bridge" || l.kind === "flyover") groups.bridge.push(i);
      else if (l.highway.startsWith("motorway") || l.highway.startsWith("trunk")) groups.trunk.push(i);
      else if (l.highway.startsWith("primary")) groups.primary.push(i);
      else if (l.highway.startsWith("secondary")) groups.secondary.push(i);
      else if (l.highway.startsWith("tertiary")) groups.tertiary.push(i);
      else groups.local.push(i);
    }
    return groups;
  }, [city]);

  useEffect(() => {
    if (!focusCoords) return;
    const [wx, wy] = lonLatToXY(city, focusCoords[0], focusCoords[1]);
    setCenter([wx, wy]);
    setZoom((z) => Math.max(z, 3.2));
  }, [focusCoords, city]);

  const highlightPaths = useMemo(() => {
    if (!highlight) return [];
    if (highlight.kind === "point") return [[highlight.position]];
    return highlight.linkIds.map(id => linkMap.get(id))
      .filter((link): link is CityLink => Boolean(link))
      .map(link => linkPointsXY(link, nodeMap));
  }, [highlight, linkMap, nodeMap]);

  useEffect(() => {
    const box = containerRef.current;
    if (!highlight || !box) return;
    const { width, height } = box.getBoundingClientRect();
    const view = fitSearchGeometry(highlightPaths, width, height,
      Math.min(width / city.map.width, height / city.map.height));
    if (!view) return;
    setCenter(view.center);
    setZoom(highlight.kind === "point" ? 6 : view.zoom);
  }, [highlight, highlightPaths, city]);

  const [mode,setMode]=useState("Street");
  const [route,setRoute]=useState<"od"|"hospital">("hospital");
  const [size,resize]=useState(0);
  const [notice,setNotice]=useState("");
  const imageryRef=useRef<Imagery|null>(null);
  const [revision,paint]=useState(0);
  const photo=mode!=="Street";
  const credits=photo?imageryRef.current?.credits:null;
  useEffect(()=>{
    const box=containerRef.current!;
    const observer=new ResizeObserver(()=>resize(v=>v+1));observer.observe(box);
    const wheel=(e:WheelEvent)=>{
      e.preventDefault();
      const factor=e.deltaY<0?1.25:0.8;
      setZoom(z=>Math.max(0.75,Math.min(24,Number((z*factor).toFixed(2)))));
    };
    const canvas=canvasRef.current!;
    canvas.addEventListener("wheel",wheel,{passive:false});
    return ()=>{observer.disconnect();canvas.removeEventListener("wheel",wheel)};
  },[]);
  useEffect(()=>{
    if(!photo)return;
    setNotice("Loading imagery…");
    const layer=new Imagery(city,()=>paint(i=>i+1),setNotice,msg=>{
      setMode("Street");setNotice("Street fallback · "+msg);
    });
    imageryRef.current=layer;
    void layer.start();
    return ()=>{layer.stop();imageryRef.current=null};
  },[photo,city]);
  useEffect(()=>{
    if(!photo||!credits)return;
    const {width,height}=containerRef.current!.getBoundingClientRect();
    if(width && height)imageryRef.current?.update(center,Math.min(width/city.map.width,height/city.map.height)*zoom,width,height);
  },[photo,credits,city,center,zoom,size]);
  const selectedPaths=useMemo(()=>selectedLinkIds.flatMap(id=>{const l=linkMap.get(id);return l?[linkPointsXY(l,nodeMap)]:[]}),[selectedLinkIds,linkMap,nodeMap]);
  function fitPaths(paths:Point[][]){
    const {width,height}=containerRef.current!.getBoundingClientRect();
    const view=fitSearchGeometry(paths,width,height,Math.min(width/city.map.width,height/city.map.height));
    if(view){setCenter(view.center);setZoom(view.zoom)}
  }
  useEffect(()=>{if(selectedPaths.length)fitPaths(selectedPaths)},[selectedPaths]);
  function fitTrip(kind:"od"|"hospital"){
    setRoute(kind);
    fitPaths([...selectedPaths,...[report?.strategies[0],strategy].map(st=>(st?.probes.during_closure[kind].points??[]).map(([x,y])=>lonLatToXY(city,x,y)))]);
  }
  // Draw map onto high-DPI canvas
  useEffect(() => {
    const canvas = canvasRef.current;
    const box = containerRef.current;
    if (!canvas || !box) return;
    const rect = box.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Base world-to-screen scale
    const fitScale = Math.min(rect.width / city.map.width, rect.height / city.map.height);
    const s = fitScale * zoom;
    const ox = rect.width / 2 - center[0] * s;
    const oy = rect.height / 2 - center[1] * s;

    const toScreenX = (wx: number) => ox + wx * s;
    const toScreenY = (wy: number) => oy + wy * s;

    // 1. Background
    ctx.fillStyle = photo?"#233d42":"#eef1ea";
    ctx.fillRect(0, 0, rect.width, rect.height);
    if(photo){imageryRef.current?.draw(ctx,ox,oy,s,rect.width,rect.height);ctx.fillStyle="rgba(0,18,26,.18)";ctx.fillRect(0,0,rect.width,rect.height)}

    ctx.save();
    ctx.translate(ox, oy);
    ctx.scale(s, s);

    // 2. Routing Buffer Zone (~4 km external bypass perimeter)
    if (showBuffer && city.map.buffer_rings?.length) {
      ctx.beginPath();
      for (const ring of city.map.buffer_rings) {
        ring.forEach(([x, y], idx) => (idx === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
        ctx.closePath();
      }
      ctx.fillStyle = "rgba(218, 214, 198, 0.35)";
      if(!photo)ctx.fill();
      ctx.save();
      ctx.setLineDash([16 / s, 10 / s]);
      ctx.strokeStyle = "#8a7645";
      ctx.lineWidth = 2.0 / s;
      ctx.stroke();
      ctx.restore();
    }

    // 3. AMC Municipal Boundary (2016 48-ward polygon)
    if (showBoundary && city.map.amc_rings?.length) {
      ctx.beginPath();
      for (const ring of city.map.amc_rings) {
        ring.forEach(([x, y], idx) => (idx === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
        ctx.closePath();
      }
      ctx.fillStyle = "#f9fbf5";
      if(!photo)ctx.fill();
      ctx.strokeStyle = "#166553";
      ctx.lineWidth = 2.6 / s;
      ctx.stroke();
    }

    // 4. Sabarmati River
    if (!photo && city.map.river_lines?.length) {
      ctx.beginPath();
      for (const line of city.map.river_lines) {
        line.forEach(([x, y], idx) => (idx === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
      }
      ctx.strokeStyle = "#9dcac7";
      ctx.lineWidth = Math.max(4, 9 * s) / s;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.stroke();
    }

    // Viewport bounds in world coords for culling
    const minWX = -ox / s - 40 / s;
    const maxWX = (rect.width - ox) / s + 40 / s;
    const minWY = -oy / s - 40 / s;
    const maxWY = (rect.height - oy) / s + 40 / s;

    const strokeBucket = (indices: number[], color: string, pxWidth: number) => {
      if (!indices.length || (photo && mode==="Satellite")) return;
      if(photo)color="rgba(255,255,240,.65)";
      ctx.beginPath();
      for (const i of indices) {
        const pts = grid.polylines[i];
        let visible = false;
        for (const [x, y] of pts) {
          if (x >= minWX && x <= maxWX && y >= minWY && y <= maxWY) {
            visible = true;
            break;
          }
        }
        if (!visible) continue;
        pts.forEach(([x, y], k) => (k === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
      }
      ctx.strokeStyle = color;
      ctx.lineWidth = pxWidth / s;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.stroke();
    };

    // 5. Base Road Network (common graph)
    if (zoom >= 1.55) {
      strokeBucket(bucketedLinks.local, "#cfd5ca", zoom >= 3.0 ? 1.2 : 0.75);
    }
    strokeBucket(bucketedLinks.tertiary, "#b4bfb2", zoom >= 2.2 ? 1.5 : 0.9);
    strokeBucket(bucketedLinks.secondary, "#869d8e", Math.min(2.6, 1.15 + zoom * 0.25));
    strokeBucket(bucketedLinks.primary, "#607d6d", Math.min(3.4, 1.45 + zoom * 0.35));
    strokeBucket(bucketedLinks.trunk, "#a36a39", Math.min(4.2, 1.85 + zoom * 0.45));
    strokeBucket(bucketedLinks.bridge, "#355e59", Math.min(4.6, 2.0 + zoom * 0.45));

    // 6. Diverted Traffic & Frame Replay Overlay
    const closedSet = new Set(frame?.closed_links ?? []);
    if (frame?.phase==="closure" && strategy && strategy.id !== "baseline") {
      // Extra diverted flows
      const topDiv = strategy.top_diverted_roads ?? [];
      for (const dr of topDiv) {
        const l = linkMap.get(dr.link_id);
        if (!l || dr.delta_flow <= 0) continue;
        const pts = linkPointsXY(l, nodeMap);
        ctx.beginPath();
        pts.forEach(([x, y], k) => (k === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
        ctx.strokeStyle = strategy.id === "managed_diversion" ? "rgba(2, 132, 199, 0.72)" : "rgba(217, 119, 6, 0.75)";
        ctx.lineWidth = Math.min(7, 3.0 + Math.sqrt(dr.delta_flow) * 0.25) / s;
        ctx.stroke();
      }
    }

    if (frame?.link_state) {
      for (const [lid, [flow, q, isClosed, spill]] of Object.entries(frame.link_state)) {
        if (!q && !isClosed && !spill) {
          const road=linkMap.get(lid);
          if(flow && road){
            const line=linkPointsXY(road,nodeMap);
            ctx.beginPath();line.forEach(([x,y],i)=>i?ctx.lineTo(x,y):ctx.moveTo(x,y));
            ctx.strokeStyle=showProbeRoutes?"rgba(0,130,171,.58)":"#008eae";ctx.lineWidth=Math.min(5,1+Math.sqrt(flow))/s;ctx.stroke();
          }
          continue;
        }
        const l = linkMap.get(lid);
        if (!l) continue;
        const pts = linkPointsXY(l, nodeMap);
        ctx.beginPath();
        pts.forEach(([x, y], k) => (k === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
        if (isClosed) {
          continue; // drawn as a striped corridor above the route layer
        } else if (spill > 0) {
          ctx.strokeStyle = "#dc2626";
          ctx.lineWidth = 5.0 / s;
        } else if (q >= 3) {
          ctx.strokeStyle = "#d97706";
          ctx.lineWidth = 4.0 / s;
        } else {
          continue;
        }
        ctx.stroke();
      }
    }

    // 7. Ambiguous Candidate Stretches
    for (const cand of candidateStretches) {
      ctx.beginPath();
      for (const idx of cand.link_indices) {
        const pts = grid.polylines[idx];
        pts.forEach(([x, y], k) => (k === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
      }
      ctx.strokeStyle = "rgba(234, 179, 8, 0.85)";
      ctx.lineWidth = 6.0 / s;
      ctx.stroke();
    }

    // 9. Probe O-D and Hospital Routes (Baseline vs During Closure)
    if (showProbeRoutes && report && strategy) {
      const baseStrat = report.strategies.find((st) => st.id === "baseline");
      const before=baseStrat?.probes.during_closure[route].points??[];
      const after=strategy.probes.during_closure[route].points??[];
      const drawGeoRoute = (lonlats: Point[], color: string, widthPx: number, dashed: boolean) => {
        if (lonlats.length < 2) return;
        ctx.save();
        if (dashed) ctx.setLineDash([9 / s, 6 / s]);
        ctx.beginPath();
        lonlats.forEach(([lon, lat], k) => {
          const [wx, wy] = lonLatToXY(city, lon, lat);
          k === 0 ? ctx.moveTo(wx, wy) : ctx.lineTo(wx, wy);
        });
        ctx.strokeStyle = color;
        ctx.lineWidth = widthPx / s;
        ctx.stroke();
        ctx.restore();
      };
      drawGeoRoute(before,"white",9,false);
      if(strategy.id!=="baseline"){drawGeoRoute(after,"white",8,false);drawGeoRoute(after,"#d5530b",5,false)}
      drawGeoRoute(before,"#006343",4,true);
    }

    const comparing=!!report && showProbeRoutes;
    const targetName=strategy?.probes.during_closure.hospital.hospital_name;
    const target=(h:CityData["hospitals"][number])=>selectedHospitalId?h.node_id===selectedHospitalId:!!targetName && h.name===targetName;
    // 10. Hospitals
    if (showPlaces) {
      for (const h of city.hospitals) {
        const isTarget = target(h);
        if(!isTarget && (comparing||zoom<3))continue;
        const r = (isTarget ? 8 : 5.5) / s;
        ctx.fillStyle = isTarget ? "#0369a1" : "#1d5b68";
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1.6 / s;
        ctx.beginPath();
        ctx.rect(h.x - r, h.y - r, r * 2, r * 2);
        ctx.fill();
        ctx.stroke();
        // Plus sign
        ctx.beginPath();
        ctx.moveTo(h.x - r * 0.55, h.y);
        ctx.lineTo(h.x + r * 0.55, h.y);
        ctx.moveTo(h.x, h.y - r * 0.55);
        ctx.lineTo(h.x, h.y + r * 0.55);
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1.8 / s;
        ctx.stroke();
      }
    }

    // 11. Stretch Start/End and O-D Origin/Dest Pins
    const drawPin = (nodeId: string | null, color: string, label: string) => {
      if (!nodeId) return;
      const n = nodeMap.get(nodeId);
      if (!n) return;
      ctx.beginPath();
      ctx.arc(n.x, n.y, 7 / s, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 2 / s;
      ctx.stroke();
      ctx.font = `700 ${11 / s}px sans-serif`;
      ctx.fillStyle = "#111827";
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 3 / s;
      ctx.strokeText(label, n.x + 10 / s, n.y + 4 / s);
      ctx.fillText(label, n.x + 10 / s, n.y + 4 / s);
    };
    if(!report && pickMode!=="select_road") drawPin(stretchStartNodeId, "#0f766e", "A");
    if(!report && pickMode!=="select_road") drawPin(stretchEndNodeId, "#0f766e", "B");
    drawPin(odOriginId, "#0284c7", "Origin");
    if(!report||route==="od") drawPin(odDestId, "#ea580c", "Dest");

    ctx.restore();

    if(state!=="open"){
      const lines=state==="closed"?Array.from(closedSet).flatMap(id=>{
        const road=linkMap.get(id);return road?[linkPointsXY(road,nodeMap)]:[];
      }):selectedPaths;
      if(lines.length){
        buffer.current??=document.createElement("canvas");
        drawCorridor(ctx,buffer.current,lines.map(line=>line.map(([x,y]):Point=>[toScreenX(x),toScreenY(y)])),state==="closed",zoom,dpr);
      }
    }
    // 12. Collision-culled Screen-Space Place & Hospital Labels
    if (showPlaces) {
      const placedBoxes: { x: number; y: number; w: number; h: number }[] = [];
      ctx.font = "600 11px Inter, system-ui, sans-serif";
      const candidates: { name: string; sx: number; sy: number; color: string; prio: number }[] = [];
      for (const h of city.hospitals) {
        if (target(h) || (!comparing && zoom >= 4)) {
          candidates.push({
            name: h.name,
            sx: toScreenX(h.x),
            sy: toScreenY(h.y) - 10,
            color: "#0c4a6e",
            prio: target(h) ? 100 : 40,
          });
        }
      }
      for (const p of city.places) {
        const prio = p.place === "city" ? 90 : p.place === "suburb" ? 65 : 30;
        if (zoom < 1.3 && prio < 60) continue;
        if ((comparing || zoom < 2.2) && prio < 40) continue;
        candidates.push({
          name: p.name,
          sx: toScreenX(p.x),
          sy: toScreenY(p.y),
          color: "#3f5146",
          prio,
        });
      }
      candidates.sort((a, b) => b.prio - a.prio);
      for (const c of candidates) {
        if (c.sx < 20 || c.sx > rect.width - 20 || c.sy < 20 || c.sy > rect.height - 20) continue;
        const w = c.name.length * 6.5 + 10;
        const h = 15;
        const bx = c.sx - w / 2;
        const by = c.sy - h / 2;
        if (placedBoxes.some((b) => b.x < bx + w + 4 && b.x + b.w + 4 > bx && b.y < by + h + 2 && b.y + b.h + 2 > by)) {
          continue;
        }
        placedBoxes.push({ x: bx, y: by, w, h });
        ctx.textAlign = "center";
        ctx.lineWidth = 3;
        ctx.strokeStyle = "rgba(249, 251, 245, 0.9)";
        ctx.strokeText(c.name, c.sx, c.sy);
        ctx.fillStyle = c.color;
        ctx.fillText(c.name, c.sx, c.sy);
      }
    }
    if (highlight?.kind==="point") {
      ctx.save();
      ctx.beginPath();
      const [x,y]=highlight.position;
      ctx.arc(toScreenX(x),toScreenY(y),12,0,Math.PI*2);
      ctx.lineWidth = 9;
      ctx.strokeStyle = "white";
      ctx.stroke();
      ctx.lineWidth = 5;
      ctx.strokeStyle = "#7134c6";
      ctx.stroke();
      ctx.restore();
    }
  }, [
    highlight,
    state, selectedPaths, highlightPaths, revision, photo, mode, size, route,
    city,
    zoom,
    center,
    selectedLinkIds,
    candidateStretches,
    stretchStartNodeId,
    stretchEndNodeId,
    odOriginId,
    odDestId,
    selectedHospitalId,
    report,
    strategy,
    frame,
    showBoundary,
    showBuffer,
    showPlaces,
    showProbeRoutes,
    bucketedLinks,
    grid,
    linkMap,
    nodeMap,
  ]);

  function screenToWorld(clientX: number, clientY: number): Point | null {
    const box = containerRef.current;
    if (!box) return null;
    const rect = box.getBoundingClientRect();
    const fitScale = Math.min(rect.width / city.map.width, rect.height / city.map.height);
    const s = fitScale * zoom;
    const ox = rect.width / 2 - center[0] * s;
    const oy = rect.height / 2 - center[1] * s;
    return [(clientX - rect.left - ox) / s, (clientY - rect.top - oy) / s];
  }

  function worldScale(): number {
    const box = containerRef.current;
    if (!box) return 1;
    const rect = box.getBoundingClientRect();
    return Math.min(rect.width / city.map.width, rect.height / city.map.height) * zoom;
  }

  return (
    <div ref={containerRef} className="relative h-full w-full select-none overflow-hidden rounded-lg border border-stone-300 bg-[#eef1ea]">
      <canvas
        data-corridor={state==="selected"&&!selectedPaths.length?"none":state}
        ref={canvasRef}
        className={`block h-full w-full ${pickMode === "select_road" ? "cursor-pointer" : "cursor-crosshair"}`}
        style={{touchAction:"none"}}
        onPointerDown={(e) => {
          e.currentTarget.setPointerCapture(e.pointerId);
          dragRef.current = { x: e.clientX, y: e.clientY, cx: center[0], cy: center[1], moved: false };
        }}
        onPointerMove={(e) => {
          const d = dragRef.current;
          if (d) {
            const dx = e.clientX - d.x;
            const dy = e.clientY - d.y;
            if (Math.hypot(dx, dy) > 4) {
              d.moved = true;
              const s = worldScale();
              setCenter([d.cx - dx / s, d.cy - dy / s]);
            }
            return;
          }
          const wp = screenToWorld(e.clientX, e.clientY);
          if (!wp) return;
          const idx = findNearestLink(grid, wp[0], wp[1], 14 / worldScale());
          if (idx !== null) {
            const l = city.links[idx];
            setHoverText(`${l.name}${l.name_gu ? ` (${l.name_gu})` : ""} · ${l.highway} · ${l.direction === "both" ? "Two-way" : "One-way"}`);
          } else {
            setHoverText("");
          }
        }}
        onPointerUp={(e) => {
          const moved = dragRef.current?.moved;
          dragRef.current = null;
          if (moved) return;
          const wp = screenToWorld(e.clientX, e.clientY);
          if (!wp) return;
          const idx = findNearestLink(grid, wp[0], wp[1], 18 / worldScale());
          if (idx === null) return;
          const link = city.links[idx];
          const na = nodeMap.get(link.a)!;
          const nb = nodeMap.get(link.b)!;
          const da = Math.hypot(wp[0] - na.x, wp[1] - na.y);
          const db = Math.hypot(wp[0] - nb.x, wp[1] - nb.y);
          const nearestNode = da <= db ? na : nb;
          if (pickMode === "select_road") {
            onSelectLink(link, nearestNode.id);
          } else {
            onPickNode(nearestNode);
          }
        }}
        onPointerCancel={() => {
          dragRef.current = null;
        }}
      />

      {highlight && (
        <div style={{ position: "absolute", left: 12, bottom: 96, maxWidth: "80%", padding: "5px 9px", background: "white", border: "2px solid #7134c6", borderRadius: 6, fontSize: 12, color: "#532493" }}>
          <span role="status">Search selection · {highlight.label}</span>
          <button type="button" aria-label="Clear search highlight" onClick={onClearHighlight} style={{ marginLeft: 10 }}>×</button>
        </div>
      )}

      {/* Top-left hover & mode indicator */}
      <div className="pointer-events-none absolute left-3 top-3 hidden md:flex max-w-[44%] flex-col gap-1.5">
        <div className="rounded-md border border-stone-300/90 bg-white/95 px-2.5 py-1.5 text-xs text-stone-800 shadow-sm">
          <span className="font-semibold text-emerald-900">
            {pickMode === "select_road"
              ? "Click any road to inspect & select"
              : pickMode === "stretch_start"
              ? "Click Start Junction (A) on map"
              : pickMode === "stretch_end"
              ? "Click End Junction (B) on map"
              : pickMode === "od_origin"
              ? "Click O-D Origin junction on map"
              : "Click O-D Destination junction on map"}
          </span>
          {hoverText && <div className="mt-0.5 text-[11px] text-stone-600">{hoverText}</div>}
        </div>
      </div>

      {/* Bottom-right zoom controls */}
      <div className="absolute bottom-3 right-3 flex flex-col overflow-hidden rounded-md border border-stone-300 bg-white/95 shadow-sm">
        <button
          type="button"
          className="px-2.5 py-1.5 text-sm font-bold text-stone-700 hover:bg-stone-100"
          onClick={() => setZoom((z) => Math.min(24, Number((z * 1.4).toFixed(2))))}
          aria-label="Zoom in"
        >
          +
        </button>
        <button
          type="button"
          className="border-t border-stone-200 px-2.5 py-1.5 text-sm font-bold text-stone-700 hover:bg-stone-100"
          onClick={() => setZoom((z) => Math.max(0.75, Number((z / 1.4).toFixed(2))))}
          aria-label="Zoom out"
        >
          −
        </button>
        <button
          type="button"
          className="border-t border-stone-200 px-2 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100"
          onClick={() => {
            setZoom(1.05);
            setCenter([city.map.width * 0.5, city.map.height * 0.48]);
          }}
          aria-label="Reset map view"
        >
          Fit
        </button>
      </div>

      <div className="absolute left-2 bottom-2 right-14 text-[11px] flex flex-col items-start gap-1">
        {notice && <div role="status" className="bg-white text-amber-900 px-2 rounded">{notice} <button onClick={()=>setNotice("")} aria-label="Dismiss imagery message">×</button></div>}
        {credits && <div className="bg-white px-2 rounded flex items-center gap-2"><a href="https://www.maptiler.com/" target="_blank" rel="noreferrer"><img alt="MapTiler" width="74" src="https://api.maptiler.com/resources/logo.svg"/></a><a href="https://www.maptiler.com/copyright/">{credits}</a></div>}
        <div className="bg-white/95 shadow rounded p-1.5 flex flex-wrap gap-x-3 font-semibold">
          {state==="selected" && !!selectedPaths.length && <span className="text-purple-800"><i className="inline-block w-5 h-2.5 border border-dashed border-purple-800 bg-purple-200"/> Selected</span>}
          {state==="closed" && <span className="text-red-800"><i className="inline-block w-5 h-2.5 border border-red-800" style={{background:"repeating-linear-gradient(135deg,#fecaca 0 3px,#be123c 3px 5px)"}}/> Closed · {report?.resolved_selection.resolved_direction}</span>}
          {frame?.phase==="recovery" && strategy?.id!=="baseline" && <span className="text-emerald-800">Road reopened</span>}
          {frame && <span className="text-red-700">━ Spillback</span>}
          {frame && <><span className="text-cyan-700">━ Flow</span><span className="text-amber-700">━ Queue / extra traffic</span></>}
          {report && showProbeRoutes && <><span className="text-emerald-800">┅ Open road</span>{strategy?.id!=="baseline" && <span className="text-orange-700">━ With closure</span>}<span>Mid-closure comparison</span></>}
          <a href="https://www.openstreetmap.org/copyright">© OpenStreetMap</a>
        </div>
      </div>
      <div className="absolute right-2 top-2 flex flex-col items-end gap-1 text-xs">
       <div className="rounded-md bg-white p-1 shadow flex">{["Street","Satellite","Hybrid"].map(m=><button type="button" key={m} aria-pressed={mode===m} onClick={()=>{setNotice("");setMode(m)}} className={"rounded p-2 "+(mode===m?"bg-emerald-900 text-white":"text-stone-700")}>{m}</button>)}</div>
       {!!selectedPaths.length && <button type="button" className="bg-white shadow rounded p-2" onClick={()=>fitPaths(selectedPaths)}>Focus closure</button>}
       {report&&showProbeRoutes&&<div className="rounded bg-white shadow p-1">{(["hospital","od"] as const).map(k=><button key={k} className={"p-2 rounded "+(route===k?"bg-emerald-100":"")} onClick={()=>fitTrip(k)}>{k==="od"?"Trip routes":"Hospital routes"}</button>)}</div>}
      </div>
    </div>
  );
}
