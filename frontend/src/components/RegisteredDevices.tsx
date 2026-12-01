"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatBytes, formatDuration, formatPercent, formatUtc } from "@/lib/format";
import type { GpuReport, Pairing, PairingCreated, Platform, RegisteredDevice } from "@/lib/types";
import { useApi } from "@/lib/useApi";

import { Badge, EmptyState, ErrorState, LoadingState } from "./ui";
import { UnlockChanges } from "./UnlockChanges";

const CLAIM_POLL_MS = 5000;
const NOT_REPORTED = "Not reported";

export const PLATFORM_LABELS: Record<Platform, string> = { macos: "macOS", windows: "Windows", linux: "Linux" };

function errorText(error: unknown): string {
  return error instanceof ApiError ? error.message : "The request failed unexpectedly.";
}

/** Status as the API reports it. "Offline" never claims the device is powered off. */
export function DeviceStatus({ device }: { device: RegisteredDevice }) {
  switch (device.status) {
    case "online":
      return <Badge tone="ok" dot>Online</Badge>;
    case "stale":
      return <Badge tone="warn" dot>Stale</Badge>;
    case "offline":
      return <Badge dot>Offline</Badge>;
    case "pending":
      return <Badge tone="warn" dot>Awaiting approval</Badge>;
    case "revoked":
      return <Badge tone="danger">Revoked</Badge>;
  }
}

/** Only the readings the driver gave; a missing one is left out, not shown as zero. */
export function gpuText(gpu: GpuReport): string {
  const memory = gpu.memory_total_bytes != null
    ? `${formatBytes(gpu.memory_total_bytes)} VRAM${gpu.memory_free_bytes != null ? ` (${formatBytes(gpu.memory_free_bytes)} free)` : ""}`
    : null;
  return [gpu.name, memory,
    gpu.utilization_percent != null && `${formatPercent(gpu.utilization_percent)} busy`,
    gpu.temperature_c != null && `${Math.round(gpu.temperature_c)} °C`,
    gpu.power_draw_w != null && `${gpu.power_draw_w.toFixed(1)} W`,
  ].filter(Boolean).join(" · ");
}

function ContactLine({ device }: { device: RegisteredDevice }) {
  const last = device.connectivity.last_verified_contact_utc;
  if (device.status === "online") return <p className="muted">Verified contact {last ? formatUtc(last) : ""}</p>;
  if (device.status === "stale") {
    return (
      <p className="muted">
        Last heartbeat {last ? formatUtc(last) : ""}: missed for more than {Math.round(device.connectivity.window_s)} s.
        The agent may be reconnecting; it becomes offline after {Math.round(device.connectivity.stale_after_s / 60)} minutes.
      </p>
    );
  }
  if (device.status === "offline") {
    const why = device.connectivity.reason === "agent_stopped"
      ? `The agent said it was stopping${device.connectivity.agent_stopped_at_utc ? ` at ${formatUtc(device.connectivity.agent_stopped_at_utc)}` : ""}.`
      : device.connectivity.reason === "never_connected" ? "Paired, but its agent has not sent a heartbeat yet."
        : `No authenticated contact since ${last ? formatUtc(last) : "pairing"}.`;
    return <p className="muted">{why} Power state unknown: offline only means no recent heartbeat.</p>;
  }
  if (device.status === "revoked") {
    return (
      <p className="muted">
        Revoked {device.revoked_at_utc ? formatUtc(device.revoked_at_utc) : ""}
        {device.revoked_reason ? ` (${device.revoked_reason.replaceAll("_", " ")})` : ""}. Its credential no longer works.
      </p>
    );
  }
  return <p className="muted">Claimed a pairing code; approve it below with the code the device shows.</p>;
}

