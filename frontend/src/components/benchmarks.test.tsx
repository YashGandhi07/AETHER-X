// Benchmarks and devices: real components, with the backend replaced by
// TEST FIXTURES through a fetch mock.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderWithAuth } from "@/test/auth";
import { mockFetch } from "@/test/fakes";
import { benchmarkHistory, experiment, FIXTURE_EXPERIMENT_ID, liveReading, systemInfo } from "@/test/fixtures";

const navigation = vi.hoisted(() => ({ params: { id: "" } }));
vi.mock("next/navigation", () => ({ usePathname: () => "/", useParams: () => navigation.params }));

import type { BenchmarkComparison, BenchmarkHistory, ComparedExperiment } from "@/lib/types";

import { BenchmarkCompare, verdictSentence } from "./BenchmarkCompare";
import { BenchmarkDetail } from "./BenchmarkDetail";
import { BenchmarkList } from "./BenchmarkList";
import { DevicesView } from "./DevicesView";

describe("Benchmarks", () => {
  it("lists saved experiments with statistics and links to details", async () => {
    mockFetch(() => ({ body: benchmarkHistory() }));
    render(<BenchmarkList />);
    const link = await screen.findByRole("link", { name: "Row sums, row-major" });
    expect(link).toHaveAttribute("href", `/benchmarks/${FIXTURE_EXPERIMENT_ID}`);
    const row = link.closest("tr")!;
    expect(row).toHaveTextContent("1,048,576");
    expect(row).toHaveTextContent("2.0000 ms"); // median
  });

  it("paginates", async () => {
    const calls = mockFetch(() => ({ body: benchmarkHistory(45) }));
    render(<BenchmarkList />);
    await userEvent.click(await screen.findByRole("button", { name: "Older" }));
    await waitFor(() => expect(calls.at(-1)).toBe("/api/v1/benchmarks?limit=20&offset=20"));
  });

  it("shows an experiment's statistics, configuration, host and samples", async () => {
    navigation.params = { id: FIXTURE_EXPERIMENT_ID };
    mockFetch(() => ({ body: experiment }));
    render(<BenchmarkDetail />);
    expect(await screen.findByRole("heading", { name: "Row sums, row-major" })).toBeInTheDocument();
    expect(screen.getByText("1,024 × 1,024 matrix", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("TEST_FIXTURE CPU")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /3 samples/ })).toBeInTheDocument();
  });

  it("rejects a non-UUID id without calling the API", async () => {
    navigation.params = { id: "not-an-id" };
    const calls = mockFetch(() => ({ body: experiment }));
    render(<BenchmarkDetail />);
    expect(await screen.findByText("Experiment not found")).toBeInTheDocument();
    expect(calls).toHaveLength(0);
  });
});

// TEST FIXTURES: two like-for-like experiments and one of a different size.
const A = "00000000-0000-4000-8000-0000000000a1";
const B = "00000000-0000-4000-8000-0000000000b2";
const C = "00000000-0000-4000-8000-0000000000c3";

function compareHistory(): BenchmarkHistory {
  const base = benchmarkHistory().items[0]!;
  return { ...benchmarkHistory(3), items: [
    { ...base, experiment_id: A }, { ...base, experiment_id: B },
    { ...base, experiment_id: C, input_size: 4 * 1024 * 1024 },
  ] };
}

function compared(id: string, median: number): ComparedExperiment {
  return { experiment_id: id, run_id: "00000000-0000-4000-8000-000000000002", workload: "row_sums_row_major",
    input_size: 1024 * 1024, thread_count: 1, timestamp_utc: "2000-01-01T00:00:00Z", iterations_per_sample: 4,
    statistics: { count: 12, min: median - 0.01, max: median + 0.02, mean: median, median, stddev: 0.01, p95: median + 0.015 },
    coefficient_of_variation_percent: 2.5, samples_ms: [median], cpu_model: "TEST_FIXTURE CPU", build_type: "Release" };
}

function comparison(overrides: Partial<BenchmarkComparison> = {}): BenchmarkComparison {
  return {
    baseline: compared(A, 0.5), candidate: compared(B, 0.4), comparable: true, incompatibilities: [], differences: [],
    result: { median_difference_ms: -0.1, median_change_percent: -20, mean_difference_ms: -0.1, mean_change_percent: -20,
      speedup: 1.25, test: { method: "mann_whitney_exact", p_value: 0.0004, alpha: 0.05, probability_candidate_faster: 0.95 },
      verdict: "faster" },
    notes: ["TEST_FIXTURE note"], time_unit: "ms", ...overrides,
  };
}

