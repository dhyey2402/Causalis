import type {
  CityConfig,
  CityData,
  CitywideReport,
  EngineMode,
  HistoricalExample,
  Progress,
  SearchResponse,
  TrafficSnapshot,
} from "./types";

export async function detectRuntime(): Promise<{ mode: EngineMode; build_id?: string; dataset_version?: string; traffic_provider?: string }> {
  try {
    const r = await fetch("./api/health", { signal: AbortSignal.timeout(4000) });
    if (!r.ok || !r.headers.get("content-type")?.includes("application/json")) return { mode: "browser" };
    const h = await r.json();
    if (h.status === "ok") return { mode: "server", build_id: h.build_id, dataset_version: h.dataset_version, traffic_provider: h.traffic_provider };
    return { mode: "browser" };
  } catch {
    return { mode: "browser" };
  }
}

export async function loadCityData(): Promise<CityData> {
  // Prefer FastAPI endpoint if running, else static ./data/city.json, else gzipped ./data/city.json.gz
  for (const path of ["./api/city", "./data/city.json"]) {
    try {
      const r = await fetch(path);
      if (r.ok && r.headers.get("content-type")?.includes("json")) {
        return (await r.json()) as CityData;
      }
    } catch {
      // try next
    }
  }
  const gzResp = await fetch("./data/city.json.gz");
  if (gzResp.ok && typeof DecompressionStream !== "undefined" && gzResp.body) {
    const ds = new DecompressionStream("gzip");
    const text = await new Response(gzResp.body.pipeThrough(ds)).text();
    return JSON.parse(text) as CityData;
  }
  throw new Error(
    "Unable to load Ahmedabad citywide graph (./data/city.json). If opening locally from disk, run 'py launch.py' or double-click Start_Pilot.bat instead of opening index.html via file://."
  );
}

export async function loadHistoricalExamples(): Promise<HistoricalExample[]> {
  for (const path of ["./api/examples", "./data/ahmedabad/historical_examples.json"]) {
    try {
      const r = await fetch(path);
      if (r.ok && r.headers.get("content-type")?.includes("json")) {
        const j = await r.json();
        return j.examples ?? [];
      }
    } catch {
      // continue
    }
  }
  return [];
}

export async function fetchTrafficStatus(engine: EngineMode, params?: { date_ist?: string; time_ist?: string; provider?: string; link_ids?: string[] }): Promise<{ traffic: TrafficSnapshot; weather?: Record<string, unknown> }> {
  if (engine === "server") {
    try {
      const q = new URLSearchParams();
      if (params?.date_ist) q.set("date_ist", params.date_ist);
      if (params?.time_ist) q.set("time_ist", params.time_ist);
      if (params?.provider && params.provider !== "auto") q.set("provider", params.provider);
      if (params?.link_ids?.length) q.set("link_ids", params.link_ids.slice(0, 4).join(","));
      const r = await fetch("./api/traffic/status?" + q.toString(), { signal: AbortSignal.timeout(65000) });
      if (r.ok) return await r.json();
    } catch {
      // fallback below
    }
  }
  return {
    traffic: {
      provider: "modeled",
      data_classification: "modeled_only",
      status: "unavailable",
      message: engine === "browser"
        ? "Browser-only WebAssembly mode active — live traffic API keys require the Python FastAPI backend. Using clearly labeled modeled IST diurnal profile."
        : "Live traffic feed unavailable — using clearly labeled modeled IST diurnal profile.",
    },
  };
}

async function runtimeWorker() {
  const url = new URL("runtime/client.js", window.location.href).href;
  return await import(/* webpackIgnore: true */ url);
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let payload: any;
  try {
    payload = await res.json();
  } catch {
    throw new Error(`Simulation server returned HTTP ${res.status}.`);
  }
  if (!res.ok) {
    const detail = payload?.detail;
    if (typeof detail === "string") throw new Error(detail);
    if (detail?.message) {
      const extra = Array.isArray(detail.valid_directions) ? ` Valid directions: ${detail.valid_directions.join(", ")}.` : "";
      throw new Error(detail.message + extra);
    }
    throw new Error(`Simulation request rejected (HTTP ${res.status}).`);
  }
  return payload as T;
}

export async function searchRemote(query: string): Promise<SearchResponse> {
  return await (await fetch("./api/search?q=" + encodeURIComponent(query))).json();
}

export async function previewStretch(engine: EngineMode, fromNodeId: string, toNodeId: string, roadNameHint?: string) {
  if (engine === "server") {
    return postJson<{ link_ids: string[]; link_names: string[]; length_km: number; segment_count: number; valid_directions: string[]; is_one_way: boolean }>(
      "./api/stretch-preview",
      { from_node_id: fromNodeId, to_node_id: toNodeId, road_name_hint: roadNameHint ?? null }
    );
  }
  throw new Error("Junction-to-junction stretch resolution requires the FastAPI backend or selecting candidate stretches via search.");
}

export async function interpretQuestion(engine: EngineMode, question: string, selectionContext?: Record<string, unknown>) {
  if (engine === "server") {
    return postJson<any>("./api/plan", { question, selection_context: selectionContext ?? null });
  }
  const rt = await runtimeWorker();
  return rt.browserPlan(question, selectionContext);
}

export async function executeSimulation(
  engine: EngineMode,
  config: CityConfig,
  question: string | null,
  onProgress: (p: Progress) => void
): Promise<CitywideReport> {
  if (engine === "server") {
    return postJson<CitywideReport>("./api/runs", { config, question: question || null });
  }
  const rt = await runtimeWorker();
  return rt.browserRun(config, onProgress, question);
}

export async function cancelBrowserRun() {
  const rt = await runtimeWorker();
  rt.cancelBrowserRun?.();
}

export function downloadExportJson(report: CitywideReport) {
  const blob = new Blob([JSON.stringify(report, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `causalis-ahmedabad-${report.id}.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
