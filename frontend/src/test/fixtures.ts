// TEST FIXTURES: synthetic API responses shaped like the backend's models.
// None of these values are measurements; strings carry TEST_FIXTURE so they
// can never be mistaken for real hardware data.

import type {
  Action,
  BenchmarkComparison,
  BenchmarkExperiment,
  BenchmarkHistory,
  ComparedExperiment,
  Health,
  LiveTelemetry,
  Metric,
  Pairing,
  RegisteredDevice,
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

// ---------- accounts, devices and actions (TEST FIXTURES, synthetic) ----------

export const FIXTURE_DEVICE_UUID = "00000000-0000-4000-8000-0000000000d1";

export function registeredDevice(overrides: Partial<RegisteredDevice> = {}): RegisteredDevice {
  return {
    id: FIXTURE_DEVICE_UUID,
    name: "TEST_FIXTURE desktop",
    platform: "windows",
    registration: "paired",
    status: "online",
    connectivity: { status: "online", last_verified_contact_utc: "2000-01-01T00:00:30.000000Z", window_s: 90, stale_after_s: 600 },
    last_reported: {
      reported_at_utc: "2000-01-01T00:00:30.000000Z", agent_version: "0.0.0-fixture", uptime_s: 3600, monitoring: "active",
      interval_s: 30, cpu_utilization_percent: 12.5, memory_utilization_percent: 40,
      hardware: { os_family: "windows", os_version: "TEST_FIXTURE OS 1", architecture: "fixture64",
        cpu_model: "TEST_FIXTURE CPU", cpu_logical_count: 8, cpu_physical_count: 4, memory_total_bytes: 16 * 1024 ** 3 },
      capabilities: ["heartbeat", "telemetry.cpu", "telemetry.memory"],
    },
    created_at_utc: "2000-01-01T00:00:00.000000Z",
    paired_at_utc: "2000-01-01T00:00:10.000000Z",
    revoked_at_utc: null,
    revoked_reason: null,
    ...overrides,
  };
}

export function pairing(overrides: Partial<Pairing> = {}): Pairing {
  return {
    id: "00000000-0000-4000-8000-0000000000a1",
    name: "TEST_FIXTURE laptop",
    platform: "linux",
    state: "awaiting_device",
    created_at_utc: "2000-01-01T00:00:00.000000Z",
    code_expires_at_utc: "2000-01-01T00:10:00.000000Z",
    claimed_at_utc: null,
    approval_expires_at_utc: null,
    confirmation_attempts_left: 5,
    device_id: null,
    ...overrides,
  };
}

export function action(overrides: Partial<Action> = {}): Action {
  return {
    id: "00000000-0000-4000-8000-0000000000c1",
    device_id: FIXTURE_DEVICE_UUID,
    type: "monitoring.pause",
    payload: { duration_s: 300 },
    sensitive: true,
    state: "awaiting_approval",
    requested_by: "owner:fixture_owner",
    created_at_utc: "2000-01-01T00:01:00.000000Z",
    expires_at_utc: "2000-01-01T00:16:00.000000Z",
    decided_at_utc: null,
    decided_by: null,
    started_at_utc: null,
    run_deadline_at_utc: null,
    finished_at_utc: null,
    result: null,
    error_code: null,
    ...overrides,
  };
}

// TEST FIXTURES: two like-for-like experiments and one of a different size.
export const COMPARE_A = "00000000-0000-4000-8000-0000000000a1";
export const COMPARE_B = "00000000-0000-4000-8000-0000000000b2";
const COMPARE_C = "00000000-0000-4000-8000-0000000000c3";

export function comparableHistory(): BenchmarkHistory {
  const base = benchmarkHistory().items[0]!;
  return { ...benchmarkHistory(3), items: [
    { ...base, experiment_id: COMPARE_A }, { ...base, experiment_id: COMPARE_B },
    { ...base, experiment_id: COMPARE_C, input_size: 4 * 1024 * 1024 },
  ] };
}

function comparedExperiment(id: string, median: number): ComparedExperiment {
  return { experiment_id: id, run_id: "00000000-0000-4000-8000-000000000002", workload: "row_sums_row_major",
    input_size: 1024 * 1024, thread_count: 1, timestamp_utc: "2000-01-01T00:00:00Z", iterations_per_sample: 4,
    statistics: { count: 12, min: median - 0.01, max: median + 0.02, mean: median, median, stddev: 0.01, p95: median + 0.015 },
    coefficient_of_variation_percent: 2.5, samples_ms: [median], cpu_model: "TEST_FIXTURE CPU", build_type: "Release" };
}

export function benchmarkComparison(overrides: Partial<BenchmarkComparison> = {}): BenchmarkComparison {
  return {
    baseline: comparedExperiment(COMPARE_A, 0.5), candidate: comparedExperiment(COMPARE_B, 0.4), comparable: true, incompatibilities: [], differences: [],
    result: { median_difference_ms: -0.1, median_change_percent: -20, mean_difference_ms: -0.1, mean_change_percent: -20,
      speedup: 1.25, test: { method: "mann_whitney_exact", p_value: 0.0004, alpha: 0.05, probability_candidate_faster: 0.95 },
      verdict: "faster" },
    notes: ["TEST_FIXTURE note"], time_unit: "ms", ...overrides,
  };
}