describe("Compare experiments", () => {
  it("offers only like-for-like candidates and shows the comparison", async () => {
    const calls = mockFetch((url) => url.pathname.endsWith("/compare") ? { body: comparison() } : { body: compareHistory() });
    render(<BenchmarkCompare />);
    await userEvent.selectOptions(await screen.findByLabelText("Baseline"), A);
    const candidate = screen.getByLabelText("Candidate");
    expect(within(candidate).queryByRole("option", { name: /4,194,304/ })).toBeNull();
    await userEvent.selectOptions(candidate, B);
    expect(await screen.findByText("Candidate faster")).toBeInTheDocument();
    expect(calls).toContain(`/api/v1/benchmarks/compare?baseline=${A}&candidate=${B}`);
    expect(screen.getByText(/−0\.1000 ms \(−20\.0 %\).*1\.250×.*p = < 0\.001.*95\.0 % of sample pairs/)).toBeInTheDocument();
    expect(screen.getByText("TEST_FIXTURE note")).toBeInTheDocument();
    expect(screen.getByText("None of the recorded settings differ.")).toBeInTheDocument();
    expect(screen.getByRole("row", { name: /Median 0\.5000 ms 0\.4000 ms/ })).toBeInTheDocument();
  });

  it("shows why two experiments cannot be compared", async () => {
    mockFetch((url) => url.pathname.endsWith("/compare") ? { body: comparison({
      comparable: false, result: null, notes: [], incompatibilities: ["Different input sizes (TEST_FIXTURE)."] }) }
      : { body: compareHistory() });
    render(<BenchmarkCompare />);
    await userEvent.selectOptions(await screen.findByLabelText("Baseline"), A);
    await userEvent.selectOptions(screen.getByLabelText("Candidate"), B);
    expect(await screen.findByText("Different input sizes (TEST_FIXTURE).")).toBeInTheDocument();
    expect(screen.queryByText("Timing per call")).toBeNull();
  });

  it("explains when there is nothing to compare", async () => {
    mockFetch(() => ({ body: benchmarkHistory() }));
    render(<BenchmarkCompare />);
    expect(await screen.findByText("Not enough saved experiments")).toBeInTheDocument();
  });

  it("keeps observations apart from supported results", () => {
    const none = comparison({ result: { ...comparison().result!, verdict: "no_significant_difference",
      test: { method: "mann_whitney_normal", p_value: 0.31, alpha: 0.05, probability_candidate_faster: 0.6 } } });
    expect(verdictSentence(none)).toMatch(/does not support a difference \(p = 0\.310/);
    const few = comparison({ result: { ...comparison().result!, verdict: "insufficient_samples", test: null } });
    expect(verdictSentence(few)).toMatch(/observation, not a supported result/);
  });
});

describe("Devices", () => {
  it("signed out: shows this machine, asks to sign in for devices, marks future capabilities", async () => {
    const calls = mockFetch((url) => ({ body: url.pathname.endsWith("/system") ? systemInfo : liveReading() }));
    renderWithAuth(<DevicesView />);
    expect(await screen.findByRole("heading", { name: "TEST_FIXTURE CPU" })).toBeInTheDocument();
    expect(await screen.findByText("0".repeat(32))).toBeInTheDocument();
    const capabilities = screen.getByRole("list");
    expect(within(capabilities).getByText("Remote desktop").closest("li")).toHaveTextContent("Coming later");
    expect(within(capabilities).getByText("Power management (wake, restart, shut down)").closest("li")).toHaveTextContent("Coming later");
    expect(within(capabilities).getByText("Device pairing and revocation").closest("li")).toHaveTextContent("Available");
    expect(screen.getByRole("heading", { name: "Sign in to manage devices" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login?next=/devices");
    // Signed out, nothing asks the API for registered devices, and the only control is a refresh.
    expect(calls.some((c) => c.startsWith("/api/v1/devices"))).toBe(false);
    expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(["Refresh"]);
  });
});
