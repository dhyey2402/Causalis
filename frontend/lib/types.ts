export type Point = [number, number];

export type CityNode = {
  id: string;
  osm_node: number;
  name: string;
  kind: string;
  lon: number;
  lat: number;
  x: number;
  y: number;
  in_amc: boolean;
  population_weight?: number;
};

export type CityLink = {
  id: string;
  a: string;
  b: string;
  name: string;
  name_gu?: string;
  ref?: string;
  highway: string;
  kind: string;
  direction: "both" | "a_to_b" | "b_to_a";
  lanes: number;
  layer: number;
  length_km: number;
  speed_kph: number;
  capacity_vpm: number;
  exposure?: number;
  in_amc: boolean;
  group_id?: string;
  aliases?: string[];
  points?: Point[];
  lonlat_points?: Point[];
  osm_way_ids: number[];
};

export type HospitalSite = {
  id: string;
  name: string;
  name_gu?: string;
  node_id: string;
  lon: number;
  lat: number;
  x: number;
  y: number;
};

export type PlaceLabel = {
  osm_node: number;
  name: string;
  name_gu?: string;
  place: string;
  lon: number;
  lat: number;
  x: number;
  y: number;
};

export type ZoneAnchor = {
  id: string;
  name: string;
  node_id: string;
  weight: number;
  in_amc: boolean;
};

export type TurnRestriction = {
  via_node: string;
  from_link: string;
  to_link: string;
  kind: string;
  osm_relation: number;
};

export type CityMap = {
  width: number;
  height: number;
  bbox_lon_lat: [number, number, number, number];
  amc_rings: Point[][];
  buffer_rings: Point[][];
  river_lines: Point[][];
  attribution: string;
};

export type CityData = {
  id: string;
  name: string;
  dataset_version: string;
  scope: string;
  nodes: CityNode[];
  links: CityLink[];
  turn_restrictions: TurnRestriction[];
  zones: ZoneAnchor[];
  hospitals: HospitalSite[];
  places: PlaceLabel[];
  map: CityMap;
  provenance: {
    map_source: string;
    map_date: string;
    license: string;
    city_sha256?: string;
    boundary?: Record<string, unknown>;
    build_audit?: Record<string, number | string | Record<string, number>>;
    [key: string]: unknown;
  };
};

export type RoadStretchCandidate = {
  label: string;
  link_indices: number[];
  link_ids: string[];
  length_km: number;
  segment_count: number;
  valid_directions: string[];
  is_one_way: boolean;
  centroid: [number, number];
};

export type SearchResponse = {
  query: string;
  roads: RoadStretchCandidate[];
  places: PlaceLabel[];
  hospitals: HospitalSite[];
};

export type CityConfig = {
  activity_weights?: [string,number,number][];
  od_counts?: [number,string,string,number][] | null;
  closed_link_ids: string[];
  from_node_id?: string | null;
  to_node_id?: string | null;
  road_name_hint?: string | null;
  direction: string;
  closure_date: string;
  start_time_ist: string;
  duration_min: number;
  warmup_min: number;
  recovery_min: number;
  rain_mm_h: number;
  demand_scale: number;
  seed: number;
  replications: number;
  od_origin_id?: string | null;
  od_dest_id?: string | null;
  hospital_id?: string | null;
  managed_compliance?: number;
  managed_signal_shift?: number;
  traffic_provider?: string;
  fast_preview?: boolean;
};

export type Interval = { mean: number | null; low: number | null; high: number | null; n: number };

export type ProbeResult = {
  reachable: boolean;
  travel_min: number | null;
  baseline_min?: number | null;
  delta_min?: number | null;
  length_km: number | null;
  points: Point[];
  link_ids: string[];
  hospital_name?: string;
  reason?: string;
};

export type ReplayFrame = {
  minute: number;
  phase: "warmup" | "closure" | "recovery";
  queued_total: number;
  spillback_held: number;
  unreachable_held: number;
  active_vehicles: number;
  closed_links: string[];
  link_state: Record<string, [number, number, number, number]>;
};

