"use client";

import Link from "next/link";
import { useState } from "react";

import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatBytes, formatDuration, formatInteger, formatPercent, formatTime, formatUtc } from "@/lib/format";
import { useNow } from "@/lib/useNow";
import { useTelemetryStream, type ChartPoint, type StreamState } from "@/lib/useTelemetryStream";

import { LineChart } from "./LineChart";
import { MetricCard } from "./MetricCard";
import { StreamIndicator } from "./StreamIndicator";
import { UnlockChanges } from "./UnlockChanges";
import { Badge, BACKEND_START_COMMAND, EmptyState, PageHeader } from "./ui";

// Resuming from a terminal needs the local operator token; stopping does not.
const RESUME_COMMAND =
  'curl -X POST http://127.0.0.1:8000/api/v1/telemetry/resume -H "X-AETHER-Local-Token: $(cat ~/.aether-x/local-api-token)"';

function StatusMessage({ state, interval, error, signedIn }: {
  state: StreamState; interval: number | null; error: string | null; signedIn: boolean;
}) {
  switch (state) {
    case "connecting":
      return <p className="muted">Connecting to the live telemetry stream…</p>;
    case "live":
      return (
        <p className="muted">
          Receiving a reading every {interval ?? "–"} s from <code>/api/v1/telemetry/stream</code>. Readings are
          shown, not saved.
        </p>
      );
    case "reconnecting":
      return <p className="muted">The connection dropped. Reconnecting automatically…</p>;
    case "offline":
      return (
        <div className="muted">
          <p>{error ?? "The backend is not reachable."} Retrying automatically. To start it:</p>
          <pre className="mono" style={{ whiteSpace: "pre-wrap", margin: "8px 0 0" }}>{BACKEND_START_COMMAND}</pre>
        </div>
      );
    case "stopped":
      if (signedIn) {
        return (
          <p className="muted">
            The backend&apos;s emergency stop is in effect, so no readings are taken. It is never lifted
            automatically; resume monitoring when you are ready.
          </p>
        );
      }
      return (
        <div className="muted">
          <p>
            The backend&apos;s emergency stop is in effect, so no readings are taken. It is not lifted
            automatically. Resume it from a terminal on this Mac, then check again:
          </p>
          <pre className="mono" style={{ whiteSpace: "pre-wrap", margin: "8px 0 0" }}>{RESUME_COMMAND}</pre>
        </div>
      );
    case "busy":
      return <p className="muted">Every live stream slot on the backend is in use. Close another tab; retrying.</p>;
    case "paused":
      return <p className="muted">Live updates are paused. No stream is open, so the backend is not sampling for this page.</p>;
  }
}

/**
 * Emergency stop and resume for the signed-in owner. Stopping is one click on
 * purpose (it only stops sampling); resuming is never automatic.
 */
function MonitoringControls({ stopped, onChanged }: { stopped: boolean; onChanged: () => void }) {
  const { session, expire } = useAuth();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!session) return null;
  if (!session.csrf_token) return <UnlockChanges what={stopped ? "resume monitoring" : "use the emergency stop"} />;
  const csrf = session.csrf_token;

  async function run(task: (token: string) => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await task(csrf);
      onChanged();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) expire();
      setError(err instanceof ApiError ? err.message : "The request failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="row">
      {stopped ? (
        <button type="button" className="button button-primary" disabled={busy} onClick={() => void run(api.resumeTelemetry)}>
          Resume monitoring
        </button>
      ) : (
        <button type="button" className="button button-danger" disabled={busy} onClick={() => void run(api.stopTelemetry)}>
          Emergency stop
        </button>
      )}
      {error && <span role="alert" className="form-error">{error}</span>}
    </span>
  );
}

