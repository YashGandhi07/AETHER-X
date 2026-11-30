"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { useParams } from "next/navigation";

import { api, ApiError, isExperimentId } from "@/lib/api";
import { formatInteger, formatMs, formatUtc, workloadLabel } from "@/lib/format";
import { useApi } from "@/lib/useApi";
import type { BenchmarkExperiment } from "@/lib/types";

import { BuildDetails, HostDetails } from "./HostDetails";
import { LineChart } from "./LineChart";
import { Badge, EmptyState, ErrorState, LoadingState, PageHeader } from "./ui";

export function BenchmarkDetail() {
  const params = useParams<{ id: string }>();
  const id = typeof params?.id === "string" ? params.id : "";
  const valid = isExperimentId(id);
  const experiment = useApi(
    (signal) => (valid ? api.benchmark(id, signal) : Promise.reject(new ApiError(404, "not_found", "Not an experiment id."))),
    `benchmark:${id}`,
  );

  const back = <Link href="/benchmarks" className="button">All experiments</Link>;

  if (experiment.status === "loading") {
    return (
      <>
        <PageHeader title="Experiment" actions={back} />
        <LoadingState label="Loading experiment" rows={6} />
      </>
    );
  }
  if (experiment.status === "error") {
    return (
      <>
        <PageHeader title="Experiment" actions={back} />
        {experiment.error.status === 404 ? (
          <EmptyState title="Experiment not found">
            <p>No saved experiment has the id <code>{id || "(none)"}</code>.</p>
          </EmptyState>
        ) : (
          <ErrorState error={experiment.error} onRetry={experiment.reload} />
        )}
      </>
    );
  }
  return <ExperimentView data={experiment.data} back={back} />;
}

function ExperimentView({ data, back }: { data: BenchmarkExperiment; back: ReactNode }) {
  const { result } = data;
  const stats = result.statistics;
  return (
    <>
      <PageHeader
        title={workloadLabel(result.workload)}
        description={<>Experiment <code>{result.experiment_id}</code></>}
        actions={<><Badge>Saved data</Badge>{back}</>}
      />
      <div className="stack">
        <section className="card" aria-labelledby="stats-title">
          <div className="card-header">
            <h2 id="stats-title">Timing statistics</h2>
            <p>Per call, {data.time_unit}; {stats.count} measured samples</p>
          </div>
          <dl className="stat-grid">
            {([
              ["Median", stats.median],
              ["Mean", stats.mean],
              ["p95", stats.p95],
              ["Min", stats.min],
              ["Max", stats.max],
              ["Std dev", stats.stddev],
            ] as const).map(([label, value]) => (
              <div className="stat" key={label}>
                <dt>{label}</dt>
                <dd>{value === null ? "—" : formatMs(value)}</dd>
              </div>
            ))}
          </dl>
        </section>

        <section className="card" aria-labelledby="samples-title">
          <div className="card-header">
            <h2 id="samples-title">Samples</h2>
            <p>Every measured sample in run order</p>
          </div>
          {result.samples_ms.length === 0 ? (
            <EmptyState title="No samples recorded" />
          ) : (
            <LineChart
              ariaLabel={`Per-call time of ${result.samples_ms.length} samples, from ${formatMs(stats.min)} to ${formatMs(stats.max)}`}
              formatX={(i) => `#${i + 1}`}
              formatY={(v) => `${v.toPrecision(3)} ms`}
              height={200}
              series={[{
                id: "samples", label: "Per-call time (latest sample)", color: "var(--cpu)", format: formatMs,
                points: result.samples_ms.map((y, x) => ({ x, y })),
              }]}
            />
          )}
          <details style={{ marginTop: 16 }}>
            <summary className="muted" style={{ cursor: "pointer" }}>Show all {result.samples_ms.length} values</summary>
            <ol className="mono muted" style={{ columns: "10rem", margin: "12px 0 0", fontSize: "0.8rem" }}>
              {result.samples_ms.map((value, i) => <li key={i}>{formatMs(value)}</li>)}
            </ol>
          </details>
        </section>

        <div className="grid grid-2">
          <section className="card" aria-labelledby="config-title">
            <div className="card-header"><h2 id="config-title">Configuration</h2></div>
            <dl className="details">
              <dt>Input size</dt>
              <dd>
                {formatInteger(result.input_size)} elements per call
                {result.workload.startsWith("row_sums")
                  ? ` (${formatInteger(data.request.size)} × ${formatInteger(data.request.size)} matrix)`
                  : ""}
              </dd>
              <dt>Threads</dt>
              <dd>{result.thread_count} used ({data.request.threads} requested)</dd>
              <dt>Measured runs</dt>
              <dd>{result.config.measured_runs}</dd>
              <dt>Warm-up</dt>
              <dd>{result.warmup_runs_executed} executed (minimum {result.config.warmup_runs}, at least {result.config.min_warmup_ms} ms)</dd>
              <dt>Iterations / sample</dt>
              <dd>{formatInteger(result.iterations_per_sample)} (each sample ≥ {result.config.min_sample_ms} ms)</dd>
            </dl>
          </section>
          <section className="card" aria-labelledby="run-title">
            <div className="card-header"><h2 id="run-title">Run</h2></div>
            <dl className="details">
              <dt>Status</dt>
              <dd><Badge tone="ok">{data.status}</Badge></dd>
              <dt>Measured at</dt>
              <dd>{formatUtc(result.timestamp_utc)}</dd>
              <dt>Report generated</dt>
              <dd>{formatUtc(data.generated_at_utc)}</dd>
              <dt>Engine wall time</dt>
              <dd>{data.wall_time_s.toFixed(3)} s (including warm-up)</dd>
              <dt>Run id</dt>
              <dd><code>{data.run_id}</code></dd>
            </dl>
          </section>
          <section className="card" aria-labelledby="host-title">
            <div className="card-header"><h2 id="host-title">Host</h2></div>
            <HostDetails host={data.host} />
          </section>
          <section className="card" aria-labelledby="build-title">
            <div className="card-header"><h2 id="build-title">Engine build</h2></div>
            <BuildDetails build={data.engine_build} />
          </section>
        </div>
      </div>
    </>
  );
}
