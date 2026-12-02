"use client";

import { api } from "@/lib/api";
import { formatBytes, formatDuration, formatPercent, formatUtc, metricText } from "@/lib/format";
import { useApi } from "@/lib/useApi";

import { HostDetails } from "./HostDetails";
import { RegisteredDevices } from "./RegisteredDevices";
import { Badge, ErrorState, LoadingState, PageHeader } from "./ui";

/** What NORTHFLINT can do with a device today, and what is planned. Nothing here is a control. */
export const CAPABILITIES = [
  { name: "Live CPU and memory telemetry", detail: "Dashboard, via the local SSE stream", available: true },
  { name: "Saved telemetry history", detail: "PostgreSQL, recorded on request", available: true },
  { name: "C++ CPU benchmarks", detail: "Run through the local API; results shown on Benchmarks", available: true },
  { name: "Device pairing and revocation", detail: "Signed-in owner; each device confirmed with a code", available: true },
  { name: "Authorized actions", detail: "Allowlisted, audited; sensitive ones need your password", available: true },
  { name: "GPU telemetry", detail: "NVIDIA only, reported by the device agent with each heartbeat", available: true },
  { name: "Remote desktop", detail: "Planned; not part of the action allowlist", available: false },
  { name: "Game streaming", detail: "Planned", available: false },
  { name: "Power management (wake, restart, shut down)", detail: "Planned; listed as unavailable actions", available: false },
  { name: "iPhone access", detail: "Planned; the server only accepts connections from this machine", available: false },
] as const;

export function DevicesView() {
  const system = useApi((signal) => api.system(signal), "system");
  // One on-demand reading for this page (not a stream): the device id and current load.
  const reading = useApi((signal) => api.currentTelemetry(signal), "current");

  return (
    <>
      <PageHeader
        title="Devices"
        description="The machine running NORTHFLINT, and the devices you have paired with it."
        actions={<button type="button" className="button" onClick={() => { system.reload(); reading.reload(); }}>Refresh</button>}
      />
      <div className="stack">
        <section className="card" aria-labelledby="this-device-title">
          <div className="card-header">
            <div>
              <h2 id="this-device-title">
                {system.status === "success" ? (system.data.host.cpu_model ?? "This machine") : "This machine"}
              </h2>
              <p>The machine running the backend</p>
            </div>
            {reading.status === "success" ? (
              <Badge tone="ok" dot>Reachable</Badge>
            ) : reading.status === "error" ? (
              <Badge tone={reading.error.unreachable ? "danger" : "warn"} dot>
                {reading.error.unreachable ? "Backend offline" : reading.error.code === "telemetry_stopped" ? "Monitoring stopped" : "Telemetry unavailable"}
              </Badge>
            ) : (
              <Badge dot>Checking</Badge>
            )}
          </div>

          <div className="grid grid-2">
            <div>
              <h3 className="metric-label" style={{ marginBottom: 12 }}>Identity and latest reading</h3>
              {reading.status === "loading" && <LoadingState label="Reading telemetry" />}
              {reading.status === "error" && <ErrorState error={reading.error} onRetry={reading.reload} title="No telemetry reading" />}
              {reading.status === "success" && (
                <dl className="details">
                  <dt>Device id</dt>
                  <dd>
                    {reading.data.device.id ? <code>{reading.data.device.id}</code> : <span className="faint">Unavailable: {reading.data.device.error}</span>}
                    <span className="faint" style={{ display: "block" }}>Pseudonym (HMAC of the hardware id); the raw id never leaves the backend</span>
                  </dd>
                  <dt>CPU</dt>
                  <dd>{metricText(reading.data.cpu.utilization, formatPercent) ?? "Unavailable"}</dd>
                  <dt>Memory</dt>
                  <dd>
                    {metricText(reading.data.memory.utilization, formatPercent) ?? "Unavailable"} used,{" "}
                    {metricText(reading.data.memory.available, formatBytes) ?? "unavailable"} available
                  </dd>
                  <dt>Uptime</dt>
                  <dd>{metricText(reading.data.uptime, formatDuration) ?? "Unavailable"}</dd>
                  <dt>Read at</dt>
                  <dd>{formatUtc(reading.data.collected_at_utc)}</dd>
                </dl>
              )}
            </div>
            <div>
              <h3 className="metric-label" style={{ marginBottom: 12 }}>Hardware</h3>
              {system.status === "loading" && <LoadingState label="Loading hardware details" />}
              {system.status === "error" && <ErrorState error={system.error} onRetry={system.reload} />}
              {system.status === "success" && <HostDetails host={system.data.host} />}
            </div>
          </div>
        </section>

        <section className="card" aria-labelledby="capabilities-title">
          <div className="card-header">
            <div>
              <h2 id="capabilities-title">Capabilities</h2>
              <p>Remote control features (power, desktop, gaming) are not built yet; nothing here controls a device.</p>
            </div>
          </div>
          <ul className="capabilities">
            {CAPABILITIES.map((c) => (
              <li key={c.name}>
                <span>
                  {c.name}
                  <span className="faint">{c.detail}</span>
                </span>
                {c.available ? <Badge tone="ok">Available</Badge> : <Badge>Coming later</Badge>}
              </li>
            ))}
          </ul>
        </section>

        <section className="card" aria-labelledby="other-devices-title">
          <div className="card-header">
            <div>
              <h2 id="other-devices-title">Other devices</h2>
              <p>Devices you approved. Each holds its own credential, which you can revoke at any time.</p>
            </div>
          </div>
          <RegisteredDevices />
        </section>
      </div>
    </>
  );
}
