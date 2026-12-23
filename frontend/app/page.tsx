"use client";
import {parseDemand,parseWeights} from "../lib/demand";
import { useEffect, useMemo, useState } from "react";
import type {
  CityConfig,
  CityData,
  CityLink,
  CityNode,
  CitywideReport,
  EngineMode,
  Progress,
  RoadStretchCandidate,
  SearchResponse,
  TrafficSnapshot,
} from "../lib/types";
import {
  connectedJunctionLinks,
  formatIstTime,
  localSearchCity,
  resolveStretchLocal,
  validDirectionsForLinks,
} from "../lib/city";
import {
  cancelBrowserRun,
  detectRuntime,
  downloadExportJson,
  executeSimulation,
  fetchTrafficStatus,
  interpretQuestion,
  loadCityData,
  previewStretch,
  searchRemote,
} from "../lib/service";
import CitywideMap, { type MapPickMode } from "../components/CitywideMap";
import type { SearchHighlight } from "../lib/searchHighlight";
import Brief from "../components/Brief";
import ResultsPanel from "../components/ResultsPanel";

function todayIstIso(): string {
  const d = new Date(Date.now() + 5.5 * 3600 * 1000);
  return d.toISOString().slice(0, 10);
}

export default function CitywideSimulatorPage() {
  const [city, setCity] = useState<CityData | null>(null);
  const [loadError, setLoadError] = useState("");
  const [engine, setEngine] = useState<EngineMode>("browser");
  const [buildInfo, setBuildInfo] = useState<{ build_id?: string; dataset_version?: string }>({});
  const [trafficStatus, setTrafficStatus] = useState<TrafficSnapshot | null>(null);


  // Selection & map state
  const [selectedLinkIds, setSelectedLinkIds] = useState<string[]>([]);
  const [inspectedNodeId, setInspectedNodeId] = useState<string | null>(null);
  const [stretchStartId, setStretchStartId] = useState<string | null>(null);
  const [stretchEndId, setStretchEndId] = useState<string | null>(null);
  const [pickMode, setPickMode] = useState<MapPickMode>("select_road");
  const [highlight, setHighlight] = useState<SearchHighlight | null>(null);
  const [focusCoords, setFocusCoords] = useState<[number, number] | null>(null);

  // Search & NL disambiguation
  const [searchText, setSearchText] = useState("");
  const [searchResults, setSearchResults] = useState<SearchResponse | null>(null);
  const [candidateStretches, setCandidateStretches] = useState<RoadStretchCandidate[]>([]);
  const [question,setQuestion]=useState("");
  const [nlAssumptions, setNlAssumptions] = useState<string[]>([]);
  const [nlMessage, setNlMessage] = useState("");

  // Scenario controls
  const [direction, setDirection] = useState("both");
  const [closureDate, setClosureDate] = useState(todayIstIso);
  const [startTimeIst, setStartTimeIst] = useState("17:30");
  const [durationMin, setDurationMin] = useState(120);
  const [rainMmH, setRainMmH] = useState(0);
  const [weights,setWeights]=useState("");
  const [counts,setCounts]=useState("");
  const [demandScale, setDemandScale] = useState(1.0);
  const [replications, setReplications] = useState(1);
  const [seed, setSeed] = useState(2026);
  const [trafficProvider, setTrafficProvider] = useState("modeled");
  const [managedCompliance, setManagedCompliance] = useState(0.75);
  const [managedSignalShift, setManagedSignalShift] = useState(0.15);
  const [odOriginId, setOdOriginId] = useState<string>("");
  const [odDestId, setOdDestId] = useState<string>("");
  const [hospitalId, setHospitalId] = useState<string>("");

  // Layers
  const [showBoundary, setShowBoundary] = useState(true);
  const [showBuffer, setShowBuffer] = useState(true);
  const [showPlaces, setShowPlaces] = useState(true);
  const [showProbeRoutes, setShowProbeRoutes] = useState(true);

  // Execution & Replay
  const [busy, setBusy] = useState(false);
  const [planning, setPlanning] = useState(false);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [runError, setRunError] = useState("");
  const [report, setReport] = useState<CitywideReport | null>(null);
  const [activeStrategyId, setActiveStrategyId] = useState("closure");
  const [frameIx, setFrameIx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);

  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const [rt, c] = await Promise.all([detectRuntime(), loadCityData()]);
        if (!mounted) return;
        setEngine(rt.mode);
        setBuildInfo({ build_id: rt.build_id, dataset_version: rt.dataset_version ?? c.dataset_version });
        setCity(c);

        if (c.zones.length >= 2) {
          setOdOriginId(c.zones[0].node_id);
          setOdDestId(c.zones[Math.floor(c.zones.length / 2)].node_id);
        }
        const ts = await fetchTrafficStatus(rt.mode, { date_ist: todayIstIso(), time_ist: "17:30", provider:"modeled" });
        if (mounted) setTrafficStatus(ts.traffic);
      } catch (e) {
        if (mounted) setLoadError(e instanceof Error ? e.message : "Failed to initialize citywide map.");
      }
    })();
    return () => {
      mounted = false;
    };
  }, []);

  const nodeMap = useMemo(() => new Map((city?.nodes ?? []).map((n) => [n.id, n])), [city]);
  const linkMap = useMemo(() => new Map((city?.links ?? []).map((l) => [l.id, l])), [city]);

  const selectedLinks = useMemo(
    () => selectedLinkIds.map((id) => linkMap.get(id)).filter((x): x is CityLink => Boolean(x)),
    [selectedLinkIds, linkMap]
  );

  const validDirections = useMemo(() => {
    if (!selectedLinks.length) return ["both", "northbound", "southbound", "eastbound", "westbound"];
    return validDirectionsForLinks(selectedLinks, nodeMap);
  }, [selectedLinks, nodeMap]);

  const inspectedJunction = inspectedNodeId ? nodeMap.get(inspectedNodeId) : undefined;
  const connectedAtJunction = useMemo(
    () => (city && inspectedNodeId ? connectedJunctionLinks(city, inspectedNodeId) : []),
    [city, inspectedNodeId]
  );

  const activeStrategy = useMemo(
    () => report?.strategies.find((s) => s.id === activeStrategyId) ?? report?.strategies[1] ?? report?.strategies[0] ?? null,
    [report, activeStrategyId]
  );
  const frames = activeStrategy?.frames ?? [];
  const curFrame = frames[Math.min(frameIx, Math.max(0, frames.length - 1))] ?? null;

  useEffect(() => {
    if (!playing || !frames.length) return;
    if (frameIx >= frames.length - 1) {
      setPlaying(false);
      return;
    }
    const timer = setTimeout(() => setFrameIx((i) => Math.min(frames.length - 1, i + 1)), 700 / speed);
    return () => clearTimeout(timer);
  }, [playing, frameIx, speed, frames.length]);

  const [check,setCheck]=useState("");
  const settings=JSON.stringify([weights,counts,selectedLinkIds,stretchStartId,stretchEndId,direction,closureDate,startTimeIst,durationMin,rainMmH,demandScale,replications,seed,hospitalId,odOriginId,odDestId,managedCompliance,managedSignalShift,trafficProvider]);
  const [runSettings,setRunSettings]=useState("");
  useEffect(()=>{if(report && settings!==runSettings){setReport(null);setPlaying(false)}},[settings,report,runSettings]);
  useEffect(()=>setCheck(""),[selectedLinkIds]);
  async function checkNow(){
    const id=selectedLinkIds[0];setCheck("Checking first segment…");
    try{
      const response=await fetch("./api/traffic/status?target_only=true&provider=tomtom&link_ids="+encodeURIComponent(id),{signal:AbortSignal.timeout(35000)});
      const {traffic:t}=await response.json();
      const row=Object.values(t.matched_links??{}).find((x:any)=>x.link_id===id && !x.provider_road_closure && x.observed_speed_kph>0) as {observed_speed_kph:number}|undefined;
      setCheck(t.provider==="tomtom" && t.status==="live" && row && !t.stale ?
      "TomTom · "+id+" · "+row.observed_speed_kph+" km/h · "+"retrieved "+t.queried_at_ist+" · cache age "+t.age_seconds+" s. Measurement time unknown. Separate from the run." :
      !t.available_credentials?.tomtom?"TomTom unavailable. Set TOMTOM_API_KEY in .env and restart.":"No usable TomTom speed for "+id+". "+t.message);
    }catch{setCheck("TomTom unavailable. Check the server and connection.")}
  }
  async function refreshTrafficBanner(nextProvider = trafficProvider) {
    const ts = await fetchTrafficStatus(engine, {
      date_ist: closureDate,
      time_ist: startTimeIst,
      provider: nextProvider,
      link_ids: selectedLinkIds,
    });
    setTrafficStatus(ts.traffic);
  }

  function handleSelectLink(link: CityLink, clickedNodeId: string) {
    setHighlight(null);
    setSelectedLinkIds([link.id]);
    setInspectedNodeId(clickedNodeId);
    setStretchStartId(link.a);
    setStretchEndId(link.b);
    setCandidateStretches([]);
    setRunError("");
    const valid = validDirectionsForLinks([link], nodeMap);
    if (!valid.includes(direction) && valid.length) {
      setDirection(valid.includes("both") ? "both" : valid[0]);
    }
  }

  async function handlePickNode(node: CityNode) {
    if (!city) return;
    if (pickMode === "od_origin") {
      setOdOriginId(node.id);
      setPickMode("select_road");
      return;
    }
    if (pickMode === "od_dest") {
      setOdDestId(node.id);
      setPickMode("select_road");
      return;
    }
    if (pickMode === "stretch_start") {
      setStretchStartId(node.id);
      setInspectedNodeId(node.id);
      setPickMode("stretch_end");
      return;
    }
    if (pickMode === "stretch_end") {
      setStretchEndId(node.id);
      setPickMode("select_road");
      if (!stretchStartId || stretchStartId === node.id) {
        setRunError("Select two distinct junctions for a road stretch.");
        return;
      }
      try {
        setRunError("");
        const roadHint = selectedLinks[0]?.name && selectedLinks[0].name !== "Unnamed road" ? selectedLinks[0].name : undefined;
        const ids =
          engine === "server"
            ? (await previewStretch(engine, stretchStartId, node.id, roadHint)).link_ids
            : resolveStretchLocal(city, stretchStartId, node.id, roadHint);
        setHighlight(null);
        setSelectedLinkIds(ids);
        setCandidateStretches([]);
      } catch (e) {
        setRunError(e instanceof Error ? e.message : "Could not resolve continuous stretch.");
      }
    }
  }

  async function selectFullCarriageway() {
    if (!city || !selectedLinks.length) return;
    const target = selectedLinks[0];
    const res = localSearchCity(city, nodeMap, target.name);
    const match = res.roads.find((r) => r.link_ids.includes(target.id)) ?? res.roads[0];
    if (match) {
      setHighlight(null);
      setSelectedLinkIds(match.link_ids);
      setCandidateStretches([]);
      if (!match.valid_directions.includes(direction) && match.valid_directions.length) {
        setDirection(match.valid_directions.includes("both") ? "both" : match.valid_directions[0]);
      }
    }
  }

  function chooseRoad(result: RoadStretchCandidate) {
    setSelectedLinkIds(result.link_ids);
    setStretchStartId(null);
    setStretchEndId(null);
    setInspectedNodeId(null);
    setCandidateStretches([]);
    setSearchResults(null);
    setPickMode("select_road");
    setHighlight({ kind: "road", label: result.label + " (" + result.length_km + " km)", linkIds: result.link_ids });
    if (!result.valid_directions.includes(direction) && result.valid_directions.length) {
      setDirection(result.valid_directions.includes("both") ? "both" : result.valid_directions[0]);
    }
  }

  async function handleSearch(e: React.FormEvent) {
    e.preventDefault();
    if (!city || !searchText.trim()) return;
    const res = engine === "server" ? await searchRemote(searchText.trim()) : localSearchCity(city, nodeMap, searchText.trim());
    setSearchResults(res);
    setCandidateStretches(res.roads);
  }

  async function handleResolveQuestion() {
    if (!city || !question.trim()) return;
    setPlanning(true);
    setRunError("");
    setNlMessage("");
    setNlAssumptions([]);
    try {
      const selCtx: Record<string, unknown> = {
        closed_link_ids: selectedLinkIds.length ? selectedLinkIds : undefined,
        from_node_id: stretchStartId ?? undefined,
        to_node_id: stretchEndId ?? undefined,
        direction,
        od_origin_id: odOriginId || undefined,
        od_dest_id: odDestId || undefined,
        hospital_id: hospitalId || undefined,
        seed,
        replications,
      };
      const res = await interpretQuestion(engine, question.trim(), selCtx);
      setNlAssumptions(res.assumptions ?? []);
      if (res.status === "needs_disambiguation") {
        setCandidateStretches(res.candidates ?? []);
        setNlMessage(res.message ?? "Multiple stretches match this road name; pick a candidate or click two endpoints.");
        if (res.draft_config) {
          setClosureDate(res.draft_config.closure_date);
          setStartTimeIst(res.draft_config.start_time_ist);
          setDurationMin(res.draft_config.duration_min);
          if (res.requested_direction) setDirection(res.requested_direction);
        }
        return;
      }
      if (res.status === "invalid_direction") {
        setRunError(res.error ?? "Invalid direction for selected carriageway.");
        return;
      }
      if (res.config) {
        const cfg: CityConfig = res.config;
        setHighlight(null);
        setSelectedLinkIds(cfg.closed_link_ids ?? []);
        setDirection(cfg.direction);
        setClosureDate(cfg.closure_date);
        setStartTimeIst(cfg.start_time_ist);
        setDurationMin(cfg.duration_min);
        setRainMmH(cfg.rain_mm_h);
        setDemandScale(cfg.demand_scale);
        if (cfg.hospital_id) setHospitalId(cfg.hospital_id);
        setCandidateStretches([]);
        setNlMessage("Resolved scenario parameters shown below. Click Run Comparison to compute.");
      }
    } catch (e) {
      setRunError(e instanceof Error ? e.message : "Could not interpret question.");
    } finally {
      setPlanning(false);
    }
  }

  async function handleRunSimulation(e?: React.FormEvent) {
    e?.preventDefault();
    if (!city || busy) return;
    if (!selectedLinkIds.length && !(stretchStartId && stretchEndId)) {
      setRunError("Select a road segment, carriageway, or Start→End stretch on the map before running.");
      return;
    }
    setBusy(true);
    setRunError("");
    setProgress(null);
    setPlaying(false);
    try {
      const cfg: CityConfig = {
        closed_link_ids: selectedLinkIds,
        from_node_id: stretchStartId,
        to_node_id: stretchEndId,
        direction,
        closure_date: closureDate,
        start_time_ist: startTimeIst,
        duration_min: durationMin,
        warmup_min: 45,
        recovery_min: 90,
        rain_mm_h: rainMmH,
        demand_scale: counts.trim()?1:demandScale,
        od_counts: parseDemand(counts),
        activity_weights: parseWeights(weights),
        seed,
        replications,
        od_origin_id: odOriginId || null,
        od_dest_id: odDestId || null,
        hospital_id: hospitalId || null,
        managed_compliance: managedCompliance,
        managed_signal_shift: managedSignalShift,
        traffic_provider: trafficProvider,
        fast_preview: replications === 1,
      };
      const out = await executeSimulation(engine, cfg, question.trim() || null, setProgress);
      setRunSettings(settings);setHighlight(null);setReport(out);
      setTrafficStatus(out.traffic_evidence);
      setActiveStrategyId("closure");
      // Jump timeline to middle of closure window
      const closureFrames = out.strategies.find((s) => s.id === "closure")?.frames ?? [];
      const midIdx = closureFrames.findIndex((f) => f.minute >= out.config.warmup_min + Math.floor(out.config.duration_min/2));
      setFrameIx(midIdx >= 0 ? midIdx : 0);
      setTimeout(()=>document.getElementById("comparisons")?.scrollIntoView({ behavior: "smooth" }),100);
    } catch (e) {
      setRunError(e instanceof Error ? e.message : "Simulation failed.");
    } finally {
      setBusy(false);
      setProgress(null);
    }
  }

  if (loadError) {
    return (
      <main className="mx-auto max-w-3xl p-8">
        <div className="rounded-xl border border-red-300 bg-red-50 p-6 text-red-900">
          <h1 className="text-lg font-bold">Could not load Ahmedabad Citywide Map</h1>
          <p className="mt-2 text-sm">{loadError}</p>
        </div>
      </main>
    );
  }

  if (!city) {
    return (
      <main className="flex min-h-screen items-center justify-center p-8">
        <div className="rounded-xl border border-stone-300 bg-white px-6 py-4 text-sm font-medium text-stone-700 shadow-sm">
          Loading CAUSALIS Ahmedabad road graph (AMC boundary + routing buffer)…
        </div>
      </main>
    );
  }

  const audit = city.provenance.build_audit ?? {};

  return (
    <div className="min-h-screen bg-[#f2f4ef] text-stone-900">
      {report && <Brief r={report}/>}
      <header className="sticky top-0 z-20 border-b border-stone-300 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-3 px-4 py-2.5 lg:px-8">
          <div className="flex items-center gap-3">
            <img src="./causalis-mark.svg" alt="" className="h-8 w-8 rounded-lg" />
            <div>
              <div className="text-base font-bold tracking-tight text-emerald-950">
                CAUSALIS
                <span className="ml-2 rounded bg-emerald-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-emerald-900">
                  CITYWIDE AHMEDABAD
                </span>
              </div>
              <div className="text-[11px] text-stone-500">
                Urban Decision Intelligence &amp; Traffic Simulation Platform ·{" "}
                {String(audit.displayed_road_segments ?? city.links.length)} selectable segments ·{" "}
                {String(audit.directed_routing_edges ?? "")} directed arcs · {city.hospitals.length} mapped hospitals
              </div>
            </div>
          </div>

          <nav className="flex items-center gap-4 text-xs font-medium text-stone-600">
            <a href="#workspace" className="hover:text-emerald-800">Workspace</a>
            <a href="#comparisons" className="hover:text-emerald-800">Results</a>
          </nav>

          <div className="flex items-center gap-2">
            <span className="hidden rounded border border-stone-200 bg-stone-50 px-2 py-1 font-mono text-[10px] text-stone-600 xl:inline">
              {engine === "server" ? "API Backend" : "Browser WASM"} · {buildInfo.build_id ?? "citywide-2.1.0"} · {city.dataset_version}
            </span>
            <button type="button" disabled={!report} onClick={()=>window.print()} className="rounded-md bg-emerald-900 text-white text-xs p-2 disabled:opacity-40">Print / PDF</button>
            <button
              type="button"
              disabled={!report}
              onClick={() => report && downloadExportJson(report)}
              className="rounded-md border border-stone-300 bg-white px-3 py-1.5 text-xs font-semibold text-stone-800 shadow-sm hover:bg-stone-50 disabled:opacity-40"
            >
              Export JSON
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1600px] px-4 py-4 lg:px-8">
        {/* First-load Traffic Feed Banner */}
        <div
          className={`mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3.5 py-2 text-xs ${
            trafficStatus?.data_classification === "observed_live"
              ? "border-emerald-300 bg-emerald-50 text-emerald-950"
              : trafficStatus?.data_classification === "stale_observation"
              ? "border-amber-300 bg-amber-50 text-amber-950"
              : "border-stone-300 bg-white text-stone-700"
          }`}
          role="status"
        >
          <div>
            <span className="font-semibold">
              {trafficStatus?.data_classification === "observed_live"
                ? `Observed Live Traffic (${trafficStatus.provider.toUpperCase()})`
                : trafficStatus?.data_classification === "stale_observation"
                ? `Stale Observation (${trafficStatus.provider.toUpperCase()}, ${Math.round(trafficStatus.age_seconds ?? 0)}s old)`
                : "Modeled traffic · generated demand"}
            </span>{" "}
            <span>{trafficStatus?.message}</span>
          </div>
          {engine === "server" && (
            <button
              type="button"
              onClick={() => void refreshTrafficBanner()}
              className="rounded border border-stone-300 bg-white px-2.5 py-1 text-[11px] font-medium hover:bg-stone-50"
            >
              Refresh Feed
            </button>
          )}
          {engine==="server" && !!selectedLinkIds.length && <button disabled={check.startsWith("Checking")} className="border rounded bg-white px-3 py-1 font-semibold" onClick={checkNow}>Check TomTom now</button>}
          {check && <span role="status" className="w-full">{check}</span>}
        </div>

        <section id="workspace" className="mb-4 rounded-xl border border-stone-300 bg-white p-3.5 shadow-sm">
          <div className="flex flex-col gap-2 md:flex-row">
            <input
              type="text"
              aria-label="Natural language closure question"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              className="flex-1 rounded-lg border border-stone-300 px-3 py-2 text-sm focus:border-emerald-700 focus:outline-none"
              placeholder="Ask in plain English, e.g. 'Close northbound SG Highway between these two junctions next Monday 5:30 PM to 7:30 PM'"
            />
            <button
              type="button"
              disabled={planning || busy}
              onClick={() => void handleResolveQuestion()}
              className="rounded-lg border border-emerald-700 bg-emerald-50 px-4 py-2 text-xs font-semibold text-emerald-900 hover:bg-emerald-100 disabled:opacity-50"
            >
              {planning ? "Resolving…" : "Resolve Question (IST)"}
            </button>
          </div>
          {nlMessage && <p className="mt-2 text-xs font-medium text-emerald-900">{nlMessage}</p>}
          {nlAssumptions.length > 0 && (
            <ul className="mt-1.5 flex flex-wrap gap-2 text-[11px] text-stone-600">
              {nlAssumptions.map((a, i) => (
                <li key={i} className="rounded bg-stone-100 px-2 py-0.5">{a}</li>
              ))}
            </ul>
          )}

          {/* Candidate Disambiguation Picker */}
          {candidateStretches.length > 0 && (
            <div className="mt-3 rounded-lg border border-amber-300 bg-amber-50 p-3">
              <div className="text-xs font-semibold text-amber-950">
                Matching Road Stretches / Carriageways ({candidateStretches.length}) — pick one or click Start & End junctions on the map:
              </div>
              <div className="mt-2 grid gap-1.5 sm:grid-cols-2 lg:grid-cols-3">
                {candidateStretches.map((cand, idx) => (
                  <button
                    key={idx}
                    type="button"
                    onClick={() => chooseRoad(cand)}
                    className="rounded border border-amber-300 bg-white px-2.5 py-1.5 text-left text-xs hover:bg-amber-100"
                  >
                    <div className="font-semibold text-stone-900">{cand.label}</div>
                    <div className="text-[11px] text-stone-600">
                      {cand.length_km} km · {cand.segment_count} segs · {cand.valid_directions.join(", ")}
                    </div>
                  </button>
                ))}
              </div>
            </div>
          )}
        </section>

        {/* Main Split Workspace: Citywide Map (Left) + Inspector & Controls (Right) */}
        <div className="grid gap-4 lg:grid-cols-12">
          <div className="space-y-3 lg:col-span-8">
            {/* Search & Layer Controls */}
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-stone-300 bg-white p-2.5 shadow-sm">
              <form onSubmit={handleSearch} className="flex flex-1 gap-2 min-w-[240px]">
                <input
                  type="text"
                  aria-label="Search Ahmedabad roads, bridges, localities, hospitals"
                  value={searchText}
                  onChange={(e) => setSearchText(e.target.value)}
                  placeholder="Search road, bridge, locality or hospital (e.g. SG Highway, Subhash Bridge, Nikol, Civil Hospital)…"
                  className="flex-1 rounded-md border border-stone-300 px-2.5 py-1.5 text-xs focus:border-emerald-700 focus:outline-none"
                />
                <button type="submit" className="rounded-md bg-emerald-800 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-900">
                  Find
                </button>
              </form>
              <div className="flex flex-wrap items-center gap-3 text-[11px] text-stone-700">
                <label className="inline-flex items-center gap-1 cursor-pointer">
                  <input type="checkbox" checked={showBoundary} onChange={(e) => setShowBoundary(e.target.checked)} /> AMC Boundary
                </label>
                <label className="inline-flex items-center gap-1 cursor-pointer">
                  <input type="checkbox" checked={showBuffer} onChange={(e) => setShowBuffer(e.target.checked)} /> Routing Buffer
                </label>
                <label className="inline-flex items-center gap-1 cursor-pointer">
                  <input type="checkbox" checked={showPlaces} onChange={(e) => setShowPlaces(e.target.checked)} /> Labels & Hospitals
                </label>
                <label className="inline-flex items-center gap-1 cursor-pointer">
                  <input type="checkbox" checked={showProbeRoutes} onChange={(e) => setShowProbeRoutes(e.target.checked)} /> Compare routes
                </label>
              </div>
            </div>

            {searchResults && (
              <div className="rounded-xl border border-stone-300 bg-white p-3 text-xs shadow-sm">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-stone-800">
                    Search matches for &ldquo;{searchResults.query}&rdquo;
                  </span>
                  <button type="button" onClick={() => setSearchResults(null)} className="text-stone-500 hover:text-stone-900">
                    Dismiss
                  </button>
                </div>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {searchResults.roads.map((r, i) => (
                    <button
                      key={`r-${i}`}
                      type="button"
                      onClick={() => chooseRoad(r)}
                      className="rounded border border-emerald-200 bg-emerald-50 px-2 py-1 text-[11px] font-medium text-emerald-950 hover:bg-emerald-100"
                    >
                      Road: {r.label} ({r.length_km} km)
                    </button>
                  ))}
                  {searchResults.hospitals.map((h) => (
                    <button
                      key={h.id}
                      type="button"
                      onClick={() => {
                        setHospitalId(h.node_id);
                        setHighlight({ kind: "point", label: "Hospital: " + h.name, position: [h.x, h.y] });
                        setCandidateStretches([]);
                        setSearchResults(null);
                      }}
                      className="rounded border border-sky-200 bg-sky-50 px-2 py-1 text-[11px] font-medium text-sky-950 hover:bg-sky-100"
                    >
                      Hospital: {h.name}
                    </button>
                  ))}
                  {searchResults.places.map((p) => (
                    <button
                      key={p.osm_node}
                      type="button"
                      onClick={() => {
                        setHighlight({ kind: "point", label: "Place: " + p.name, position: [p.x, p.y] });
                        setCandidateStretches([]);
                        setSearchResults(null);
                      }}
                      className="rounded border border-stone-200 bg-stone-50 px-2 py-1 text-[11px] text-stone-800 hover:bg-stone-100"
                    >
                      Place: {p.name}
                    </button>
                  ))}
                  {searchResults.roads.length === 0 && searchResults.hospitals.length === 0 && searchResults.places.length === 0 && (
                    <span className="text-stone-500">No matches found. Try clicking the road directly on the map.</span>
                  )}
                </div>
              </div>
            )}

            {report?.exposure && (report.exposure.status!=="sampled" || !report.exposure.users_by_seed[0]) &&
              <div role="status" className="rounded-lg bg-amber-50 border border-amber-300 p-3 text-sm font-semibold text-amber-950">{report.exposure.message}</div>}
            {report && activeStrategy && curFrame && <div className="rounded-lg bg-emerald-950 text-white p-3 flex flex-wrap items-center gap-3 text-xs">
              <b>Simulated replay</b><span>{curFrame.active_vehicles} active · {curFrame.queued_total} queued</span>
              {report.strategies.map((s,i)=><button key={s.id} className={"rounded p-2 "+(activeStrategy.id===s.id?"bg-white text-emerald-950":"border")} onClick={()=>setActiveStrategyId(s.id)}>{["Open","Closure","Managed"][i]}</button>)}
              <button className="border rounded p-2" onClick={()=>{setPlaying(false);setFrameIx(0)}}>Restart</button>
            </div>}
            <div className="h-[520px] w-full">
              <CitywideMap
                city={city}
                selectedLinkIds={selectedLinkIds}
                candidateStretches={candidateStretches}
                stretchStartNodeId={stretchStartId}
                stretchEndNodeId={stretchEndId}
                odOriginId={odOriginId || null}
                odDestId={odDestId || null}
                selectedHospitalId={hospitalId || null}
                pickMode={pickMode}
                report={report}
                strategy={activeStrategy}
                frame={curFrame}
                showBoundary={showBoundary}
                showBuffer={showBuffer}
                showPlaces={showPlaces}
                showProbeRoutes={showProbeRoutes}
                focusCoords={focusCoords}
                highlight={highlight}
                onClearHighlight={() => setHighlight(null)}
                onSelectLink={handleSelectLink}
                onPickNode={(n) => void handlePickNode(n)}
              />
            </div>

            {/* Replay Timeline Controls */}
            {report && activeStrategy && curFrame && (
              <div className="rounded-xl border border-stone-300 bg-white p-3 shadow-sm">
                <div className="flex flex-wrap items-center gap-3">
                  <button
                    type="button"
                    onClick={() => {
                      if (!playing && frameIx >= frames.length - 1) setFrameIx(0);
                      setPlaying((p) => !p);
                    }}
                    className="rounded-md bg-emerald-800 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-900"
                  >
                    {playing ? "Pause" : "Play Replay"}
                  </button>
                  <div className="font-mono text-sm font-bold text-stone-900">
                    {formatIstTime(report.config.start_time_ist, curFrame.minute - report.config.warmup_min)} IST
                  </div>
                  <span
                    className={`rounded px-2 py-0.5 text-[10px] font-bold uppercase ${
                      curFrame.phase === "closure"
                        ? "bg-red-100 text-red-800"
                        : curFrame.phase === "warmup"
                        ? "bg-stone-200 text-stone-700"
                        : "bg-emerald-100 text-emerald-800"
                    }`}
                  >
                    {activeStrategy.id==="baseline" ? "Open road" : curFrame.phase === "closure" ? "Closure Active" : curFrame.phase === "warmup" ? "Pre-Closure Warm-Up" : "Post-Reopen Recovery"}
                  </span>
                  <input
                    type="range"
                    aria-label="Replay simulation time"
                    min={0}
                    max={Math.max(0, frames.length - 1)}
                    value={frameIx}
                    onChange={(e) => {
                      setPlaying(false);
                      setFrameIx(Number(e.target.value));
                    }}
                    className="flex-1 accent-emerald-700"
                  />
                  <button
                    type="button"
                    onClick={() => setSpeed((s) => (s === 1 ? 2 : s === 2 ? 4 : 1))}
                    className="rounded border border-stone-300 px-2 py-1 font-mono text-xs"
                  >
                    {speed}×
                  </button>
                </div>
                <div className="mt-2 flex flex-wrap gap-4 text-xs text-stone-600">
                  <span>Outstanding trips: <b className="font-mono text-stone-900">{curFrame.active_vehicles}</b></span>
                  <span>Queued: <b className="font-mono text-amber-800">{curFrame.queued_total}</b></span>
                  <span>Waiting transfers: <b className="font-mono text-red-700">{curFrame.spillback_held}</b></span>
                  <span>Waiting for a route: <b className="font-mono text-red-900">{curFrame.unreachable_held}</b></span>
                  <span>Closed links: <b className="font-mono">{curFrame.closed_links.length}</b></span>
                </div>
              </div>
            )}
          </div>

          {/* Right Rail: Road Inspector & Scenario Builder */}
          <div className="space-y-3 lg:col-span-4">
            {/* Road Inspector */}
            <div className="rounded-xl border border-stone-300 bg-white p-3.5 shadow-sm">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-bold text-stone-900">Selected Road Inspector</h2>
                {selectedLinks.length > 0 && (
                  <span className="rounded bg-emerald-100 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-900">
                    {selectedLinks.length} seg{selectedLinks.length > 1 ? "s" : ""} ·{" "}
                    {selectedLinks.reduce((s, l) => s + l.length_km, 0).toFixed(2)} km
                  </span>
                )}
              </div>

              {selectedLinks.length === 0 ? (
                <p className="mt-2 text-xs text-stone-500">
                  Click any road segment (named or unnamed) on the Ahmedabad map or search above to inspect its direction, OSM ID, endpoints, and connected junctions.
                </p>
              ) : (
                <div className="mt-2 space-y-2 text-xs">
                  <div className="font-semibold text-emerald-950">
                    {Array.from(new Set(selectedLinks.map((l) => l.name))).join(" → ")}
                    {selectedLinks[0].name_gu && <span className="ml-1 font-normal text-stone-500">({selectedLinks[0].name_gu})</span>}
                  </div>
                  <div className="grid grid-cols-2 gap-1.5 text-[11px] text-stone-600">
                    <div>Class: <b>{selectedLinks[0].highway}</b> ({selectedLinks[0].kind})</div>
                    <div>Layer: <b>{selectedLinks[0].layer}</b> · {selectedLinks[0].lanes} lane(s)</div>
                    <div>Speed: <b>{selectedLinks[0].speed_kph} km/h</b></div>
                    <div>Valid dirs: <b>{validDirections.join(", ")}</b></div>
                    <div className="col-span-2 truncate font-mono text-[10px] text-stone-500">
                      OSM ways: {selectedLinks[0].osm_way_ids.join(", ")}
                    </div>
                  </div>
                  {inspectedJunction && (
                    <div className="rounded bg-stone-50 p-2 text-[11px] text-stone-700">
                      <div className="font-semibold">
                        Junction {inspectedJunction.id} ({inspectedJunction.lat.toFixed(4)}, {inspectedJunction.lon.toFixed(4)})
                      </div>
                      <div className="text-stone-500">
                        Connected roads: {Array.from(new Set(connectedAtJunction.map((c) => c.name))).join(", ")}
                      </div>
                    </div>
                  )}
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    <button
                      type="button"
                      onClick={() => void selectFullCarriageway()}
                      className="rounded border border-stone-300 bg-stone-50 px-2 py-1 text-[11px] font-medium hover:bg-stone-100"
                    >
                      Select Carriageway
                    </button>
                    <button
                      type="button"
                      onClick={() => setPickMode(pickMode === "stretch_start" ? "select_road" : "stretch_start")}
                      className={`rounded border px-2 py-1 text-[11px] font-medium ${
                        pickMode.startsWith("stretch")
                          ? "border-emerald-700 bg-emerald-700 text-white"
                          : "border-stone-300 bg-stone-50 hover:bg-stone-100"
                      }`}
                    >
                      {pickMode.startsWith("stretch") ? "Cancel Stretch Pick" : "Pick Stretch A → B"}
                    </button>
                  </div>
                </div>
              )}
            </div>

            {/* Scenario Configuration Form */}
            <form onSubmit={(e) => void handleRunSimulation(e)} className="rounded-xl border border-stone-300 bg-white p-3.5 shadow-sm space-y-3">
              <h2 className="text-sm font-bold text-stone-900">Closure & Traffic Parameters (IST)</h2>

              <div className="grid grid-cols-2 gap-2.5 text-xs">
                <label className="col-span-2">
                  <span className="block text-[11px] font-medium text-stone-600">Closure Direction</span>
                  <select
                    value={direction}
                    onChange={(e) => setDirection(e.target.value)}
                    className="mt-1 w-full rounded-md border border-stone-300 bg-white px-2 py-1.5 text-xs"
                  >
                    {["both", "northbound", "southbound", "eastbound", "westbound"].map((d) => (
                      <option key={d} value={d}>
                        {d === "both" ? "Both directions (if permitted)" : d.charAt(0).toUpperCase() + d.slice(1)}
                        {selectedLinks.length > 0 && !validDirections.includes(d) ? " (not valid on selection)" : ""}
                      </option>
                    ))}
                  </select>
                </label>

                <label>
                  <span className="block text-[11px] font-medium text-stone-600">Closure Date (IST)</span>
                  <input
                    type="date"
                    value={closureDate}
                    onChange={(e) => setClosureDate(e.target.value)}
                    className="mt-1 w-full rounded-md border border-stone-300 px-2 py-1.5 text-xs"
                  />
                </label>
                <label>
                  <span className="block text-[11px] font-medium text-stone-600">Start Time (IST)</span>
                  <input
                    type="time"
                    value={startTimeIst}
                    onChange={(e) => setStartTimeIst(e.target.value)}
                    className="mt-1 w-full rounded-md border border-stone-300 px-2 py-1.5 text-xs"
                  />
                </label>

                <label>
                  <span className="block text-[11px] font-medium text-stone-600">Duration (min)</span>
                  <input
                    type="number"
                    min={15}
                    max={360}
                    step={15}
                    value={durationMin}
                    onChange={(e) => setDurationMin(Number(e.target.value))}
                    className="mt-1 w-full rounded-md border border-stone-300 px-2 py-1.5 text-xs"
                  />
                </label>
                <label>
                  <span className="block text-[11px] font-medium text-stone-600">Demand Scale (×)</span>
                  <input
                    type="number"
                    min={0.25}
                    max={2.5}
                    step={0.05}
                    disabled={!!counts.trim()} value={counts.trim()?1:demandScale}
                    onChange={(e) => setDemandScale(Number(e.target.value))}
                    className="mt-1 w-full rounded-md border border-stone-300 px-2 py-1.5 text-xs"
                  />
                </label>

                <label>
                  <span className="block text-[11px] font-medium text-stone-600">Rainfall (mm/h)</span>
                  <input
                    type="number"
                    min={0}
                    max={150}
                    step={5}
                    value={rainMmH}
                    onChange={(e) => setRainMmH(Number(e.target.value))}
                    className="mt-1 w-full rounded-md border border-stone-300 px-2 py-1.5 text-xs"
                  />
                </label>
                <label>
                  <span className="block text-[11px] font-medium text-stone-600">Traffic Source</span>
                  <select
                    value={trafficProvider}
                    onChange={(e) => {
                      setTrafficProvider(e.target.value);
                      void refreshTrafficBanner(e.target.value);
                    }}
                    className="mt-1 w-full rounded-md border border-stone-300 bg-white px-2 py-1.5 text-xs"
                  >
                    <option value="auto">Auto (Live if configured)</option>
                    <option value="modeled">Modeled IST Diurnal</option>
                    <option value="tomtom">TomTom Flow</option>
                    <option value="here">HERE Traffic v7</option>
                    
                  </select>
                </label>

                <label className="col-span-2">
                  <span className="block text-[11px] font-medium text-stone-600">Target Hospital (for access comparison)</span>
                  <select
                    value={hospitalId}
                    onChange={(e) => { setHighlight(null); setHospitalId(e.target.value); }}
                    className="mt-1 w-full rounded-md border border-stone-300 bg-white px-2 py-1.5 text-xs"
                  >
                    <option value="">Nearest reachable mapped hospital</option>
                    {city.hospitals.map((h) => (
                      <option key={h.id} value={h.node_id}>
                        {h.name}
                      </option>
                    ))}
                  </select>
                </label>

                <div className="col-span-2 flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setPickMode(pickMode === "od_origin" ? "select_road" : "od_origin")}
                    className={`rounded border px-2 py-1 text-[11px] ${
                      pickMode === "od_origin" ? "border-sky-700 bg-sky-700 text-white" : "border-stone-300 bg-stone-50"
                    }`}
                  >
                    Pick O-D Origin on Map
                  </button>
                  <button
                    type="button"
                    onClick={() => setPickMode(pickMode === "od_dest" ? "select_road" : "od_dest")}
                    className={`rounded border px-2 py-1 text-[11px] ${
                      pickMode === "od_dest" ? "border-orange-600 bg-orange-600 text-white" : "border-stone-300 bg-stone-50"
                    }`}
                  >
                    Pick O-D Dest on Map
                  </button>
                </div>

                <details className="col-span-2 border-t pt-3"><summary className="font-semibold text-emerald-900 cursor-pointer">Advanced settings · demand, repeat runs and diversions</summary>
                <div className="my-3 rounded-lg border border-stone-200 bg-stone-50 p-3 text-xs">
                  <label className="font-semibold" htmlFor="demand-csv">Optional trip counts (CSV)</label>
                  <p className="my-1">Paste aggregate departures by map node. Minute 0 begins 45 minutes before closure. Missing minutes mean zero departures. Use approved aggregate data only. Runs and exports include your inputs.</p>
                  <textarea id="demand-csv" maxLength={160000} rows={3} className="w-full rounded border p-2 font-mono" placeholder="minute,origin,destination,count" value={counts} onChange={e=>setCounts(e.target.value)} />
                  <p className="font-medium text-emerald-900">{counts.trim()?"Imported demand replaces synthetic traffic and background load. Scale fixed at 1×.":"Synthetic demand • varies by time of day"}</p>
                  <details className="py-2">
                    <summary className="cursor-pointer font-semibold">Local activity assumptions</summary>
                    <p className="my-1">Optional relative weights for mapped nodes. Home changes local access demand. Activity changes trips at modelled centres. Use 1 for unchanged, 0 to exclude, up to 4. Clear trip counts first. No individual addresses.</p>
                    <textarea aria-label="Local activity weights" maxLength={200000} rows={3} className="w-full rounded border p-2 font-mono" placeholder="node,home,activity" value={weights} onChange={e=>setWeights(e.target.value)} />
                  </details>
                  <p>Selected node IDs: {odOriginId || "pick origin"} → {odDestId || "pick destination"}</p>
                </div>
                <div className="grid grid-cols-2 gap-2 mt-2">
                <label>
                  <span className="block text-[11px] font-medium text-stone-600">Replications (Seeds)</span>
                  <input
                    type="number"
                    min={1}
                    max={16}
                    value={replications}
                    onChange={(e) => setReplications(Number(e.target.value))}
                    className="mt-1 w-full rounded-md border border-stone-300 px-2 py-1.5 text-xs"
                  />
                </label>
                <label>
                  <span className="block text-[11px] font-medium text-stone-600">Base Seed</span>
                  <input
                    type="number"
                    min={0}
                    max={2147483000}
                    value={seed}
                    onChange={(e) => setSeed(Number(e.target.value))}
                    className="mt-1 w-full rounded-md border border-stone-300 px-2 py-1.5 text-xs"
                  />
                </label>

                <label>
                  <span className="block text-[11px] font-medium text-stone-600">Drivers following guidance (0.75 = 75%)</span>
                  <input
                    type="number"
                    min={0}
                    max={1}
                    step={0.05}
                    value={managedCompliance}
                    onChange={(e) => setManagedCompliance(Number(e.target.value))}
                    className="mt-1 w-full rounded-md border border-stone-300 px-2 py-1.5 text-xs"
                  />
                </label>
                <label>
                  <span className="block text-[11px] font-medium text-stone-600">Capacity shift (0.15 = 15%)</span>
                  <input
                    type="number"
                    min={0}
                    max={0.3}
                    step={0.05}
                    value={managedSignalShift}
                    onChange={(e) => setManagedSignalShift(Number(e.target.value))}
                    className="mt-1 w-full rounded-md border border-stone-300 px-2 py-1.5 text-xs"
                  />
                </label>
                </div></details>
              </div>

              <div className="rounded bg-stone-50 p-2 text-[11px] text-stone-600">
                Horizon: <b>{formatIstTime(startTimeIst, -45)}</b> (45m warm-up) → <b>{startTimeIst}–{formatIstTime(startTimeIst, durationMin)}</b> closure →{" "}
                <b>{formatIstTime(startTimeIst, durationMin + 90)} IST</b> (90m recovery).
              </div>

              {runError && (
                <div role="alert" className="rounded-lg border border-red-300 bg-red-50 p-2.5 text-xs text-red-900">
                  {runError}
                </div>
              )}

              {busy && (
                <div className="rounded-lg border border-emerald-300 bg-emerald-50 p-2.5 text-xs text-emerald-950">
                  <div className="font-semibold">
                    {progress
                      ? `Simulating ${progress.completed}/${progress.total} (${progress.strategy}, seed ${progress.seed})`
                      : "Running dynamic citywide simulation…"}
                  </div>
                  {engine === "browser" && (
                    <button
                      type="button"
                      onClick={() => void cancelBrowserRun()}
                      className="mt-1 text-[11px] font-semibold underline"
                    >
                      Cancel browser run
                    </button>
                  )}
                </div>
              )}

              <button
                type="submit"
                disabled={busy}
                className="w-full rounded-lg bg-emerald-800 px-4 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-emerald-900 disabled:opacity-50"
              >
                {busy ? "Calculating…" : "Run Dynamic Comparison"}
              </button>
            </form>
          </div>
        </div>

        {/* Dynamic Comparison Results */}
        {report && (
          <ResultsPanel
            report={report}
            activeStrategyId={activeStrategyId}
            onSelectStrategy={setActiveStrategyId}
            onFocusCoords={(coords) => { setHighlight(null); setFocusCoords(coords); }}
          />
        )}

      </main>
      <footer className="mx-auto max-w-[1600px] border-t border-stone-300 px-4 py-4 text-[11px] text-stone-500 lg:px-8 flex flex-wrap items-center justify-between gap-2">
        <span><strong className="font-semibold text-emerald-950">CAUSALIS</strong> · Urban Decision Intelligence &amp; Traffic Simulation Platform</span>
        <span>Ahmedabad Municipal Corporation (AMC) Road Network · Engine {buildInfo.build_id ?? "causalis-ahmedabad-citywide-2.4.0"}</span>
      </footer>
    </div>
  );
}
