"use client";

import Link from "next/link";
import { useState } from "react";

import { api } from "@/lib/api";
import { formatInteger, formatMs, formatUtc, workloadLabel } from "@/lib/format";
import { useApi } from "@/lib/useApi";

import { Pagination } from "./Pagination";
import { Badge, EmptyState, ErrorState, LoadingState, PageHeader } from "./ui";

const PAGE_SIZE = 20;

export function BenchmarkList() {
  const [offset, setOffset] = useState(0);
  const page = useApi((signal) => api.benchmarks(PAGE_SIZE, offset, signal), `benchmarks:${offset}`);

  return (
    <>
      <PageHeader
        title="Benchmarks"
        description="Saved C++ engine experiments from PostgreSQL, newest first. Times are per call, in milliseconds."
        actions={<>
          <Badge tone="neutral">Saved data</Badge>
          <Link className="button button-small" href="/benchmarks/compare">Compare</Link>
        </>}
      />
      <section className="card" aria-labelledby="benchmarks-title">
        <div className="card-header">
          <h2 id="benchmarks-title">Experiments</h2>
          {page.status === "success" && <p>{formatInteger(page.data.total)} saved</p>}
        </div>
        {page.status === "loading" && <LoadingState label="Loading experiments" rows={5} />}
        {page.status === "error" && <ErrorState error={page.error} onRetry={page.reload} />}
        {page.status === "success" && page.data.items.length === 0 && (
          <EmptyState title="No experiments saved yet">
            <p>Experiments appear here after a benchmark runs through the API (see backend/README.md).
              Running benchmarks from the dashboard is not available.</p>
          </EmptyState>
        )}
        {page.status === "success" && page.data.items.length > 0 && (
          <>
            <div className="table-wrap">
              <table>
                <caption className="visually-hidden">Saved benchmark experiments</caption>
                <thead>
                  <tr>
                    <th scope="col">Workload</th>
                    <th scope="col" className="num">Input size</th>
                    <th scope="col" className="num">Threads</th>
                    <th scope="col" className="num">Runs</th>
                    <th scope="col" className="num">Median</th>
                    <th scope="col" className="num">Mean</th>
                    <th scope="col" className="num">p95</th>
                    <th scope="col" className="num">Std dev</th>
                    <th scope="col">Recorded (UTC)</th>
                  </tr>
                </thead>
                <tbody>
                  {page.data.items.map((item) => (
                    <tr key={item.experiment_id}>
                      <td>
                        <Link href={`/benchmarks/${item.experiment_id}`}>{workloadLabel(item.workload)}</Link>
                      </td>
                      <td className="num">{formatInteger(item.input_size)}</td>
                      <td className="num">{item.thread_count}</td>
                      <td className="num">{item.measured_runs}</td>
                      <td className="num">{formatMs(item.statistics.median)}</td>
                      <td className="num">{formatMs(item.statistics.mean)}</td>
                      <td className="num">{formatMs(item.statistics.p95)}</td>
                      <td className="num">{item.statistics.stddev === null ? "—" : formatMs(item.statistics.stddev)}</td>
                      <td>{formatUtc(item.timestamp_utc)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination total={page.data.total} limit={PAGE_SIZE} offset={offset} onChange={setOffset} label="Experiments" />
          </>
        )}
      </section>
    </>
  );
}
