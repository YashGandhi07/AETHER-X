import type { ReactNode } from "react";

import { ApiError } from "@/lib/api";
import { API_BASE_URL } from "@/lib/config";

export function PageHeader({ title, description, actions }: {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="page-header">
      <div>
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </div>
  );
}

type Tone = "neutral" | "ok" | "warn" | "danger" | "accent";

export function Badge({ tone = "neutral", children, dot, pulse }: {
  tone?: Tone;
  children: ReactNode;
  dot?: boolean;
  pulse?: boolean;
}) {
  return (
    <span className={`badge${tone === "neutral" ? "" : ` badge-${tone}`}`}>
      {dot && <span className={`dot${pulse ? " dot-pulse" : ""}`} aria-hidden="true" />}
      {children}
    </span>
  );
}

export function LoadingState({ label = "Loading…", rows = 3 }: { label?: string; rows?: number }) {
  return (
    <div role="status" aria-live="polite" className="stack" style={{ gap: 12 }}>
      <span className="visually-hidden">{label}</span>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton" style={{ height: 18, width: `${90 - i * 15}%` }} />
      ))}
    </div>
  );
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="state">
      <h2>{title}</h2>
      {children}
    </div>
  );
}

export const BACKEND_START_COMMAND =
  "backend/.venv/bin/uvicorn aether_api.main:app --app-dir backend --host 127.0.0.1 --port 8000";

/** An API failure, explained. Unreachable backends get the command that starts one. */
export function ErrorState({ error, onRetry, title }: { error: ApiError; onRetry?: () => void; title?: string }) {
  const heading = title ?? (error.unreachable ? "Backend not reachable" : "Request failed");
  return (
    <div className="state state-error" role="alert">
      <h2>{heading}</h2>
      <p>
        {error.unreachable
          ? `Could not connect to the NORTHFLINT API at ${API_BASE_URL}. Start it from the repository root:`
          : error.message}
      </p>
      {error.unreachable && <pre>{BACKEND_START_COMMAND}</pre>}
      {!error.unreachable && <p className="faint">Error code: <code>{error.code}</code> (HTTP {error.status})</p>}
      {onRetry && <button type="button" className="button" onClick={onRetry}>Try again</button>}
    </div>
  );
}

export function Unavailable({ reason }: { reason: string | null }) {
  return (
    <span title={reason ?? undefined}>
      Unavailable{reason ? <span className="visually-hidden">: {reason}</span> : null}
    </span>
  );
}
