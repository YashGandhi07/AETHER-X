// Benchmarks and devices: real components, with the backend replaced by
// TEST FIXTURES through a fetch mock.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderWithAuth } from "@/test/auth";
import { mockFetch } from "@/test/fakes";
import {
  benchmarkComparison as comparison,
  benchmarkHistory,
  COMPARE_A as A,
  COMPARE_B as B,
  comparableHistory as compareHistory,
  experiment,
  FIXTURE_EXPERIMENT_ID,
  liveReading,
  systemInfo,
} from "@/test/fixtures";

const navigation = vi.hoisted(() => ({ params: { id: "" } }));
vi.mock("next/navigation", () => ({ usePathname: () => "/", useParams: () => navigation.params }));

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

describe("Compare experiments", () => {
  it("offers only like-for-like candidates and shows the comparison", async () => {
    const calls = mockFetch((url) => url.pathname.endsWith("/compare") ? { body: comparison() } : { body: compareHistory() });
    render(<BenchmarkCompare />);
    await userEvent.selectOptions(await screen.findByLabelText("Baseline"), A);
    const candidate = screen.getByLabelText("Candidate");
    expect(within(candidate).queryByRole("option", { name: /4,194,304/ })).toBeNull();
    await userEvent.selectOptions(candidate, B);
    expect(await screen.findByText("Faster in these runs")).toBeInTheDocument();
    expect(calls).toContain(`/api/v1/benchmarks/compare?baseline=${A}&candidate=${B}`);
    expect(screen.getByText(/−0\.1000 ms \(−20\.0 %\).*1\.250×.*p = < 0\.001.*95\.0 % of sample pairs.*not that the change is reliable/)).toBeInTheDocument();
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
