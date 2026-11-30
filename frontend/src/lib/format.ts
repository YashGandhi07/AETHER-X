import type { Metric } from "./types";

const GIB = 1024 ** 3;

export function formatBytes(bytes: number): string {
  if (bytes >= GIB) return `${(bytes / GIB).toFixed(2)} GiB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${bytes} B`;
}

export function formatPercent(value: number): string {
  return `${value.toFixed(1)} %`;
}

/** e.g. 3 d 4 h 12 m; seconds only below a minute. */
export function formatDuration(totalSeconds: number): string {
  const s = Math.floor(totalSeconds);
  const days = Math.floor(s / 86_400);
  const hours = Math.floor((s % 86_400) / 3_600);
  const minutes = Math.floor((s % 3_600) / 60);
  if (s < 60) return `${s} s`;
  const parts = [days && `${days} d`, (days || hours) && `${hours} h`, `${minutes} m`];
  return parts.filter(Boolean).join(" ");
}

/** Milliseconds with enough precision for sub-millisecond benchmark timings. */
export function formatMs(value: number): string {
  if (value === 0) return "0 ms";
  if (Math.abs(value) < 0.01) return `${(value * 1000).toFixed(2)} µs`;
  if (Math.abs(value) < 10) return `${value.toFixed(4)} ms`;
  return `${value.toFixed(2)} ms`;
}

export function formatInteger(value: number): string {
  return new Intl.NumberFormat("en-US").format(value);
}

/** An API timestamp shown in UTC, which is how the backend stores it. */
export function formatUtc(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.toISOString().replace("T", " ").slice(0, 19)} UTC`;
}

export function formatTime(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toISOString().slice(11, 19);
}

/** A metric's display text, or null when the backend reported it unavailable. Never 0 for missing. */
export function metricText<U extends string>(metric: Metric<U>, format: (value: number) => string): string | null {
  if (!metric.available || metric.value === null) return null;
  return format(metric.value);
}

/** The value for charts: null (a gap) when unavailable. */
export function metricValue<U extends string>(metric: Metric<U>): number | null {
  return metric.available && metric.value !== null ? metric.value : null;
}

export const WORKLOAD_LABELS: Record<string, string> = {
  vector_add: "Vector add",
  vector_add_parallel: "Vector add (parallel)",
  row_sums_row_major: "Row sums, row-major",
  row_sums_column_major: "Row sums, column-major",
};

export const workloadLabel = (workload: string): string => WORKLOAD_LABELS[workload] ?? workload;
