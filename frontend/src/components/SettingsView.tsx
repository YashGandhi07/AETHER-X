"use client";

import { api } from "@/lib/api";
import { API_BASE_URL } from "@/lib/config";
import { useApi } from "@/lib/useApi";

import { Badge, ErrorState, LoadingState, PageHeader } from "./ui";

const STOP = "curl -X POST http://127.0.0.1:8000/api/v1/telemetry/stop";
const RESUME = "curl -X POST http://127.0.0.1:8000/api/v1/telemetry/resume";

export function SettingsView() {
  const health = useApi((signal) => api.health(signal), "health");
  const stream = useApi((signal) => api.streamStatus(signal), "stream-status");

  return (
    <>
      <PageHeader
        title="Settings"
        description="How this dashboard is connected. Server settings are read-only here; they are set with environment variables on the backend."
        actions={<button type="button" className="button" onClick={() => { health.reload(); stream.reload(); }}>Refresh</button>}
      />
      <div className="grid grid-2">
        <section className="card" aria-labelledby="backend-title">
          <div className="card-header"><h2 id="backend-title">Backend</h2></div>
          {health.status === "loading" && <LoadingState />}
          {health.status === "error" && <ErrorState error={health.error} onRetry={health.reload} />}
          {health.status === "success" && (
            <dl className="details">
              <dt>API URL</dt>
              <dd><code>{API_BASE_URL}</code></dd>
              <dt>Status</dt>
              <dd>
                <Badge tone={health.data.status === "ok" ? "ok" : "warn"} dot>{health.data.status}</Badge>
              </dd>
              <dt>Service</dt>
              <dd>{health.data.service} {health.data.version}</dd>
              <dt>C++ engine</dt>
              <dd>{health.data.engine_available ? "Built" : "Not built (benchmarks and system info unavailable)"}</dd>
            </dl>
          )}
        </section>

        <section className="card" aria-labelledby="stream-title">
          <div className="card-header"><h2 id="stream-title">Live telemetry stream</h2></div>
          {stream.status === "loading" && <LoadingState />}
          {stream.status === "error" && <ErrorState error={stream.error} onRetry={stream.reload} />}
          {stream.status === "success" && (
            <dl className="details">
              <dt>Monitoring</dt>
              <dd>{stream.data.stopped ? <Badge tone="danger" dot>Emergency stop in effect</Badge> : <Badge tone="ok" dot>Allowed</Badge>}</dd>
              <dt>Sampler</dt>
              <dd>{stream.data.sampling ? "Running" : "Idle (no stream open)"}</dd>
              <dt>Open streams</dt>
              <dd>{stream.data.subscribers} of {stream.data.max_subscribers}</dd>
              <dt>Interval</dt>
              <dd>{stream.data.interval_s} s <span className="faint">(AETHER_TELEMETRY_INTERVAL_S)</span></dd>
              <dt>Heartbeat</dt>
              <dd>{stream.data.heartbeat_s} s</dd>
              <dt>Stream length</dt>
              <dd>{stream.data.max_duration_s / 60} min, then the dashboard reconnects</dd>
            </dl>
          )}
        </section>

        <section className="card" aria-labelledby="stop-title">
          <div className="card-header"><h2 id="stop-title">Emergency stop</h2></div>
          <p className="muted">
            Ends every live stream, interrupts any recording and refuses new readings until resumed. The backend
            accepts it only from a terminal on this machine (the API allows browsers to read, not to change state,
            until authentication exists), so it is not a button here.
          </p>
          <pre className="mono" style={{ whiteSpace: "pre-wrap" }}>{`${STOP}\n${RESUME}`}</pre>
        </section>

        <section className="card" aria-labelledby="security-title">
          <div className="card-header"><h2 id="security-title">Access and safety</h2></div>
          <ul className="muted" style={{ margin: 0, paddingLeft: 18 }}>
            <li>The backend answers only requests from this machine and from the dashboard&apos;s own origin.</li>
            <li>The dashboard server listens on 127.0.0.1 only; it is not reachable from other devices.</li>
            <li>The dashboard only reads data. It cannot run benchmarks, record telemetry or change any hardware setting.</li>
            <li>Telemetry reads operating-system counters; nothing changes clocks, power limits or firmware.</li>
          </ul>
        </section>
      </div>
    </>
  );
}
