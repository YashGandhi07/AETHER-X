import { API_V1 } from "./config";
import type {
  ActionDetail,
  ActionList,
  ActionState,
  ActionType,
  ApiErrorBody,
  BenchmarkComparison,
  BenchmarkExperiment,
  BenchmarkHistory,
  RegisteredDevice,
  Health,
  LiveTelemetry,
  Pairing,
  PairingCreated,
  Platform,
  Session,
  StreamStatus,
  SystemInfo,
  TelemetryHistory,
  TelemetryStop,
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

interface RequestOptions {
  signal?: AbortSignal;
  method?: "GET" | "POST";
  body?: unknown;
  /** Required by the backend on every state-changing request of a signed-in browser. */
  csrfToken?: string | null;
  idempotencyKey?: string;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { signal, method = "GET", body, csrfToken, idempotencyKey } = options;
  const timeout = AbortSignal.timeout(REQUEST_TIMEOUT_MS);
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (csrfToken) headers["X-CSRF-Token"] = csrfToken;
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
  let response: Response;
  try {
    response = await fetch(`${API_V1}${path}`, {
      method,
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      // The session cookie is HttpOnly and scoped to the API: scripts never see it.
      credentials: "include",
      cache: "no-store",
    });
  } catch (error) {
    if (signal?.aborted) throw error; // the caller cancelled; not a backend problem
    throw new ApiError(0, "backend_unreachable", "The NORTHFLINT backend is not reachable.");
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
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

const getJson = <T,>(path: string, signal?: AbortSignal) => request<T>(path, { signal });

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
  compareBenchmarks: (baseline: string, candidate: string, signal?: AbortSignal) =>
    getJson<BenchmarkComparison>(`/benchmarks/compare?${new URLSearchParams({ baseline, candidate })}`, signal),

  // ---------- owner session ----------
  session: (signal?: AbortSignal) => getJson<Session>("/auth/session", signal),
  login: (username: string, password: string) =>
    request<Session>("/auth/login", { method: "POST", body: { username, password } }),
  /** Exchanges the password for this session's CSRF token again (after a reload). */
  unlock: (password: string) => request<Session>("/auth/unlock", { method: "POST", body: { password } }),
  logout: () => request<void>("/auth/logout", { method: "POST" }),
  revokeAllSessions: (csrfToken: string) =>
    request<{ sessions_ended: number }>("/auth/sessions/revoke-all", { method: "POST", csrfToken }),

  // ---------- devices (signed in) ----------
  devices: (signal?: AbortSignal) => getJson<{ items: RegisteredDevice[] }>("/devices", signal),
  pairings: (signal?: AbortSignal) => getJson<{ items: Pairing[] }>("/devices/pairings", signal),
  createPairing: (csrfToken: string, name: string, platform: Platform) =>
    request<PairingCreated>("/devices/pairings", { method: "POST", csrfToken, body: { name, platform } }),
  approvePairing: (csrfToken: string, pairingId: string, confirmationCode: string) =>
    request<RegisteredDevice>(`/devices/pairings/${encodeURIComponent(pairingId)}/approve`, {
      method: "POST", csrfToken, body: { confirmation_code: confirmationCode },
    }),
  rejectPairing: (csrfToken: string, pairingId: string) =>
    request<Pairing>(`/devices/pairings/${encodeURIComponent(pairingId)}/reject`, { method: "POST", csrfToken }),
  revokeDevice: (csrfToken: string, deviceId: string) =>
    request<RegisteredDevice>(`/devices/${encodeURIComponent(deviceId)}/revoke`, { method: "POST", csrfToken }),

  // ---------- actions (signed in, read-only in the dashboard) ----------
  actions: (query: { state?: ActionState; limit: number; offset: number }, signal?: AbortSignal) => {
    const params = new URLSearchParams({ limit: String(query.limit), offset: String(query.offset) });
    if (query.state) params.set("state", query.state);
    return getJson<ActionList>(`/actions?${params}`, signal);
  },
  action: (actionId: string, signal?: AbortSignal) =>
    getJson<ActionDetail>(`/actions/${encodeURIComponent(actionId)}`, signal),
  actionTypes: (signal?: AbortSignal) => getJson<{ items: ActionType[] }>("/actions/types", signal),

  // ---------- emergency stop (signed in from a browser; curl works without) ----------
  stopTelemetry: (csrfToken: string) => request<TelemetryStop>("/telemetry/stop", { method: "POST", csrfToken }),
  resumeTelemetry: (csrfToken: string) =>
    request<TelemetryStop>("/telemetry/resume", { method: "POST", csrfToken }),
};

export const STREAM_URL = `${API_V1}/telemetry/stream`;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const isExperimentId = (value: string): boolean => UUID.test(value);
export const isUuid = isExperimentId;
