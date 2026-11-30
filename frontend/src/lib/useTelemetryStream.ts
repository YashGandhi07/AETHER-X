"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError, STREAM_URL } from "./api";
import { metricValue } from "./format";
import type { LiveTelemetry, StreamStatus } from "./types";

/**
 * connecting    checking the backend / opening the stream
 * live          receiving readings
 * reconnecting  the connection dropped; the browser or this hook is retrying
 * offline       the backend is not reachable (retrying with backoff)
 * stopped       the backend's emergency stop is in effect (no automatic retry)
 * busy          every stream slot on the backend is taken (retrying with backoff)
 * paused        the user paused live updates (no stream open, so no sampling)
 */
export type StreamState = "connecting" | "live" | "reconnecting" | "offline" | "stopped" | "busy" | "paused";

export interface ChartPoint {
  time: number; // ms since epoch, from collected_at_utc
  cpu: number | null; // null = unavailable at that reading (a gap, never 0)
  memory: number | null;
}

export const MAX_POINTS = 180; // 6 minutes at the default 2 s interval
const RETRY_DELAYS_MS = [2_000, 5_000, 10_000, 30_000];

interface Options {
  /** Factory for tests; defaults to the browser's EventSource. */
  createEventSource?: (url: string) => EventSource;
  loadStatus?: (signal: AbortSignal) => Promise<StreamStatus>;
}

export function useTelemetryStream(options: Options = {}) {
  const { createEventSource = (url: string) => new EventSource(url), loadStatus = api.streamStatus } = options;
  const [state, setState] = useState<StreamState>("connecting");
  const [latest, setLatest] = useState<LiveTelemetry | null>(null);
  const [points, setPoints] = useState<ChartPoint[]>([]);
  const [status, setStatus] = useState<StreamStatus | null>(null);
  const [lastError, setLastError] = useState<string | null>(null);
  const [lastEventAt, setLastEventAt] = useState<number | null>(null);
  const [session, setSession] = useState(0); // bump to reconnect from scratch
  const [paused, setPaused] = useState(false);

  // Keep the factories stable for the effect without re-subscribing on every render.
  const factories = useRef({ createEventSource, loadStatus });
  useEffect(() => {
    factories.current = { createEventSource, loadStatus };
  });

  useEffect(() => {
    if (paused) return; // no stream while paused, so the backend can stop sampling
    let source: EventSource | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    let disposed = false;
    const controller = new AbortController();

    const scheduleRetry = (next: StreamState) => {
      setState(next);
      const delay = RETRY_DELAYS_MS[Math.min(failures, RETRY_DELAYS_MS.length - 1)] ?? 30_000;
      failures += 1;
      retryTimer = setTimeout(connect, delay);
    };

    const closeSource = () => {
      source?.close();
      source = null;
    };

    async function connect() {
      if (disposed) return;
      setState((s) => (s === "live" ? "reconnecting" : s === "offline" || s === "busy" ? s : "connecting"));
      // Ask before opening: EventSource cannot see why a stream was refused.
      let current: StreamStatus;
      try {
        current = await factories.current.loadStatus(controller.signal);
      } catch (error) {
        if (disposed) return;
        setLastError(error instanceof ApiError ? error.message : "The backend is not reachable.");
        scheduleRetry("offline");
        return;
      }
      if (disposed) return;
      setStatus(current);
      if (current.stopped) {
        setState("stopped"); // explicit: never retried automatically
        return;
      }
      if (current.subscribers >= current.max_subscribers) {
        scheduleRetry("busy");
        return;
      }

      source = factories.current.createEventSource(STREAM_URL);
      source.addEventListener("telemetry", (event) => {
        const reading = JSON.parse((event as MessageEvent<string>).data) as LiveTelemetry;
        failures = 0;
        setLastError(null);
        setState("live");
        setLatest(reading);
        setLastEventAt(Date.now());
        const point: ChartPoint = {
          time: Date.parse(reading.collected_at_utc),
          cpu: metricValue(reading.cpu.utilization),
          memory: metricValue(reading.memory.utilization),
        };
        setPoints((previous) => {
          // A reconnect replays the latest reading; keep each timestamp once.
          if (previous.at(-1)?.time === point.time) return previous;
          return [...previous, point].slice(-MAX_POINTS);
        });
      });
      source.addEventListener("telemetry_error", (event) => {
        const body = JSON.parse((event as MessageEvent<string>).data) as { message: string };
        setLastError(body.message);
      });
      source.addEventListener("end", (event) => {
        const { reason } = JSON.parse((event as MessageEvent<string>).data) as { reason: string };
        closeSource();
        if (reason === "emergency_stop") {
          setStatus((s) => (s ? { ...s, stopped: true } : s));
          setState("stopped");
        } else if (reason === "max_duration") {
          void connect(); // the server rotates long streams; reconnect at once
        } else {
          setLastError(reason === "shutdown" ? "The backend is shutting down." : `Stream ended (${reason}).`);
          scheduleRetry("offline");
        }
      });
      source.onerror = () => {
        if (!source) return;
        if (source.readyState === EventSource.CLOSED) {
          // Refused or failed for good (e.g. 503/429): find out why before retrying.
          closeSource();
          scheduleRetry("reconnecting");
        } else {
          setState("reconnecting"); // the browser retries after the server's retry: hint
        }
      };
    }

    void connect();
    return () => {
      // Unmount or pause: close the stream so the backend's sampler can stop.
      disposed = true;
      controller.abort();
      clearTimeout(retryTimer);
      closeSource();
    };
  }, [session, paused]);

  const pause = useCallback(() => setPaused(true), []);
  const resume = useCallback(() => {
    setState("connecting");
    setPaused(false);
  }, []);
  const retry = useCallback(() => {
    setState("connecting");
    setSession((n) => n + 1);
  }, []);

  return { state: paused ? ("paused" as const) : state, latest, points, status, lastError, lastEventAt, pause, resume, retry };
}