export type DivertedRoad = {
  link_id: string;
  name: string;
  highway: string;
  baseline_flow: number;
  policy_flow: number;
  delta_flow: number;
  peak_queue: number;
  spillback_mins: number;
};

export type AffectedJunction = {
  node_id: string;
  name: string;
  lon: number;
  lat: number;
  queue_vehicle_minutes: number;
};

export type StrategyReport = {
  id: "baseline" | "closure" | "managed_diversion";
  label: string;
  description: string;
  metrics: Record<string, Interval>;
  paired: Record<string, Interval>;
  recovery: {
    recovered_within_horizon: boolean | null;
    recovery_minutes_after_reopen: number | null;
    peak_excess_queue: number;
    note: string;
  };
  top_diverted_roads: DivertedRoad[];
  affected_junctions: AffectedJunction[];
  probes: Record<"before_closure" | "during_closure" | "after_reopen", {
    minute: number;
    od: ProbeResult;
    hospital: ProbeResult;
  }>;
  queue_series: number[];
  frames: ReplayFrame[];
  replicates: { seed: number; demand_hash: string; metrics: Record<string, number | null> }[];
};

export type TrafficSnapshot = {
  provider: string;
  data_classification: string;
  status: string;
  observation_time_ist?: string | null;
  age_seconds?: number | null;
  stale?: boolean;
  diurnal_factor?: number;
  diurnal_profile?: string;
  coverage?: {
    samples_queried?: number;
    matched_links_count?: number;
    matched_km?: number;
    network_km?: number;
    coverage_pct?: number;
    scope_note?: string;
  };
  message: string;
  fallback_reason?: string | null;
  weather?: Record<string, unknown>;
};

export type CitywideReport = {
  id: string;
  version: string;
  build_id: string;
  dataset_version: string;
  computed_at_ist: string;
  cache_status: string;
  question?: string | null;
  config: CityConfig;
  resolved_selection: {
    link_ids: string[];
    link_names: string[];
    closed_arcs: number[];
    resolved_direction: string;
    valid_directions: string[];
    is_one_way: boolean;
    length_km: number;
    start_junction: { id: string; lon: number; lat: number };
    end_junction: { id: string; lon: number; lat: number };
  };
  resolved_window: {
    closure_date: string;
    start_time_ist: string;
    end_time_ist: string;
    warmup_start_ist: string;
    horizon_end_ist: string;
  };
  od_endpoints?: {
    origin?: { id: string; name: string; lon: number; lat: number } | null;
    destination?: { id: string; name: string; lon: number; lat: number } | null;
  };
  traffic_evidence: TrafficSnapshot;
  exposure?: {
    status: "sampled" | "partial" | "none";
    dry_crossing_pairs: number;
    activity_nodes: string[];
    users_by_seed: number[];
    starts_by_seed: number[];
    per_direction: {link_id:string; direction:string; entries_by_seed:number[]}[];
    guided_trials: number;
    shifted_approaches_by_seed: number[];
    message: string;
  };
  subnetwork_audit: Record<string, unknown>;
  strategies: StrategyReport[];
  provenance: Record<string, unknown>;
};

export type HistoricalExample = {
  id: string;
  title: string;
  summary: string;
  documented_facts: {
    road_name: string;
    date_ist: string;
    initial_duration_reported: string;
    reported_timing: string;
    diversion_advisory: string[];
    sources: { publisher: string; title: string; date: string; url: string }[];
  };
  inferred_and_modeled_inputs: {
    inferred_start_time_ist: string;
    simulated_window_min: number;
    demand_and_speeds: string;
    validation_disclaimer: string;
  };
  default_config: {
    road_query: string;
    direction: string;
    closure_date: string;
    start_time_ist: string;
    duration_min: number;
    warmup_min: number;
    recovery_min: number;
    rain_mm_h: number;
    demand_scale: number;
    seed: number;
    replications: number;
  };
};

export type Progress = { completed: number; total: number; strategy: string; seed: number };
export type EngineMode = "server" | "browser";
