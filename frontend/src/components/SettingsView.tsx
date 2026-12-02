"use client";

import Link from "next/link";
import { useState } from "react";

import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { API_BASE_URL } from "@/lib/config";
import { formatUtc } from "@/lib/format";
import { useApi } from "@/lib/useApi";

import { Badge, ErrorState, LoadingState, PageHeader } from "./ui";
import { UnlockChanges } from "./UnlockChanges";

const STOP = "curl -X POST http://127.0.0.1:8000/api/v1/telemetry/stop";
// Resuming from a terminal needs the local operator token; stopping does not.
const RESUME =
  'curl -X POST http://127.0.0.1:8000/api/v1/telemetry/resume -H "X-AETHER-Local-Token: $(cat ~/.aether-x/local-api-token)"';

/** The owner's session: when it ends, sign out, and sign out everywhere (after a confirmation). */
function AccountCard() {
  const { state, session, logout, expire } = useAuth();
  const [confirming, setConfirming] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function signOutEverywhere() {
    if (!session?.csrf_token) return;
    try {
      const { sessions_ended } = await api.revokeAllSessions(session.csrf_token);
      setMessage(`${sessions_ended} session(s) ended.`);
      expire();
    } catch (err) {
      setMessage(err instanceof ApiError ? err.message : "The request failed.");
    } finally {
      setConfirming(false);
    }
  }

  return (
    <section className="card" aria-labelledby="account-title">
      <div className="card-header"><h2 id="account-title">Account</h2></div>
      {state.status === "loading" && <LoadingState rows={2} />}
      {state.status === "error" && <ErrorState error={state.error} />}
      {state.status === "ready" && !session && (
        <div className="stack">
          <p className="muted">{state.session.owner_initialized ? "Not signed in." : "No owner account exists yet."}</p>
          <Link href="/login" className="button">{state.session.owner_initialized ? "Sign in" : "Set up"}</Link>
        </div>
      )}
      {session && (
        <div className="stack">
          <dl className="details">
            <dt>Owner</dt>
            <dd>{session.username}</dd>
            <dt>Session ends</dt>
            <dd>{session.expires_at_utc ? formatUtc(session.expires_at_utc) : "–"} <span className="faint">(2 h after last use)</span></dd>
            <dt>At the latest</dt>
            <dd>{session.absolute_expires_at_utc ? formatUtc(session.absolute_expires_at_utc) : "–"}</dd>
          </dl>
          <div className="row">
            <button type="button" className="button" onClick={() => void logout()}>Sign out</button>
            {!session.csrf_token ? null : confirming ? (
              <span className="row" role="group" aria-label="Confirm signing out everywhere">
                <span>End every session, including this one?</span>
                <button type="button" className="button button-danger button-small" onClick={() => void signOutEverywhere()}>Sign out everywhere</button>
                <button type="button" className="button button-ghost button-small" onClick={() => setConfirming(false)}>Keep</button>
              </span>
            ) : (
              <button type="button" className="button button-ghost" onClick={() => setConfirming(true)}>Sign out everywhere…</button>
            )}
          </div>
          {!session.csrf_token && <UnlockChanges what="sign out everywhere" />}
        </div>
      )}
      {message && <p role="status" className="muted">{message}</p>}
    </section>
  );
}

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
        <AccountCard />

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
            Ends every live stream, interrupts any recording and refuses new readings until resumed. Signed in, use
            the buttons on the Dashboard. From a terminal on this machine it always works, signed in or not:
          </p>
          <pre className="mono" style={{ whiteSpace: "pre-wrap" }}>{`${STOP}\n${RESUME}`}</pre>
        </section>

        <section className="card" aria-labelledby="security-title">
          <div className="card-header"><h2 id="security-title">Access and safety</h2></div>
          <ul className="muted" style={{ margin: 0, paddingLeft: 18 }}>
            <li>The backend answers only requests from this machine and from the dashboard&apos;s own origin.</li>
            <li>The dashboard server listens on 127.0.0.1 only; it is not reachable from other devices.</li>
            <li>Signed out, the dashboard only reads. Signed in, it can stop or resume monitoring and pair or revoke devices; every change needs your session and its CSRF token.</li>
            <li>Device actions are limited to an allowlist and recorded in an append-only audit log; nothing runs arbitrary commands.</li>
            <li>The dashboard cannot run benchmarks or change any hardware setting.</li>
            <li>Telemetry reads operating-system counters; nothing changes clocks, power limits or firmware.</li>
          </ul>
        </section>
      </div>
    </>
  );
}
