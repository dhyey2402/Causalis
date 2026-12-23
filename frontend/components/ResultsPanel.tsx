"use client";
import type { CitywideReport, StrategyReport } from "../lib/types";
import {duration} from "../lib/duration";
import { formatIstTime } from "../lib/city";

type Props = {
  report: CitywideReport;
  activeStrategyId: string;
  onSelectStrategy: (id: string) => void;
  onFocusCoords: (coords: [number, number]) => void;
};

function fmt(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return v.toFixed(digits);
}

function fmtDelta(v: number | null | undefined, digits = 1, unit = ""): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  const sign = v > 0 ? "+" : v < 0 ? "−" : "";
  return `${sign}${Math.abs(v).toFixed(digits)}${unit ? " " + unit : ""}`;
}

export default function ResultsPanel({ report, activeStrategyId, onSelectStrategy, onFocusCoords }: Props) {
  const coverage = report.exposure;
  const active: StrategyReport =
    report.strategies.find((s) => s.id === activeStrategyId) ?? report.strategies[1] ?? report.strategies[0];
  const base = report.strategies.find((s) => s.id === "baseline") ?? report.strategies[0];

  const closureStart = report.config.warmup_min;
  const closureEnd = report.config.warmup_min + report.config.duration_min;
  const horizon = closureEnd + report.config.recovery_min;

  // Build clean SVG queue curve across baseline, closure, managed_diversion
  const maxQ = Math.max(
    10,
    ...report.strategies.flatMap((s) => s.queue_series ?? [])
  );
  const w = 640;
  const h = 160;
  const padL = 42;
  const padB = 24;
  const padT = 12;
  const padR = 12;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const polylineFor = (series: number[]) =>
    series
      .map((q, t) => {
        const x = padL + (t / Math.max(1, series.length - 1)) * plotW;
        const y = padT + plotH - (q / maxQ) * plotH;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");

  const xClosure0 = padL + (closureStart / Math.max(1, horizon)) * plotW;
  const xClosure1 = padL + (closureEnd / Math.max(1, horizon)) * plotW;

  const strategyColor: Record<string, string> = {
    baseline: "#0f766e",
    closure: "#c2410c",
    managed_diversion: "#0284c7",
  };

  return (
    <section id="comparisons" className="mt-6 space-y-6">
      {/* Header & Cache Provenance */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-stone-300 bg-white p-4 shadow-sm">
        <div>
          <div className="flex items-center gap-2 text-xs font-mono uppercase tracking-wider text-emerald-800">
            <span>Run {report.id}</span>
            <span>·</span>
            <span className={report.cache_status === "exact_cache_hit" ? "text-amber-700" : "text-emerald-700"}>
              {report.cache_status === "exact_cache_hit" ? "Exact-match cache hit" : "Freshly computed"}
            </span>
          </div>
          <h2 className="mt-1 text-xl font-semibold text-stone-900">
            {report.resolved_selection.link_names.join(" · ")} ({report.resolved_selection.resolved_direction})
          </h2>
          <p className="text-xs text-stone-600">
            Window: {report.resolved_window.start_time_ist} to {report.resolved_window.end_time_ist} · Warm-up from{" "}
            {report.resolved_window.warmup_start_ist} · Recovery until {report.resolved_window.horizon_end_ist}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {report.strategies.map((s) => (
            <button
              key={s.id}
              type="button"
              onClick={() => onSelectStrategy(s.id)}
              className={`rounded-lg border px-3 py-2 text-left text-xs transition ${
                active.id === s.id
                  ? "border-emerald-700 bg-emerald-50 text-emerald-950 shadow-sm"
                  : "border-stone-200 bg-stone-50 text-stone-700 hover:bg-stone-100"
              }`}
            >
              <div className="font-semibold">{s.label}</div>
              <div className="text-[11px] opacity-80">
                Elapsed / start: {duration(s.metrics.elapsed_per_start_min?.mean)}
                {s.id !== "baseline" ? ` (${duration(s.paired.elapsed_per_start_min?.mean, true)})` : ""}
              </div>
            </button>
          ))}
        </div>
      </div>

      {coverage && <section aria-label="Baseline road use" className={"rounded-xl border p-4 text-sm "+(coverage.status==="sampled"?"border-teal-200 bg-white text-teal-950":"border-amber-300 bg-amber-50 text-amber-950")}>
        <div className="flex gap-3 items-baseline flex-wrap">
          <h3 className="font-semibold text-base">Baseline road use</h3>
          <b className="text-xl tabular-nums">{coverage.users_by_seed[0].toLocaleString("en-IN")}</b>
          <span>unique simulated trips in the closure window · first run</span>
        </div>
        <p>{coverage.message}</p>
        {report.config.activity_weights?.length && <p>Local weights applied at {coverage.activity_nodes.length} of {report.config.activity_weights.length} supplied nodes. These are scenario assumptions.</p>}
        <small>{coverage.dry_crossing_pairs.toLocaleString("en-IN")} candidate origin–destination pairs cross the selection on dry, open roads. {Number(report.subnetwork_audit.local_trip_pairs??0).toLocaleString("en-IN")} local pairs in the study.</small>
        <p className="mt-1">{coverage.guided_trials===0?"No eligible managed diversion. This trial uses ordinary closure routing.":`Diversion guidance available in ${coverage.guided_trials} of ${coverage.users_by_seed.length} runs. The trial uses the same demand as the open road.`}</p>
        <details className="mt-2"><summary className="cursor-pointer font-semibold">View counts by direction and run</summary>
          <p className="my-2">Unique trips per run · {coverage.users_by_seed.join(" / ")}. A trip can enter several segments. A → B follows the stored road geometry.</p>
          <div className="max-h-48 overflow-auto"><table className="text-left w-full text-xs"><thead><tr><th>Segment</th><th>Direction</th><th>Entries per run</th></tr></thead><tbody>
            {coverage.per_direction.map(row=><tr key={row.link_id+row.direction}><td>{row.link_id}</td><td>{row.direction==="a_to_b"?"A → B":"B → A"}</td><td>{row.entries_by_seed.join(" / ")}</td></tr>)}
          </tbody></table></div>
        </details></section>}
      <section className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-950">
        <b>{report.config.od_counts?.length?"Imported departures • unverified":"Synthetic demand"} · Simulated outcomes</b>
        <p className="mt-1">Elapsed time per start includes unfinished trips up to the cutoff. It is a lower bound on eventual mean journey time. Compare with completion rates.</p>
        <p className="mt-1">Matched journeys include only trips completed under all three plans ({fmt(base.metrics.common_completed?.mean,0)} per run). Results average {report.config.replications} run(s). Replay, route probes and recovery use the first run.</p>
        <p className="mt-1">Trips waiting for a route count toward elapsed time and are separate from road queues. Travel outside the modeled area uses free-flow estimates.</p>
        {report.strategies.some(s=>(s.metrics.completion_pct?.mean??0)<90) && <p className="mt-2 font-semibold text-amber-900">Fewer than 90% of trips finished in at least one plan. Interpret journey times with caution.</p>}
      </section>
      <div className="overflow-x-auto rounded-xl border border-stone-300 bg-white shadow-sm">
        <table className="w-full border-collapse text-left text-sm">
          <thead className="bg-stone-100 text-xs uppercase tracking-wide text-stone-600">
            <tr>
              <th className="p-3">Policy</th>
              <th className="p-3">Elapsed / start</th>
              <th className="p-3">Matched mean</th><th className="p-3">Completed / Started</th>
              <th className="p-3">Unfinished / Unreachable</th>
              <th className="p-3">Peak Queue (veh)</th>
              <th className="p-3">Queue Delay (veh-min)</th>
              <th className="p-3">Blocked transfers (link-min)</th>
              <th className="p-3">Recovery After Reopen</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-stone-200">
            {report.strategies.map((s) => {
              const isSelected = s.id === active.id;
              const isBase = s.id === "baseline";
              return (
                <tr
                  key={s.id}
                  onClick={() => onSelectStrategy(s.id)}
                  className={`cursor-pointer transition ${isSelected ? "bg-emerald-50/70" : "hover:bg-stone-50"}`}
                >
                  <td className="p-3 font-medium text-stone-900">
                    <div>{s.label}</div>
                    <div className="text-[11px] font-normal text-stone-500">{s.description}</div>
                  </td>
                  <td className="p-3 font-mono text-xs">
                    <div className="text-sm font-semibold">{duration(s.metrics.elapsed_per_start_min?.mean)}</div>
                    {!isBase && (
                      <div className="text-amber-800">{duration(s.paired.elapsed_per_start_min?.mean,true)} vs open</div>
                    )}
                    {(s.metrics.elapsed_per_start_min?.n ?? 0) > 1 && (
                      <div className="text-[10px] text-stone-500">
                        P10–P90: {duration(s.metrics.elapsed_per_start_min?.low)}–{duration(s.metrics.elapsed_per_start_min?.high)}
                      </div>
                    )}
                  </td>
                  <td className="p-3 font-mono text-xs">
                    {duration(s.metrics.common_mean_min?.mean)}
                    <div className="text-stone-500">Finished only: {duration(s.metrics.mean_trip_min?.mean)}</div>
                  </td>
                  <td className="p-3 font-mono text-xs">
                    <b>{fmt(s.metrics.completion_pct?.mean,1)}%</b><br/>
                    {fmt(s.metrics.completed_trips?.mean, 0)} / {fmt(s.metrics.started_trips?.mean, 0)}
                  </td>
                  <td className="p-3 font-mono text-xs">
                    <div>Peak waiting for route: {fmt(s.metrics.peak_held?.mean,0)}</div>
                    <div>{fmt(s.metrics.unfinished_trips?.mean, 0)} unfinished</div>
                    <div className={(s.metrics.unreachable_trips?.mean ?? 0) > 0 ? "font-semibold text-red-700" : "text-stone-500"}>
                      {fmt(s.metrics.unreachable_trips?.mean, 0)} unreachable
                    </div>
                  </td>
                  <td className="p-3 font-mono text-xs">
                    <div>{fmt(s.metrics.peak_queued?.mean, 0)}</div>
                    {!isBase && <div className="text-amber-800">{fmtDelta(s.paired.peak_queued?.mean, 0)}</div>}
                  </td>
                  <td className="p-3 font-mono text-xs">
                    <div>{fmt(s.metrics.total_queue_vehicle_minutes?.mean, 0)}</div>
                    {!isBase && <div className="text-amber-800">{fmtDelta(s.paired.total_queue_vehicle_minutes?.mean, 0)}</div>}
                  </td>
                  <td className="p-3 font-mono text-xs">
                    <div>{fmt(s.metrics.total_spillback_link_minutes?.mean, 0)}</div>
                  </td>
                  <td className="p-3 text-xs text-stone-700">
                    {s.recovery.recovered_within_horizon === true
                      ? `${s.recovery.recovery_minutes_after_reopen} min`
                      : s.recovery.recovered_within_horizon === false
                      ? "Beyond horizon"
                      : "—"}
                    <div className="text-[11px] text-stone-500">{s.recovery.note}</div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Queue Timeline + User O-D & Hospital Probe */}
      <div className="grid gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-stone-300 bg-white p-4 shadow-sm">
          <h3 className="text-sm font-semibold text-stone-900">Queue Formation & Recovery Over Time (IST)</h3>
          <p className="mt-0.5 text-xs text-stone-500">
            Shaded band shows active closure ({report.config.start_time_ist}–
            {formatIstTime(report.config.start_time_ist, report.config.duration_min)} IST).
          </p>
          <svg viewBox={`0 0 ${w} ${h}`} className="mt-3 w-full">
            <rect x={xClosure0} y={padT} width={Math.max(2, xClosure1 - xClosure0)} height={plotH} fill="#fee2e2" opacity="0.65" />
            <line x1={padL} y1={padT + plotH} x2={w - padR} y2={padT + plotH} stroke="#cbd5e1" />
            <line x1={padL} y1={padT} x2={padL} y2={padT + plotH} stroke="#cbd5e1" />
            <text x={padL - 4} y={padT + 8} textAnchor="end" fontSize="9" fill="#64748b">
              {Math.round(maxQ)}
            </text>
            <text x={padL - 4} y={padT + plotH} textAnchor="end" fontSize="9" fill="#64748b">
              0
            </text>
            <text x={padL} y={h - 6} fontSize="9" fill="#64748b">
              {formatIstTime(report.config.start_time_ist, -report.config.warmup_min)}
            </text>
            <text x={xClosure0} y={h - 6} textAnchor="middle" fontSize="9" fill="#991b1b">
              Close {report.config.start_time_ist}
            </text>
            <text x={xClosure1} y={h - 6} textAnchor="middle" fontSize="9" fill="#991b1b">
              Reopen {formatIstTime(report.config.start_time_ist, report.config.duration_min)}
            </text>
            <text x={w - padR} y={h - 6} textAnchor="end" fontSize="9" fill="#64748b">
              {formatIstTime(report.config.start_time_ist, report.config.duration_min + report.config.recovery_min)}
            </text>
            {report.strategies.map((s) => (
              <polyline
                key={s.id}
                fill="none"
                stroke={strategyColor[s.id] ?? "#475569"}
                strokeWidth={s.id === active.id ? 2.6 : 1.5}
                opacity={s.id === active.id ? 1 : 0.7}
                points={polylineFor(s.queue_series)}
              />
            ))}
          </svg>
          <div className="mt-2 flex flex-wrap gap-4 text-xs">
            {report.strategies.map((s) => (
              <span key={s.id} className="inline-flex items-center gap-1.5">
                <span className="inline-block h-2 w-3 rounded-sm" style={{ background: strategyColor[s.id] }} />
                {s.label}
              </span>
            ))}
          </div>
        </div>

        {/* Selected O-D & Hospital Journey */}
        <div className="rounded-xl border border-stone-300 bg-white p-4 shadow-sm">
          <h3 className="text-sm font-semibold text-stone-900">
            Selected O-D & Hospital Journey ({active.label})
          </h3>
          <p className="mt-0.5 text-xs text-stone-500">
            Origin: {report.od_endpoints?.origin?.name ?? "Selected"} → Destination:{" "}
            {report.od_endpoints?.destination?.name ?? "Selected"}
          </p>
          <div className="mt-3 grid grid-cols-3 gap-2 text-xs">
            {(["before_closure", "during_closure", "after_reopen"] as const).map((phase) => {
              const p = active.probes[phase];
              const od = p?.od;
              const hosp = p?.hospital;
              const label =
                phase === "before_closure"
                  ? "Before closure"
                  : phase === "during_closure"
                  ? "During closure"
                  : "After reopening";
              return (
                <div key={phase} className="rounded-lg border border-stone-200 bg-stone-50 p-2.5">
                  <div className="font-semibold text-stone-800">{label}</div>
                  <div className="mt-1.5 text-[11px] text-stone-500">Selected O-D trip</div>
                  {od?.reachable ? (
                    <div className="font-mono text-sm font-semibold text-stone-900">
                      {duration(od.travel_min)}
                      {active.id !== "baseline" && od.delta_min != null && (
                        <span className="ml-1 text-[11px] text-amber-800">({duration(od.delta_min,true)})</span>
                      )}
                    </div>
                  ) : (
                    <div className="font-semibold text-red-700">Unreachable</div>
                  )}
                  <div className="mt-2 text-[11px] text-stone-500">
                    Hospital ({hosp?.hospital_name ?? "Nearest mapped"})
                  </div>
                  {hosp?.reachable ? (
                    <div className="font-mono text-sm font-semibold text-sky-900">
                      {duration(hosp.travel_min)}
                      {active.id !== "baseline" && hosp.delta_min != null && (
                        <span className="ml-1 text-[11px] text-amber-800">({duration(hosp.delta_min,true)})</span>
                      )}
                    </div>
                  ) : (
                    <div className="font-semibold text-red-700">Unreachable</div>
                  )}
                </div>
              );
            })}
          </div>
          <p className="mt-3 text-[11px] text-stone-500">
            Hospital travel measures modeled road travel time along the directed graph; ambulance dispatch waiting, scene care, and clinical capacity are excluded unless configured separately.
          </p>
        </div>
      </div>

      {/* Top Alternative Roads & Affected Junctions */}
      <div className="grid gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-stone-300 bg-white p-4 shadow-sm">
          <h3 className="text-sm font-semibold text-stone-900">Roads Receiving Extra Diverted Traffic ({active.label})</h3>
          <p className="mt-0.5 text-xs text-stone-500">Click any row to locate the corridor on the map.</p>
          <div className="mt-2 max-h-60 overflow-y-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-stone-200 text-stone-500">
                <tr>
                  <th className="py-1.5">Road</th>
                  <th className="py-1.5">Class</th>
                  <th className="py-1.5">Open Flow</th>
                  <th className="py-1.5">Policy Flow</th>
                  <th className="py-1.5">Extra Flow</th>
                  <th className="py-1.5">Peak Q</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100">
                {active.top_diverted_roads.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-4 text-center text-stone-500">
                      No material extra diversion flow vs open-road baseline.
                    </td>
                  </tr>
                ) : (
                  active.top_diverted_roads.map((r) => (
                    <tr key={r.link_id} className="hover:bg-amber-50/50">
                      <td className="py-1.5 font-medium text-stone-900">{r.name}</td>
                      <td className="py-1.5 text-stone-500">{r.highway}</td>
                      <td className="py-1.5 font-mono">{r.baseline_flow}</td>
                      <td className="py-1.5 font-mono">{r.policy_flow}</td>
                      <td className="py-1.5 font-mono font-semibold text-amber-800">+{r.delta_flow}</td>
                      <td className="py-1.5 font-mono">{r.peak_queue}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="rounded-xl border border-stone-300 bg-white p-4 shadow-sm">
          <h3 className="text-sm font-semibold text-stone-900">Most Affected Junctions ({active.label})</h3>
          <p className="mt-0.5 text-xs text-stone-500">Click any junction to inspect and zoom on the map.</p>
          <div className="mt-2 max-h-60 overflow-y-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-stone-200 text-stone-500">
                <tr>
                  <th className="py-1.5">Junction</th>
                  <th className="py-1.5">Coordinates</th>
                  <th className="py-1.5">Queue Vehicle-Min</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100">
                {active.affected_junctions.length === 0 ? (
                  <tr>
                    <td colSpan={3} className="py-4 text-center text-stone-500">
                      No queued junction congestion recorded.
                    </td>
                  </tr>
                ) : (
                  active.affected_junctions.map((j) => (
                    <tr
                      key={j.node_id}
                      onClick={() => onFocusCoords([j.lon, j.lat])}
                      className="cursor-pointer hover:bg-emerald-50/60"
                    >
                      <td className="py-1.5 font-medium text-emerald-950 underline decoration-dotted">{j.name}</td>
                      <td className="py-1.5 font-mono text-stone-500">
                        {j.lat.toFixed(4)}, {j.lon.toFixed(4)}
                      </td>
                      <td className="py-1.5 font-mono font-semibold">{j.queue_vehicle_minutes}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {/* Audit & Provenance */}
      <details id="audit" className="rounded-xl border border-stone-300 bg-white p-4 shadow-sm">
        <summary className="cursor-pointer text-sm font-semibold text-stone-900">
          Model Assumptions, Subnetwork Boundary Audit & Traffic Data Provenance
        </summary>
        <div className="mt-3 grid gap-4 text-xs text-stone-700 md:grid-cols-2">
          <div>
            <h4 className="font-semibold text-stone-900">Traffic & Weather Evidence</h4>
            <ul className="mt-1 list-disc space-y-1 pl-4">
              <li>Classification: <b>{report.traffic_evidence.data_classification}</b> (provider: {report.traffic_evidence.provider})</li>
              <li>Summary: {report.traffic_evidence.message}</li>
              <li>Diurnal factor: {report.traffic_evidence.diurnal_factor}× ({report.traffic_evidence.diurnal_profile})</li>
              <li>Speed assumptions: {String(report.provenance.double_counting_guard ?? "")}</li>
            </ul>
          </div>
          <div>
            <h4 className="font-semibold text-stone-900">Subnetwork, Spillback & Managed Plan Rules</h4>
            <ul className="mt-1 list-disc space-y-1 pl-4">
              <li>Active subnetwork: {String(report.subnetwork_audit.subnetwork_nodes)} nodes, {String(report.subnetwork_audit.subnetwork_links)} links ({String(report.subnetwork_audit.detour_containment_pct)}% citywide detour containment)</li>
              <li>Boundary rule: {String(report.subnetwork_audit.boundary_rule)}</li>
              <li>Storage and transfers: {String(report.subnetwork_audit.spillback_rule)}</li>
              <li>Managed diversion: {String(report.subnetwork_audit.managed_diversion_rule)}</li>
            </ul>
          </div>
        </div>
      </details>
    </section>
  );
}
