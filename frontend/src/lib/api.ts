import { API_V1 } from "./config";
import type {
  ApiErrorBody,
  BenchmarkExperiment,
  BenchmarkHistory,
  Health,
  LiveTelemetry,
  StreamStatus,
  SystemInfo,
  TelemetryHistory,
} from "./types";

/** A failed request. `status` 0 means the backend could not be reached at all. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }

  get unreachable(): boolean {
    return this.status === 0;
  }
}

const REQUEST_TIMEOUT_MS = 15_000;

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const timeout = AbortSignal.timeout(REQUEST_TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetch(`${API_V1}${path}`, {
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
  } catch (error) {
    if (signal?.aborted) throw error; // the caller cancelled; not a backend problem
    throw new ApiError(0, "backend_unreachable", "The AETHER X backend is not reachable.");
  }
  if (!response.ok) {
    let body: ApiErrorBody | undefined;
    try {
      body = (await response.json()) as ApiErrorBody;
    } catch {
      body = undefined;
    }
    throw new ApiError(
      response.status,
      body?.error?.code ?? "http_error",
      body?.error?.message ?? `Request failed with HTTP ${response.status}.`,
    );
  }
  return (await response.json()) as T;
}

export interface HistoryQuery {
  limit: number;
  offset: number;
  since?: string;
  deviceId?: string;
}

export const api = {
  health: (signal?: AbortSignal) => getJson<Health>("/health", signal),
  system: (signal?: AbortSignal) => getJson<SystemInfo>("/system", signal),
  currentTelemetry: (signal?: AbortSignal) => getJson<LiveTelemetry>("/telemetry/current", signal),
  streamStatus: (signal?: AbortSignal) => getJson<StreamStatus>("/telemetry/stream/status", signal),
  telemetryHistory: (query: HistoryQuery, signal?: AbortSignal) => {
    const params = new URLSearchParams({ limit: String(query.limit), offset: String(query.offset) });
    if (query.since) params.set("since", query.since);
    if (query.deviceId) params.set("device_id", query.deviceId);
    return getJson<TelemetryHistory>(`/telemetry/history?${params}`, signal);
  },
  benchmarks: (limit: number, offset: number, signal?: AbortSignal) =>
    getJson<BenchmarkHistory>(`/benchmarks?limit=${limit}&offset=${offset}`, signal),
  benchmark: (experimentId: string, signal?: AbortSignal) =>
    getJson<BenchmarkExperiment>(`/benchmarks/${encodeURIComponent(experimentId)}`, signal),
};

export const STREAM_URL = `${API_V1}/telemetry/stream`;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const isExperimentId = (value: string): boolean => UUID.test(value);