export function LiveDashboard() {
  const { session } = useAuth();
  const stream = useTelemetryStream();
  const now = useNow();
  const { latest, points, state, status } = stream;
  const interval = status?.interval_s ?? null;
  // Stale if nothing arrived for two intervals (plus a second of slack) while we think we are live.
  const silentFor = stream.lastEventAt === null ? null : (now - stream.lastEventAt) / 1000;
  const stale = state === "live" && interval !== null && silentFor !== null && silentFor > interval * 2 + 1;

  const cpu = latest?.cpu.utilization ?? null;
  const memory = latest?.memory.utilization ?? null;
  const total = latest?.memory.total;

  return (
    <>
      <PageHeader
        title="Dashboard"
        description="This machine's CPU and memory, live from the local NORTHFLINT backend."
        actions={
          <>
            <StreamIndicator state={state} />
            {state === "paused" ? (
              <button type="button" className="button button-primary" onClick={stream.resume}>Resume live updates</button>
            ) : state === "stopped" || state === "offline" || state === "busy" ? (
              <button type="button" className="button" onClick={stream.retry}>Check again</button>
            ) : (
              <button type="button" className="button" onClick={stream.pause}>Pause live updates</button>
            )}
          </>
        }
      />

      <div className="stack">
        <section className="card status-panel" aria-label="Monitoring status">
          <Badge tone="accent">Live data</Badge>
          <StatusMessage state={state} interval={interval} error={stream.lastError} signedIn={!!session} />
          {state !== "offline" && <MonitoringControls stopped={state === "stopped"} onChanged={stream.retry} />}
          {latest && (
            <span className="faint">
              Last reading {formatUtc(latest.collected_at_utc)}
              {stale && <> · <Badge tone="warn">Stale: no reading for {Math.round(silentFor!)} s</Badge></>}
            </span>
          )}
          {state === "live" && stream.lastError && <Badge tone="warn">{stream.lastError}</Badge>}
        </section>

        <div className="grid grid-metrics">
          <MetricCard label="CPU usage" metric={cpu} format={formatPercent} meterColor="var(--cpu)"
            detail={latest ? `All logical CPUs over a ${latest.cpu.sample_window_s} s window` : undefined} />
          <MetricCard label="Memory usage" metric={memory} format={formatPercent} meterColor="var(--memory)"
            detail={total?.available && total.value !== null ? `of ${formatBytes(total.value)} total` : undefined} />
          <MetricCard label="Available memory" metric={latest?.memory.available ?? null} format={formatBytes}
            detail="Can be given to apps without swapping" />
          <MetricCard label="Logical CPUs" metric={latest?.cpu.logical_count ?? null} format={formatInteger} />
          <MetricCard label="Uptime" metric={latest?.uptime ?? null} format={formatDuration} detail="Since boot, including sleep" />
        </div>

        <section className="card" aria-labelledby="live-chart-title">
          <div className="card-header">
            <div>
              <h2 id="live-chart-title">Live CPU and memory</h2>
              <p>Readings received by this page since it opened (last {points.length} of up to 180).</p>
            </div>
            <Badge tone="accent">Live · not saved</Badge>
          </div>
          {points.length === 0 ? (
            <EmptyState title="No readings yet">
              <p>The chart fills in as live readings arrive.</p>
            </EmptyState>
          ) : (
            <LiveChart points={points} />
          )}
        </section>

        <p className="faint">
          Saved readings from PostgreSQL are on <Link href="/telemetry">Telemetry History</Link>.
        </p>
      </div>
    </>
  );
}

function LiveChart({ points }: { points: ChartPoint[] }) {
  const latest = points.at(-1);
  return (
    <LineChart
      ariaLabel={`Live CPU and memory usage, ${points.length} readings. Latest: CPU ${
        latest?.cpu === null || latest?.cpu === undefined ? "unavailable" : formatPercent(latest.cpu)
      }, memory ${latest?.memory === null || latest?.memory === undefined ? "unavailable" : formatPercent(latest.memory)}.`}
      yMin={0}
      yMax={100}
      formatY={(v) => `${v}%`}
      formatX={(t) => formatTime(new Date(t).toISOString())}
      series={[
        { id: "cpu", label: "CPU", color: "var(--cpu)", format: formatPercent, points: points.map((p) => ({ x: p.time, y: p.cpu })) },
        { id: "memory", label: "Memory", color: "var(--memory)", format: formatPercent, points: points.map((p) => ({ x: p.time, y: p.memory })) },
      ]}
    />
  );
}
