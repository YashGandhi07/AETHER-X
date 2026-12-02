"use client";

import { useState } from "react";

import { api } from "@/lib/api";
import { formatBytes, formatDuration, formatInteger, formatPercent, formatUtc, metricText, metricValue } from "@/lib/format";
import type { Metric, SavedTelemetry } from "@/lib/types";
import { useApi } from "@/lib/useApi";

import { LineChart } from "./LineChart";
import { Pagination } from "./Pagination";
import { Badge, EmptyState, ErrorState, LoadingState, PageHeader } from "./ui";

const PAGE_SIZE = 100;
const RANGES = [
  { value: "all", label: "All saved readings", hours: null },
  { value: "1h", label: "Last hour", hours: 1 },
  { value: "24h", label: "Last 24 hours", hours: 24 },
  { value: "7d", label: "Last 7 days", hours: 24 * 7 },
  { value: "30d", label: "Last 30 days", hours: 24 * 30 },
] as const;
type Range = (typeof RANGES)[number]["value"];

function sinceFor(range: Range): string | undefined {
  const hours = RANGES.find((r) => r.value === range)?.hours;
  return hours ? new Date(Date.now() - hours * 3_600_000).toISOString() : undefined;
}

function Cell<U extends string>({ metric, format }: { metric: Metric<U>; format: (v: number) => string }) {
  const text = metricText(metric, format);
  return text === null ? (
    <td className="num faint" title={metric.error ?? undefined}>Unavailable</td>
  ) : (
    <td className="num">{text}</td>
  );
}

export function TelemetryHistoryView() {
  const [range, setRange] = useState<Range>("all");
  const [offset, setOffset] = useState(0);
  const history = useApi(
    (signal) => api.telemetryHistory({ limit: PAGE_SIZE, offset, since: sinceFor(range) }, signal),
    `history:${range}:${offset}`,
  );

  return (
    <>
      <PageHeader
        title="Telemetry History"
        description="Readings saved in PostgreSQL. Only explicit recordings (POST /api/v1/telemetry/samples) are saved; the live dashboard never writes here."
        actions={
          <>
            <Badge tone="neutral">Saved data · PostgreSQL</Badge>
            <label className="field">
              Range
              <select className="select" value={range}
                onChange={(e) => { setRange(e.target.value as Range); setOffset(0); }}>
                {RANGES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
              </select>
            </label>
            <button type="button" className="button" onClick={history.reload}>Refresh</button>
          </>
        }
      />
      {history.status === "loading" && <div className="card"><LoadingState label="Loading saved readings" rows={6} /></div>}
      {history.status === "error" && <ErrorState error={history.error} onRetry={history.reload} />}
      {history.status === "success" && history.data.items.length === 0 && (
        <EmptyState title="No saved readings in this range">
          <p>Readings are saved only when you record them, for example:</p>
          <pre>{`curl -X POST http://127.0.0.1:8000/api/v1/telemetry/samples \\\n     -H "X-AETHER-Local-Token: $(cat ~/.aether-x/local-api-token)" \\\n     -H 'Content-Type: application/json' -d '{"count": 5, "interval_s": 2}'`}</pre>
        </EmptyState>
      )}
      {history.status === "success" && history.data.items.length > 0 && (
        <HistoryContent items={history.data.items} total={history.data.total} offset={offset} onPage={setOffset} />
      )}
    </>
  );
}

function HistoryContent({ items, total, offset, onPage }: {
  items: SavedTelemetry[];
  total: number;
  offset: number;
  onPage: (offset: number) => void;
}) {
  const oldestFirst = [...items].reverse();
  return (
    <div className="stack">
      <section className="card" aria-labelledby="history-chart-title">
        <div className="card-header">
          <div>
            <h2 id="history-chart-title">Saved CPU and memory</h2>
            <p>{formatInteger(items.length)} readings on this page, from {formatUtc(oldestFirst[0]!.collected_at_utc)} to {formatUtc(items[0]!.collected_at_utc)}</p>
          </div>
          <Badge>Saved · not live</Badge>
        </div>
        <LineChart
          ariaLabel={`Saved CPU and memory usage, ${items.length} readings`}
          yMin={0}
          yMax={100}
          formatY={(v) => `${v}%`}
          formatX={(t) => new Date(t).toISOString().slice(5, 16).replace("T", " ")}
          series={[
            { id: "cpu", label: "CPU (newest)", color: "var(--cpu)", format: formatPercent,
              points: oldestFirst.map((r) => ({ x: Date.parse(r.collected_at_utc), y: metricValue(r.cpu.utilization) })) },
            { id: "memory", label: "Memory (newest)", color: "var(--memory)", format: formatPercent,
              points: oldestFirst.map((r) => ({ x: Date.parse(r.collected_at_utc), y: metricValue(r.memory.utilization) })) },
          ]}
        />
      </section>
      <section className="card" aria-labelledby="history-table-title">
        <div className="card-header">
          <h2 id="history-table-title">Readings</h2>
          <p>Newest first · {formatInteger(total)} in this range</p>
        </div>
        <div className="table-wrap">
          <table>
            <caption className="visually-hidden">Saved telemetry readings</caption>
            <thead>
              <tr>
                <th scope="col">Collected (UTC)</th>
                <th scope="col" className="num">CPU</th>
                <th scope="col" className="num">Memory</th>
                <th scope="col" className="num">Available</th>
                <th scope="col" className="num">Logical CPUs</th>
                <th scope="col" className="num">Uptime</th>
                <th scope="col">Device</th>
              </tr>
            </thead>
            <tbody>
              {items.map((r) => (
                <tr key={r.id}>
                  <td>{formatUtc(r.collected_at_utc)}</td>
                  <Cell metric={r.cpu.utilization} format={formatPercent} />
                  <Cell metric={r.memory.utilization} format={formatPercent} />
                  <Cell metric={r.memory.available} format={formatBytes} />
                  <Cell metric={r.cpu.logical_count} format={formatInteger} />
                  <Cell metric={r.uptime} format={formatDuration} />
                  <td className="mono faint" title={r.device.id ?? r.device.error ?? undefined}>
                    {r.device.id ? `${r.device.id.slice(0, 8)}…` : "Unavailable"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <Pagination total={total} limit={PAGE_SIZE} offset={offset} onChange={onPage} label="Readings" />
      </section>
    </div>
  );
}
