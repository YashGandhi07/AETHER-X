import type { ReactNode } from "react";

import type { Metric } from "@/lib/types";

interface Props<U extends string> {
  label: string;
  metric: Metric<U> | null; // null: no reading received yet
  format: (value: number) => string;
  detail?: ReactNode;
  /** Draw a 0-100 meter in this color (percent metrics only). */
  meterColor?: string;
}

/** One measurement. An unavailable metric says so (with the backend's reason); it never shows 0. */
export function MetricCard<U extends string>({ label, metric, format, detail, meterColor }: Props<U>) {
  const available = metric !== null && metric.available && metric.value !== null;
  return (
    <section className="card metric" aria-label={label}>
      <span className="metric-label">{label}</span>
      {metric === null ? (
        <span className="metric-value unavailable">Waiting…</span>
      ) : available ? (
        <span className="metric-value">{format(metric.value!)}</span>
      ) : (
        <span className="metric-value unavailable" title={metric.error ?? undefined}>Unavailable</span>
      )}
      {meterColor && (
        <div className="meter" aria-hidden="true">
          <span style={{ width: available ? `${Math.min(Math.max(metric!.value!, 0), 100)}%` : 0, background: meterColor }} />
        </div>
      )}
      <span className="metric-detail">
        {metric !== null && !available ? (metric.error ?? "Not reported by the backend") : detail}
      </span>
    </section>
  );
}
