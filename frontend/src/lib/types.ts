// Response shapes of the NORTHFLINT FastAPI backend (backend/aether_api/models.py).
// Only fields the API actually returns are declared here.

export interface Metric<U extends string> {
  value: number | null;
  unit: U;
  available: boolean;
  /** Why the value is unavailable; null when available. */
  error: string | null;
}

export interface Device {
  id: string | null;
  available: boolean;
  error: string | null;
}

export interface TelemetryReading {
  collected_at_utc: string;
  device: Device;
  cpu: {
    utilization: Metric<"percent">;
    logical_count: Metric<"count">;
    sample_window_s: number;
  };
  memory: {
    total: Metric<"bytes">;
    available: Metric<"bytes">;
    utilization: Metric<"percent">;
  };
  uptime: Metric<"seconds">;
}

export interface Freshness {
  age_s: number;
  stale_after_s: number;
  stale: boolean;
}

export interface LiveTelemetry extends TelemetryReading {
  freshness: Freshness;
}

export interface SavedTelemetry extends TelemetryReading {
  id: number;
  recorded_at_utc: string;
}

export interface TelemetryHistory {
  items: SavedTelemetry[];
  total: number;
  limit: number;
  offset: number;
  device_id: string | null;
  since_utc: string | null;
  until_utc: string | null;
}

export interface StreamStatus {
  subscribers: number;
  max_subscribers: number;
  sampling: boolean;
  stopped: boolean;
  interval_s: number;
  heartbeat_s: number;
  max_duration_s: number;
}

export interface Health {
  status: "ok" | "degraded";
  service: string;
  version: string;
  engine_available: boolean;
}

export interface CoreType {
  name: string;
  physical_cpus: number | null;
}

export interface Host {
  os_family: string;
  os_version: string | null;
  os_build: string | null;
  kernel_release: string | null;
  architecture: string;
  process_translated: boolean | null;
  cpu_model: string | null;
  logical_cpus: number | null;
  physical_cpus: number | null;
  core_types: CoreType[];
  cache_line_bytes: number | null;
  memory_bytes: number | null;
}

export interface EngineBuild {
  compiler_id: string;
  compiler_version: string;
  cxx_standard: string;
  build_type: string;
  cmake_cxx_flags: string | null;
  assertions_enabled: boolean;
}

export interface SystemInfo {
  collected_at_utc: string;
  host: Host;
  engine_build: EngineBuild;
}

export interface Statistics {
  count: number;
  min: number;
  max: number;
  mean: number;
  median: number;
  stddev: number | null;
  p95: number;
}

export interface BenchmarkHistoryItem {
  experiment_id: string;
  run_id: string;
  workload: string;
  input_size: number;
  thread_count: number;
  timestamp_utc: string;
  measured_runs: number;
  statistics: Statistics;
}

export interface BenchmarkHistory {
  items: BenchmarkHistoryItem[];
  total: number;
  limit: number;
  offset: number;
  time_unit: "ms";
}

export interface ComparedExperiment {
  experiment_id: string;
  run_id: string;
  workload: string;
  input_size: number;
  thread_count: number;
  timestamp_utc: string;
  iterations_per_sample: number;
  statistics: Statistics;
  coefficient_of_variation_percent: number | null;
  samples_ms: number[];
  cpu_model: string | null;
  build_type: string;
}

export type ComparisonVerdict = "faster" | "slower" | "no_significant_difference" | "insufficient_samples";

/** GET /benchmarks/compare. `result` is null when the two experiments cannot be compared. */
export interface BenchmarkComparison {
  baseline: ComparedExperiment;
  candidate: ComparedExperiment;
  comparable: boolean;
  incompatibilities: string[];
  differences: { category: "configuration" | "environment" | "engine_build"; field: string;
    baseline: string | null; candidate: string | null }[];
  result: {
    median_difference_ms: number;
    median_change_percent: number | null;
    mean_difference_ms: number;
    mean_change_percent: number | null;
    /** Baseline median / candidate median: above 1 means the candidate is faster. */
    speedup: number | null;
    test: { method: "mann_whitney_exact" | "mann_whitney_normal"; p_value: number; alpha: number;
      probability_candidate_faster: number } | null;
    verdict: ComparisonVerdict;
  } | null;
  notes: string[];
  time_unit: "ms";
}