function DeviceItem({ device, csrf, onChanged }: { device: RegisteredDevice; csrf: string | null; onChanged: () => void }) {
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const report = device.last_reported;
  const hw = report?.hardware ?? null;

  async function revoke() {
    if (!csrf) return;
    setBusy(true);
    setError(null);
    try {
      await api.revokeDevice(csrf, device.id);
      setConfirming(false);
      onChanged();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="item">
      <div className="item-head">
        <h3>{device.name}</h3>
        <DeviceStatus device={device} />
      </div>
      <ContactLine device={device} />
      {report && (
        <p className="faint">
          Last successful heartbeat {formatUtc(report.reported_at_utc)}. Reported by the device (not verified):{" "}
          {[report.agent_version && `agent ${report.agent_version}`,
            report.uptime_s != null && `up ${formatDuration(report.uptime_s)}`,
            report.cpu_utilization_percent != null && `CPU ${formatPercent(report.cpu_utilization_percent)}`,
            report.memory_utilization_percent != null && `memory ${formatPercent(report.memory_utilization_percent)}`,
          ].filter(Boolean).join(", ") || "no details"}
        </p>
      )}
      <dl className="details">
        <dt>Platform</dt>
        <dd>{PLATFORM_LABELS[device.platform]}{hw ? ` · ${hw.os_version} · ${hw.architecture}` : ""}</dd>
        <dt>CPU</dt>
        <dd>{hw ? [hw.cpu_model ?? "model not reported",
          hw.cpu_logical_count != null && `${hw.cpu_logical_count} logical`,
          hw.cpu_physical_count != null && `${hw.cpu_physical_count} physical`].filter(Boolean).join(" · ") : NOT_REPORTED}</dd>
        <dt>Memory</dt>
        <dd>{hw?.memory_total_bytes != null ? formatBytes(hw.memory_total_bytes) : NOT_REPORTED}</dd>
        <dt>GPU</dt>
        {report?.gpus?.length
          ? <dd>{report.gpus.map((gpu, index) => <div key={index}>{gpuText(gpu)}</div>)}</dd>
          : <dd className="faint">Not reported (only NVIDIA GPUs are detected)</dd>}
        <dt>Capabilities</dt>
        <dd>{report?.capabilities?.length ? report.capabilities.join(", ") : NOT_REPORTED}</dd>
        <dt>Device id</dt>
        <dd><code>{device.id}</code></dd>
        <dt>Registered</dt>
        <dd>{formatUtc(device.created_at_utc)}</dd>
      </dl>
      {device.registration === "paired" && (
        <div className="row" aria-label="Device controls that are not available yet">
          {["Wake", "Restart", "Remote desktop"].map((label) => (
            <button key={label} type="button" className="button button-small" disabled aria-disabled="true"
              title="Not available yet">
              {label}
            </button>
          ))}
          <span className="faint">Not available yet</span>
        </div>
      )}
      {device.registration !== "revoked" && csrf && (
        confirming ? (
          <div className="row" role="group" aria-label={`Confirm revoking ${device.name}`}>
            <span>Revoke {device.name}? Its credential stops working immediately.</span>
            <button type="button" className="button button-danger button-small" disabled={busy} onClick={() => void revoke()}>
              Revoke
            </button>
            <button type="button" className="button button-ghost button-small" onClick={() => setConfirming(false)}>Keep</button>
          </div>
        ) : (
          <div className="row">
            <button type="button" className="button button-danger button-small" onClick={() => setConfirming(true)}>
              Revoke…
            </button>
          </div>
        )
      )}
      {error && <p role="alert" className="form-error">{error}</p>}
    </li>
  );
}

function PairingItem({ pairing, csrf, onChanged }: { pairing: Pairing; csrf: string | null; onChanged: () => void }) {
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(task: () => Promise<unknown>) {
    if (!csrf) return;
    setBusy(true);
    setError(null);
    try {
      await task();
      onChanged();
    } catch (err) {
      setError(errorText(err));
      if (err instanceof ApiError && err.status !== 400) onChanged();
    } finally {
      setBusy(false);
    }
  }

  function approve(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void run(() => api.approvePairing(csrf!, pairing.id, code.trim()));
  }

  const waiting = pairing.state === "awaiting_device";
  return (
    <li className="item">
      <div className="item-head">
        <h3>{pairing.name} <span className="faint">({PLATFORM_LABELS[pairing.platform]})</span></h3>
        {waiting ? <Badge dot>Waiting for the device</Badge> : <Badge tone="warn" dot>Needs your confirmation</Badge>}
      </div>
      {waiting ? (
        <p className="muted">The pairing code works once and expires {formatUtc(pairing.code_expires_at_utc)}.</p>
      ) : !csrf ? (
        <p className="muted">A device claimed this code. Unlock changes below to approve or reject it.</p>
      ) : (
        <form className="form-inline" onSubmit={approve}>
          <label>
            Code shown on the device
            <input className="input" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6}
              value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} required />
          </label>
          <button type="submit" className="button button-primary" disabled={busy || code.length !== 6}>Approve</button>
          <p className="faint" style={{ flexBasis: "100%", margin: 0 }}>
            Claimed {pairing.claimed_at_utc ? formatUtc(pairing.claimed_at_utc) : ""}. Approve only if the code
            matches the one on the device you are pairing. {pairing.confirmation_attempts_left} attempt(s) left;
            expires {pairing.approval_expires_at_utc ? formatUtc(pairing.approval_expires_at_utc) : ""}.
          </p>
        </form>
      )}
      {csrf && (
        <div className="row">
          <button type="button" className="button button-ghost button-small" disabled={busy}
            onClick={() => void run(() => api.rejectPairing(csrf, pairing.id))}>
            {waiting ? "Cancel pairing" : "Reject"}
          </button>
        </div>
      )}
      {error && <p role="alert" className="form-error">{error}</p>}
    </li>
  );
}

