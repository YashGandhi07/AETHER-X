// TEST FIXTURES: synthetic API responses shaped like the backend's models.
// None of these values are measurements; strings carry TEST_FIXTURE so they
// can never be mistaken for real hardware data.

import type {
  BenchmarkExperiment,
  BenchmarkHistory,
  Health,
  LiveTelemetry,
  Metric,
  SavedTelemetry,
  StreamStatus,
  SystemInfo,
  TelemetryHistory,
} from "@/lib/types";

export const FIXTURE_DEVICE_ID = "0".repeat(32);
export const FIXTURE_EXPERIMENT_ID = "00000000-0000-4000-8000-000000000001";
const GIB = 1024 ** 3;

const metric = <U extends string>(value: number | null, unit: U, error: string | null = null): Metric<U> => ({
  value,
  unit,
  available: value !== null,
  error: value === null ? (error ?? "TEST_FIXTURE: not reported") : null,
});

export function liveReading(overrides: { at?: string; cpu?: number | null; memory?: number | null } = {}): LiveTelemetry {
  return {
    collected_at_utc: overrides.at ?? "2000-01-01T00:00:00.000000Z",
    device: { id: FIXTURE_DEVICE_ID, available: true, error: null },
    cpu: {
      utilization: metric(overrides.cpu === undefined ? 12.5 : overrides.cpu, "percent"),
      logical_count: metric(8, "count"),
      sample_window_s: 0.5,
    },
    memory: {
      total: metric(16 * GIB, "bytes"),
      available: metric(4 * GIB, "bytes"),
      utilization: metric(overrides.memory === undefined ? 75 : overrides.memory, "percent"),
    },
    uptime: metric(3600.25, "seconds"),
    freshness: { age_s: 0.001, stale_after_s: 4, stale: false },
  };
}

export const unavailableMetric = <U extends string>(unit: U, reason = "TEST_FIXTURE: sensor not supported") =>
  metric(null, unit, reason);

export function savedReading(id: number, at: string, cpu: number | null = 12.5): SavedTelemetry {
  const { freshness: _unused, ...reading } = liveReading({ at, cpu });
  void _unused;
  return { ...reading, id, recorded_at_utc: at };
}

export const streamStatus = (overrides: Partial<StreamStatus> = {}): StreamStatus => ({
  subscribers: 0,
  max_subscribers: 4,
  sampling: false,
  stopped: false,
  interval_s: 2,
  heartbeat_s: 15,
  max_duration_s: 3600,
  ...overrides,
});

export const health: Health = { status: "ok", service: "aether-x-api", version: "TEST_FIXTURE", engine_available: true };

export const systemInfo: SystemInfo = {
  collected_at_utc: "2000-01-01T00:00:00Z",
  host: {
    os_family: "TEST_FIXTURE_os",
    os_version: null,
    os_build: "TEST_FIXTURE_build",
    kernel_release: null,
    architecture: "TEST_FIXTURE_arch",
    process_translated: false,
    cpu_model: "TEST_FIXTURE CPU",
    logical_cpus: 8,
    physical_cpus: 8,
    core_types: [{ name: "TEST_FIXTURE_core", physical_cpus: 8 }],
    cache_line_bytes: null,
    memory_bytes: 16 * GIB,
  },
  engine_build: {
    compiler_id: "TEST_FIXTURE_compiler",
    compiler_version: "0.0.0",
    cxx_standard: "C++20",
    build_type: "Release",
    cmake_cxx_flags: null,
    assertions_enabled: false,
  },
};

const statistics = { count: 3, min: 1, max: 3, mean: 2, median: 2, stddev: 1, p95: 2.9 };

export const benchmarkHistory = (total = 1): BenchmarkHistory => ({
  items: [{
    experiment_id: FIXTURE_EXPERIMENT_ID,
    run_id: "00000000-0000-4000-8000-000000000002",
    workload: "row_sums_row_major",
    input_size: 1024 * 1024,
    thread_count: 1,
    timestamp_utc: "2000-01-01T00:00:00Z",
    measured_runs: 3,
    statistics,
  }],
  total,
  limit: 20,
  offset: 0,
  time_unit: "ms",
});

export const experiment: BenchmarkExperiment = {
  status: "succeeded",
  run_id: "00000000-0000-4000-8000-000000000002",
  generated_at_utc: "2000-01-01T00:00:01Z",
  time_unit: "ms",
  wall_time_s: 0.25,
  request: { workload: "row_sums_row_major", size: 1024, threads: 1, warmup_runs: 3, measured_runs: 3 },
  result: {
    experiment_id: FIXTURE_EXPERIMENT_ID,
    workload: "row_sums_row_major",
    input_size: 1024 * 1024,
    thread_count: 1,
    timestamp_utc: "2000-01-01T00:00:00Z",
    config: { warmup_runs: 3, measured_runs: 3, min_warmup_ms: 100, min_sample_ms: 1 },
    warmup_runs_executed: 5,
    iterations_per_sample: 4,
    statistics,
    samples_ms: [1, 2, 3],
  },
  host: systemInfo.host,
  engine_build: systemInfo.engine_build,
};

export const telemetryHistory = (items: SavedTelemetry[]): TelemetryHistory => ({
  items,
  total: items.length,
  limit: 100,
  offset: 0,
  device_id: null,
  since_utc: null,
  until_utc: null,
});