export interface BenchmarkExperiment {
  status: "succeeded";
  run_id: string;
  generated_at_utc: string;
  time_unit: "ms";
  wall_time_s: number;
  request: {
    workload: string;
    size: number;
    threads: number;
    warmup_runs: number;
    measured_runs: number;
  };
  result: {
    experiment_id: string;
    workload: string;
    input_size: number;
    thread_count: number;
    timestamp_utc: string;
    config: { warmup_runs: number; measured_runs: number; min_warmup_ms: number; min_sample_ms: number };
    warmup_runs_executed: number;
    iterations_per_sample: number;
    statistics: Statistics;
    samples_ms: number[];
  };
  host: Host;
  engine_build: EngineBuild;
}

export interface ApiErrorBody {
  error: { code: string; message: string; request_id?: string };
}

// ---------- accounts, devices and actions (backend/aether_api/account_models.py) ----------

export interface Session {
  owner_initialized: boolean;
  authenticated: boolean;
  username: string | null;
  expires_at_utc: string | null;
  absolute_expires_at_utc: string | null;
  csrf_token: string | null;
}

export type Platform = "macos" | "windows" | "linux";

export interface Pairing {
  id: string;
  name: string;
  platform: Platform;
  state: "awaiting_device" | "awaiting_approval" | "approved" | "rejected" | "expired" | "cancelled";
  created_at_utc: string;
  code_expires_at_utc: string;
  claimed_at_utc: string | null;
  approval_expires_at_utc: string | null;
  confirmation_attempts_left: number;
  device_id: string | null;
}

export interface PairingCreated {
  pairing: Pairing;
  pairing_code: string;
}

/** Hardware facts read by the device's agent. A missing field means the agent could not read it. */
export interface HardwareReport {
  os_family: Platform;
  os_version: string;
  architecture: string;
  cpu_model?: string | null;
  cpu_logical_count?: number | null;
  cpu_physical_count?: number | null;
  memory_total_bytes?: number | null;
}

/** One NVIDIA GPU as its driver reported it; readings the driver did not give are absent. */
export interface GpuReport {
  vendor: "nvidia";
  name: string;
  memory_total_bytes?: number | null;
  memory_free_bytes?: number | null;
  utilization_percent?: number | null;
  temperature_c?: number | null;
  power_draw_w?: number | null;
}

export interface RegisteredDevice {
  id: string;
  name: string;
  platform: Platform;
  registration: "pending" | "paired" | "revoked";
  /** Derived from authenticated contact; offline never means "powered off". */
  status: "pending" | "online" | "stale" | "offline" | "revoked";
  connectivity: {
    status: "online" | "stale" | "offline" | "not_applicable";
    reason?: "agent_stopped" | "no_recent_contact" | "never_connected" | null;
    last_verified_contact_utc: string | null;
    agent_stopped_at_utc?: string | null;
    window_s: number;
    stale_after_s: number;
  };
  /** What the device last said about itself: reported, not verified. */
  last_reported: {
    reported_at_utc: string;
    agent_version?: string | null;
    uptime_s?: number | null;
    monitoring?: "active" | "paused" | null;
    interval_s?: number | null;
    cpu_utilization_percent?: number | null;
    memory_utilization_percent?: number | null;
    hardware?: HardwareReport | null;
    gpus?: GpuReport[] | null;
    capabilities?: string[] | null;
  } | null;
  created_at_utc: string;
  paired_at_utc: string | null;
  revoked_at_utc: string | null;
  revoked_reason: string | null;
}

export type ActionState =
  | "requested" | "awaiting_approval" | "approved" | "rejected" | "running"
  | "succeeded" | "failed" | "cancelled" | "expired";

export interface Action {
  id: string;
  device_id: string;
  type: string;
  payload: Record<string, unknown>;
  sensitive: boolean;
  state: ActionState;
  requested_by: string;
  created_at_utc: string;
  expires_at_utc: string;
  decided_at_utc: string | null;
  decided_by: string | null;
  started_at_utc: string | null;
  run_deadline_at_utc: string | null;
  finished_at_utc: string | null;
  result: Record<string, unknown> | null;
  error_code: string | null;
}

export interface ActionList {
  items: Action[];
  total: number;
  limit: number;
  offset: number;
}

export interface AuditEvent {
  id: number;
  occurred_at_utc: string;
  actor: string;
  event: string;
  outcome: "success" | "denied" | "failure";
  details: Record<string, unknown>;
}

export interface ActionDetail {
  action: Action;
  audit: AuditEvent[];
}

export interface ActionType {
  type: string;
  title: string;
  description: string;
  available: boolean;
  sensitive: boolean | null;
}

export interface TelemetryStop {
  stopped: boolean;
  streams_ended: number;
  recording_interrupted: boolean;
}
