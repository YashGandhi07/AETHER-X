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
