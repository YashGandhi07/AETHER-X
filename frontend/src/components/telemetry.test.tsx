// Live dashboard and saved history: real components and hooks, with the
// backend replaced by TEST FIXTURES (fetch mock and fake EventSource).
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { renderWithAuth } from "@/test/auth";
import { FakeEventSource, mockFetch } from "@/test/fakes";
import { liveReading, savedReading, streamStatus, telemetryHistory, unavailableMetric } from "@/test/fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/" }));

import { LineChart, segments } from "./LineChart";
import { LiveDashboard } from "./LiveDashboard";
import { MetricCard } from "./MetricCard";
import { TelemetryHistoryView } from "./TelemetryHistoryView";

beforeEach(() => {
  FakeEventSource.reset();
  vi.stubGlobal("EventSource", FakeEventSource);
});

describe("MetricCard", () => {
  it("shows a value", () => {
    render(<MetricCard label="CPU usage" metric={liveReading().cpu.utilization} format={(v) => `${v} %`} />);
    expect(screen.getByRole("region", { name: "CPU usage" })).toHaveTextContent("12.5 %");
  });

  it("shows an unavailable metric with its reason, never as zero", () => {
    render(<MetricCard label="CPU usage" metric={unavailableMetric("percent", "TEST_FIXTURE: AccessDenied")}
      format={(v) => `${v} %`} meterColor="red" />);
    const card = screen.getByRole("region", { name: "CPU usage" });
    expect(card).toHaveTextContent("Unavailable");
    expect(card).toHaveTextContent("TEST_FIXTURE: AccessDenied");
    expect(card).not.toHaveTextContent(/\b0\b/);
  });

  it("says it is waiting before the first reading", () => {
    render(<MetricCard label="Uptime" metric={null} format={String} />);
    expect(screen.getByRole("region", { name: "Uptime" })).toHaveTextContent("Waiting");
  });
});

describe("LineChart", () => {
  it("splits series at unavailable readings", () => {
    expect(segments([{ x: 0, y: 1 }, { x: 1, y: null }, { x: 2, y: 3 }, { x: 3, y: 4 }])).toEqual([
      [{ x: 0, y: 1 }],
      [{ x: 2, y: 3 }, { x: 3, y: 4 }],
    ]);
  });

  it("draws a gap instead of a zero and labels the chart", () => {
    const { container } = render(
      <LineChart ariaLabel="TEST chart" formatX={String} yMin={0} yMax={100}
        series={[{ id: "cpu", label: "CPU", color: "red", format: String,
          points: [{ x: 0, y: 10 }, { x: 1, y: 20 }, { x: 2, y: null }, { x: 3, y: 30 }, { x: 4, y: 40 }] }]} />,
    );
    expect(screen.getByRole("img", { name: "TEST chart" })).toBeInTheDocument();
    expect(container.querySelectorAll("polyline")).toHaveLength(2);
  });
});

describe("Dashboard", () => {
  it("shows live readings, the monitoring status and the chart", async () => {
    mockFetch(() => ({ body: streamStatus() }));
    renderWithAuth(<LiveDashboard />);
    expect(screen.getByText("No readings yet")).toBeInTheDocument();
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));

    act(() => FakeEventSource.latest().emit("telemetry", liveReading({ at: "2000-01-01T00:00:00Z", cpu: 12.5 })));
    act(() => FakeEventSource.latest().emit("telemetry", liveReading({ at: "2000-01-01T00:00:02Z", cpu: 30 })));

    expect(screen.getByText("Monitoring status:").parentElement).toHaveTextContent("Monitoring status: Live");
    expect(screen.getByRole("region", { name: "CPU usage" })).toHaveTextContent("30.0 %");
    expect(screen.getByRole("region", { name: "Memory usage" })).toHaveTextContent("75.0 %");
    expect(screen.getByRole("region", { name: "Available memory" })).toHaveTextContent("4.00 GiB");
    expect(screen.getByRole("region", { name: "Logical CPUs" })).toHaveTextContent("8");
    expect(screen.getByRole("region", { name: "Uptime" })).toHaveTextContent("1 h 0 m");
    expect(screen.getByRole("img", { name: /Live CPU and memory usage, 2 readings/ })).toBeInTheDocument();
    expect(screen.getByText("Live · not saved")).toBeInTheDocument();
  });

  it("shows an unavailable sensor as unavailable", async () => {
    mockFetch(() => ({ body: streamStatus() }));
    renderWithAuth(<LiveDashboard />);
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    const reading = liveReading();
    reading.memory.available = unavailableMetric("bytes", "TEST_FIXTURE: not reported");
    act(() => FakeEventSource.latest().emit("telemetry", reading));
    const card = screen.getByRole("region", { name: "Available memory" });
    expect(card).toHaveTextContent("Unavailable");
    expect(card).toHaveTextContent("TEST_FIXTURE: not reported");
  });

  it("explains the emergency stop and does not connect", async () => {
    mockFetch(() => ({ body: streamStatus({ stopped: true }) }));
    renderWithAuth(<LiveDashboard />);
    expect(await screen.findByText("Monitoring stopped")).toBeInTheDocument();
    expect(screen.getByText(/telemetry\/resume/)).toBeInTheDocument();
    expect(FakeEventSource.instances).toHaveLength(0);
    expect(screen.getByRole("button", { name: "Check again" })).toBeInTheDocument();
  });

  it("explains an unreachable backend", async () => {
    mockFetch(() => "network-error");
    renderWithAuth(<LiveDashboard />);
    expect(await screen.findByText("Backend offline")).toBeInTheDocument();
    expect(screen.getByText(/uvicorn aether_api\.main:app/)).toBeInTheDocument();
  });

  it("pausing closes the stream", async () => {
    mockFetch(() => ({ body: streamStatus() }));
    renderWithAuth(<LiveDashboard />);
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    await userEvent.click(screen.getByRole("button", { name: "Pause live updates" }));
    expect(FakeEventSource.latest().readyState).toBe(FakeEventSource.CLOSED);
    expect(screen.getByText("Paused")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Resume live updates" })).toBeInTheDocument();
  });
});

describe("Telemetry history", () => {
  it("lists saved readings, labelled as saved, with unavailable cells", async () => {
    const calls = mockFetch(() => ({
      body: telemetryHistory([savedReading(2, "2000-01-01T00:00:02Z", null), savedReading(1, "2000-01-01T00:00:00Z", 10)]),
    }));
    render(<TelemetryHistoryView />);
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(rows[1]).toHaveTextContent("2000-01-01 00:00:02 UTC");
    expect(rows[1]).toHaveTextContent("Unavailable");
    expect(rows[2]).toHaveTextContent("10.0 %");
    expect(screen.getByText("Saved · not live")).toBeInTheDocument();
    expect(calls[0]).toBe("/api/v1/telemetry/history?limit=100&offset=0");
  });

  it("filters by time range", async () => {
    const calls = mockFetch(() => ({ body: telemetryHistory([]) }));
    render(<TelemetryHistoryView />);
    expect(await screen.findByText("No saved readings in this range")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Range" }), "24h");
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1]).toMatch(/since=/);
  });
});
