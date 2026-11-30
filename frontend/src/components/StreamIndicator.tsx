import type { StreamState } from "@/lib/useTelemetryStream";

import { Badge } from "./ui";

const LABELS: Record<StreamState, { text: string; tone: "ok" | "warn" | "danger" | "neutral" | "accent" }> = {
  connecting: { text: "Connecting", tone: "accent" },
  live: { text: "Live", tone: "ok" },
  reconnecting: { text: "Reconnecting", tone: "warn" },
  offline: { text: "Backend offline", tone: "danger" },
  stopped: { text: "Monitoring stopped", tone: "danger" },
  busy: { text: "Stream limit reached", tone: "warn" },
  paused: { text: "Paused", tone: "neutral" },
};

export function streamLabel(state: StreamState): string {
  return LABELS[state].text;
}

/** The monitoring status, announced politely to screen readers when it changes. */
export function StreamIndicator({ state }: { state: StreamState }) {
  const { text, tone } = LABELS[state];
  return (
    <span role="status" aria-live="polite">
      <Badge tone={tone} dot pulse={state === "live" || state === "connecting"}>
        <span className="visually-hidden">Monitoring status: </span>
        {text}
      </Badge>
    </span>
  );
}
