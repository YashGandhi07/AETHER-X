"use client";

import Link from "next/link";
import { useState } from "react";

import { api } from "@/lib/api";
import { formatInteger, formatMs, formatPercent, formatUtc, workloadLabel } from "@/lib/format";
import type { BenchmarkComparison, BenchmarkHistoryItem, ComparedExperiment } from "@/lib/types";
import { useApi } from "@/lib/useApi";

import { Badge, EmptyState, ErrorState, LoadingState, PageHeader } from "./ui";

// The selectors list the newest saved experiments; older ones are reachable
// through their detail pages, which is enough for a first version.
const SELECTABLE = 100;

const VERDICT_BADGES = {
  faster: { tone: "ok", label: "Faster in these runs" },
  slower: { tone: "danger", label: "Slower in these runs" },
  no_significant_difference: { tone: "neutral", label: "No supported difference" },
  insufficient_samples: { tone: "warn", label: "Too few samples" },
} as const;

const CATEGORY_LABELS = { configuration: "Configuration", environment: "Host", engine_build: "Engine build" };

function optionLabel(item: BenchmarkHistoryItem): string {
  return `${workloadLabel(item.workload)} · ${formatInteger(item.input_size)} · ${item.thread_count} thread${
    item.thread_count === 1 ? "" : "s"} · median ${formatMs(item.statistics.median)} · ${formatUtc(item.timestamp_utc)}`;
}

function formatP(p: number): string {
  return p < 0.001 ? "< 0.001" : p.toFixed(3);
}

function signedMs(value: number): string {
  return `${value > 0 ? "+" : value < 0 ? "−" : ""}${formatMs(Math.abs(value))}`;
}

function signedPercent(value: number | null): string {
  if (value === null) return "n/a";
  return `${value > 0 ? "+" : value < 0 ? "−" : ""}${formatPercent(Math.abs(value))}`;
}

/** One plain statement of what the numbers show, and how far they support it. */
export function verdictSentence(comparison: BenchmarkComparison): string {
  const result = comparison.result;
  if (!result) return "These experiments cannot be compared.";
  const change = `${signedMs(result.median_difference_ms)} (${signedPercent(result.median_change_percent)})`;
  const test = result.test;
  switch (result.verdict) {
    case "faster":
    case "slower":
      return `The candidate's median time is ${change} relative to the baseline` +
        `${result.speedup !== null ? `, a speedup of ${result.speedup.toFixed(3)}×` : ""}. ` +
        `The samples differ more than chance alone would explain if they were independent ` +
        `(Mann-Whitney U, p = ${formatP(test!.p_value)}, α = ${test!.alpha}); ` +
        `in ${formatPercent(100 * test!.probability_candidate_faster)} of sample pairs the candidate sample is faster. ` +
        "This shows that these two runs differ, not that the change is reliable or what caused it.";
    case "no_significant_difference":
      return `The medians differ by ${change}, but the test does not support a difference ` +
        `(p = ${formatP(test!.p_value)}, α = ${test!.alpha}): the samples overlap too much to rule out chance.`;
    case "insufficient_samples":
      return `The medians differ by ${change}. With fewer than 5 samples on a side no test was run, ` +
        "so this is an observation, not a supported result.";
  }
}

export function BenchmarkCompare() {
  const list = useApi((signal) => api.benchmarks(SELECTABLE, 0, signal), "compare:experiments");
  const [baseline, setBaseline] = useState("");
  const [candidate, setCandidate] = useState("");

  const items = list.status === "success" ? list.data.items : [];
  const chosen = items.find((item) => item.experiment_id === baseline);
  const candidates = chosen ? items.filter((item) => item.experiment_id !== chosen.experiment_id
    && item.workload === chosen.workload && item.input_size === chosen.input_size) : [];

  return (
    <>
      <PageHeader
        title="Compare experiments"
        description="Two saved experiments of the same workload and input size, compared from their timing samples."
        actions={<Link className="button button-ghost button-small" href="/benchmarks">All experiments</Link>}
      />
      <section className="card" aria-labelledby="compare-select-title">
        <div className="card-header"><h2 id="compare-select-title">Experiments</h2></div>
        {list.status === "loading" && <LoadingState label="Loading experiments" rows={2} />}
        {list.status === "error" && <ErrorState error={list.error} onRetry={list.reload} />}
        {list.status === "success" && items.length < 2 && (
          <EmptyState title="Not enough saved experiments">
            <p>A comparison needs at least two saved experiments; {items.length} {items.length === 1 ? "is" : "are"} saved.</p>
          </EmptyState>
        )}
        {list.status === "success" && items.length >= 2 && (
          <div className="grid grid-2">
            <div className="form">
              <label htmlFor="compare-baseline">Baseline</label>
              <select id="compare-baseline" className="select" value={baseline}
                onChange={(event) => { setBaseline(event.target.value); setCandidate(""); }}>
                <option value="">Choose an experiment</option>
                {items.map((item) => <option key={item.experiment_id} value={item.experiment_id}>{optionLabel(item)}</option>)}
              </select>
            </div>
            <div className="form">
              <label htmlFor="compare-candidate">Candidate</label>
              <select id="compare-candidate" className="select" value={candidate} disabled={candidates.length === 0}
                onChange={(event) => setCandidate(event.target.value)}>
                <option value="">{!chosen ? "Choose a baseline first"
                  : candidates.length ? "Choose an experiment" : "No other experiment with this workload and size"}</option>
                {candidates.map((item) => <option key={item.experiment_id} value={item.experiment_id}>{optionLabel(item)}</option>)}
              </select>
            </div>
          </div>
        )}
      </section>
      {baseline && candidate && <ComparisonView baseline={baseline} candidate={candidate} />}
    </>
  );
}

