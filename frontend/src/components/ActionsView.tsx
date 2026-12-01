"use client";

import Link from "next/link";
import { useState } from "react";

import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatUtc } from "@/lib/format";
import type { Action, ActionState } from "@/lib/types";
import { useApi } from "@/lib/useApi";

import { Pagination } from "./Pagination";
import { Badge, EmptyState, ErrorState, LoadingState, PageHeader } from "./ui";

const PAGE_SIZE = 20;

export const STATE_LABELS: Record<ActionState, string> = {
  requested: "Requested",
  awaiting_approval: "Awaiting approval",
  approved: "Approved, queued",
  rejected: "Rejected",
  running: "Running on device",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
  expired: "Expired",
};

const TONES: Partial<Record<ActionState, "ok" | "warn" | "danger" | "accent">> = {
  awaiting_approval: "warn", approved: "accent", running: "accent", succeeded: "ok", failed: "danger", rejected: "danger",
};

function AuditTrail({ actionId }: { actionId: string }) {
  const detail = useApi((signal) => api.action(actionId, signal), `action:${actionId}`);
  if (detail.status === "loading") return <LoadingState label="Loading audit trail" rows={2} />;
  if (detail.status === "error") return <ErrorState error={detail.error} onRetry={detail.reload} />;
  return (
    <ol className="timeline" aria-label="Audit trail">
      {detail.data.audit.map((event) => (
        <li key={event.id}>
          <strong>{event.event}</strong> · {event.outcome} · {event.actor} · {formatUtc(event.occurred_at_utc)}
          {Object.keys(event.details).length > 0 && (
            <span className="faint"> · {Object.entries(event.details).map(([k, v]) => `${k}: ${String(v)}`).join(", ")}</span>
          )}
        </li>
      ))}
    </ol>
  );
}

function ActionItem({ action, deviceName }: { action: Action; deviceName: string | undefined }) {
  const [open, setOpen] = useState(false);
  return (
    <li className="item">
      <div className="item-head">
        <h3><code>{action.type}</code> on {deviceName ?? <code>{action.device_id}</code>}</h3>
        <Badge tone={TONES[action.state]}>{STATE_LABELS[action.state]}</Badge>
      </div>
      <dl className="details">
        <dt>Requested</dt>
        <dd>{formatUtc(action.created_at_utc)} by {action.requested_by}</dd>
        {action.sensitive && (<><dt>Approval</dt><dd>{action.decided_by ? `${action.decided_by}, ${formatUtc(action.decided_at_utc ?? "")}` : "Needed (sensitive)"}</dd></>)}
        <dt>Payload</dt>
        <dd><code>{JSON.stringify(action.payload)}</code></dd>
        {action.result && (<><dt>Result</dt><dd><code>{JSON.stringify(action.result)}</code></dd></>)}
        {action.error_code && (<><dt>Error</dt><dd><code>{action.error_code}</code></dd></>)}
      </dl>
      <div className="row">
        <button type="button" className="button button-ghost button-small" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Hide audit trail" : "Show audit trail"}
        </button>
      </div>
      {open && <AuditTrail actionId={action.id} />}
    </li>
  );
}

/** Read-only view of requested and past actions, with each one's audit trail. */
export function ActionsView() {
  const { state, session } = useAuth();
  const [filter, setFilter] = useState<ActionState | "">("");
  const [offset, setOffset] = useState(0);
  const signedIn = !!session;
  const user = session?.username ?? "-";
  const actions = useApi((signal) => signedIn ? api.actions({ state: filter || undefined, limit: PAGE_SIZE, offset }, signal)
    : Promise.resolve(null), `actions:${user}:${filter}:${offset}`);
  const devices = useApi((signal) => signedIn ? api.devices(signal) : Promise.resolve(null), `devices:${user}`);
  const types = useApi((signal) => signedIn ? api.actionTypes(signal) : Promise.resolve(null), `types:${user}`);
  const names = new Map((devices.status === "success" && devices.data ? devices.data.items : []).map((d) => [d.id, d.name]));

  return (
    <>
      <PageHeader
        title="Actions"
        description="Operations requested on your devices, from request to outcome. This page is read-only."
        actions={signedIn ? <button type="button" className="button" onClick={actions.reload}>Refresh</button> : undefined}
      />
      {state.status !== "ready" && <LoadingState label="Checking sign-in state" />}
      {state.status === "ready" && !signedIn && (
        <EmptyState title="Sign in to see actions">
          <p className="muted">Actions and their audit trail are visible to the signed-in owner only.</p>
          <Link href="/login?next=/actions" className="button">Sign in</Link>
        </EmptyState>
      )}
      {signedIn && (
        <div className="stack">
          <section className="card" aria-labelledby="actions-title">
            <div className="card-header">
              <div>
                <h2 id="actions-title">Requested actions</h2>
                <p>Newest first. Sensitive actions run only after you approve them with your password.</p>
              </div>
              <label className="visually-hidden" htmlFor="action-state">State</label>
              <select id="action-state" className="select" value={filter}
                onChange={(e) => { setFilter(e.target.value as ActionState | ""); setOffset(0); }}>
                <option value="">All states</option>
                {Object.entries(STATE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </div>
            {actions.status === "loading" && <LoadingState label="Loading actions" />}
            {actions.status === "error" && <ErrorState error={actions.error} onRetry={actions.reload} />}
            {actions.status === "success" && actions.data && (actions.data.items.length === 0 ? (
              <p className="muted">{filter ? "No actions in this state." : "No actions have been requested yet."}</p>
            ) : (
              <>
                <ul className="item-list">
                  {actions.data.items.map((a) => <ActionItem key={a.id} action={a} deviceName={names.get(a.device_id)} />)}
                </ul>
                <Pagination offset={offset} limit={PAGE_SIZE} total={actions.data.total} onChange={setOffset} label="actions" />
              </>
            ))}
          </section>

          <section className="card" aria-labelledby="types-title">
            <div className="card-header">
              <div>
                <h2 id="types-title">Allowed action types</h2>
                <p>Only these exist. There is no way to run arbitrary commands.</p>
              </div>
            </div>
            {types.status === "success" && types.data && (
              <ul className="capabilities">
                {types.data.items.map((t) => (
                  <li key={t.type}>
                    <span>{t.title} <code className="faint">{t.type}</code><span className="faint">{t.description}</span></span>
                    {!t.available ? <Badge>Coming later</Badge> : t.sensitive ? <Badge tone="warn">Needs approval</Badge> : <Badge tone="ok">Available</Badge>}
                  </li>
                ))}
              </ul>
            )}
            {types.status === "error" && <ErrorState error={types.error} onRetry={types.reload} />}
          </section>
        </div>
      )}
    </>
  );
}
