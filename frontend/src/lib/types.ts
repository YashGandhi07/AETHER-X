// Response shapes of the AETHER X FastAPI backend (backend/aether_api/models.py).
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