function ComparisonView({ baseline, candidate }: { baseline: string; candidate: string }) {
  const comparison = useApi((signal) => api.compareBenchmarks(baseline, candidate, signal), `compare:${baseline}:${candidate}`);

  if (comparison.status === "loading") return <section className="card"><LoadingState label="Comparing" rows={4} /></section>;
  if (comparison.status === "error") return <section className="card"><ErrorState error={comparison.error} onRetry={comparison.reload} /></section>;
  const data = comparison.data;

  if (!data.comparable) {
    return (
      <section className="card" aria-labelledby="compare-result-title">
        <div className="card-header">
          <h2 id="compare-result-title">Not comparable</h2>
          <Badge tone="warn">No result</Badge>
        </div>
        <ul>{data.incompatibilities.map((reason) => <li key={reason}>{reason}</li>)}</ul>
      </section>
    );
  }

  const verdict = VERDICT_BADGES[data.result!.verdict];
  return (
    <>
      <section className="card" aria-labelledby="compare-result-title">
        <div className="card-header">
          <h2 id="compare-result-title">Result</h2>
          <Badge tone={verdict.tone}>{verdict.label}</Badge>
        </div>
        <p>{verdictSentence(data)}</p>
        {data.notes.length > 0 && <ul className="muted">{data.notes.map((note) => <li key={note}>{note}</li>)}</ul>}
      </section>
      <section className="card" aria-labelledby="compare-stats-title">
        <div className="card-header"><h2 id="compare-stats-title">Timing per call</h2></div>
        <StatisticsTable baseline={data.baseline} candidate={data.candidate} />
      </section>
      <section className="card" aria-labelledby="compare-diff-title">
        <div className="card-header"><h2 id="compare-diff-title">What differs</h2></div>
        {data.differences.length === 0 ? <p className="muted">None of the recorded settings differ.</p> : (
          <div className="table-wrap">
            <table>
              <caption className="visually-hidden">Settings that differ between the experiments</caption>
              <thead><tr><th scope="col">Setting</th><th scope="col">Baseline</th><th scope="col">Candidate</th></tr></thead>
              <tbody>
                {data.differences.map((d) => (
                  <tr key={`${d.category}.${d.field}`}>
                    <td>{CATEGORY_LABELS[d.category]}: <code>{d.field}</code></td>
                    <td>{d.baseline ?? "not reported"}</td>
                    <td>{d.candidate ?? "not reported"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

function StatisticsTable({ baseline, candidate }: { baseline: ComparedExperiment; candidate: ComparedExperiment }) {
  const rows: [string, (e: ComparedExperiment) => string][] = [
    ["Samples", (e) => formatInteger(e.statistics.count)],
    ["Median", (e) => formatMs(e.statistics.median)],
    ["Mean", (e) => formatMs(e.statistics.mean)],
    ["Min", (e) => formatMs(e.statistics.min)],
    ["p95", (e) => formatMs(e.statistics.p95)],
    ["Max", (e) => formatMs(e.statistics.max)],
    ["Std dev", (e) => (e.statistics.stddev === null ? "—" : formatMs(e.statistics.stddev))],
    ["Coefficient of variation", (e) => (e.coefficient_of_variation_percent === null ? "—"
      : formatPercent(e.coefficient_of_variation_percent))],
    ["Calls per sample", (e) => formatInteger(e.iterations_per_sample)],
    ["Recorded (UTC)", (e) => formatUtc(e.timestamp_utc)],
  ];
  return (
    <div className="table-wrap">
      <table>
        <caption className="visually-hidden">Timing statistics of both experiments</caption>
        <thead>
          <tr>
            <th scope="col">Statistic</th>
            <th scope="col" className="num"><Link href={`/benchmarks/${baseline.experiment_id}`}>Baseline</Link></th>
            <th scope="col" className="num"><Link href={`/benchmarks/${candidate.experiment_id}`}>Candidate</Link></th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, value]) => (
            <tr key={label}>
              <th scope="row">{label}</th>
              <td className="num">{value(baseline)}</td>
              <td className="num">{value(candidate)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