function NewPairing({ csrf, onCreated }: { csrf: string; onCreated: () => void }) {
  const [name, setName] = useState("");
  const [platform, setPlatform] = useState<Platform>("windows");
  const [created, setCreated] = useState<PairingCreated | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setCreated(await api.createPairing(csrf, name.trim(), platform));
      setName("");
      onCreated();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <form className="form-inline" onSubmit={submit}>
        <label>
          Device name
          <input className="input" maxLength={64} required value={name} onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Gaming PC" />
        </label>
        <label>
          Platform
          <select className="select" value={platform} onChange={(e) => setPlatform(e.target.value as Platform)}>
            {Object.entries(PLATFORM_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <button type="submit" className="button button-primary" disabled={busy || !name.trim()}>Create pairing code</button>
      </form>
      {error && <p role="alert" className="form-error">{error}</p>}
      {created && (
        <div className="state" role="status">
          <p>Pairing code for <strong>{created.pairing.name}</strong>. It is shown only now, works once and expires{" "}
            {formatUtc(created.pairing.code_expires_at_utc)}:</p>
          <p><span className="secret" aria-label={`Pairing code ${created.pairing_code.split("").join(" ")}`}>{created.pairing_code}</span></p>
          <p className="faint">
            On that computer, from the repository&apos;s <code>backend</code> folder, run{" "}
            <code>.venv/bin/python -m aether_agent pair</code> and enter this code. The agent then shows a
            6-digit code; approve the pairing below only if it matches. Afterwards start reporting with{" "}
            <code>.venv/bin/python -m aether_agent run</code> (it stops with Ctrl-C and never starts by itself).
          </p>
          <button type="button" className="button button-ghost button-small" onClick={() => setCreated(null)}>Hide code</button>
        </div>
      )}
    </div>
  );
}

/** Registered devices and pairing; only for the signed-in owner. */
export function RegisteredDevices() {
  const { state, session, expire } = useAuth();
  const [version, setVersion] = useState(0);
  const signedIn = !!session;
  const key = `${session?.username ?? "-"}#${version}`;
  // Nothing is requested while signed out (those requests could only fail with 401).
  const devices = useApi((signal) => signedIn ? api.devices(signal) : Promise.resolve({ items: [] }), `devices:${key}`,
    { keepPrevious: true });
  const pairings = useApi((signal) => signedIn ? api.pairings(signal) : Promise.resolve({ items: [] }), `pairings:${key}`,
    { keepPrevious: true });
  const reload = () => setVersion((n) => n + 1);
  // While a code waits for its device, look for the claim every few seconds
  // (a light database read; no hardware is sampled).
  const waitingForDevice = pairings.status === "success" && pairings.data.items.some((p) => p.state === "awaiting_device");
  useEffect(() => {
    if (!waitingForDevice) return;
    const timer = window.setInterval(() => setVersion((n) => n + 1), CLAIM_POLL_MS);
    return () => window.clearInterval(timer);
  }, [waitingForDevice]);

  if (state.status !== "ready") return <LoadingState label="Checking sign-in state" rows={2} />;
  if (!session) {
    return (
      <EmptyState title="Sign in to manage devices">
        <p className="muted">Registered devices, pairing and revocation are available to the signed-in owner only.</p>
        <Link href="/login?next=/devices" className="button">Sign in</Link>
      </EmptyState>
    );
  }
  for (const result of [devices, pairings]) {
    if (result.status === "error" && result.error.status === 401) {
      return (
        <EmptyState title="Your session ended">
          <p className="muted">Sign in again to manage devices.</p>
          <button type="button" className="button" onClick={expire}>Continue</button>
        </EmptyState>
      );
    }
  }
  const csrf = session.csrf_token;   // null after a reload until unlocked
  const open = pairings.status === "success" ? pairings.data.items : [];

  return (
    <div className="stack">
      <section aria-labelledby="registered-title" className="stack">
        <div className="item-head">
          <h3 id="registered-title">Registered devices</h3>
          <button type="button" className="button button-small" onClick={reload}>Refresh</button>
        </div>
        {devices.status === "loading" && <LoadingState label="Loading registered devices" rows={2} />}
        {devices.status === "error" && <ErrorState error={devices.error} onRetry={devices.reload} />}
        {devices.status === "success" && (devices.data.items.length === 0 ? (
          <p className="muted">No devices are registered. Pair one below.</p>
        ) : (
          <ul className="item-list">
            {devices.data.items.map((d) => <DeviceItem key={d.id} device={d} csrf={csrf} onChanged={reload} />)}
          </ul>
        ))}
      </section>

      <section aria-labelledby="pairing-title" className="stack">
        <h3 id="pairing-title">Pair a device</h3>
        {csrf ? <NewPairing csrf={csrf} onCreated={reload} /> : <UnlockChanges what="pair, approve or revoke devices" />}
        {pairings.status === "error" && <ErrorState error={pairings.error} onRetry={pairings.reload} />}
        {open.length > 0 && (
          <ul className="item-list" aria-label="Open pairings">
            {open.map((p) => <PairingItem key={p.id} pairing={p} csrf={csrf} onChanged={reload} />)}
          </ul>
        )}
      </section>
    </div>
  );
}
