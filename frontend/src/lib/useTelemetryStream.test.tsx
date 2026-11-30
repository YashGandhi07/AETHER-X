import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeEventSource } from "@/test/fakes";
import { liveReading, streamStatus } from "@/test/fixtures";
import type { StreamStatus } from "./types";

import { MAX_POINTS, useTelemetryStream } from "./useTelemetryStream";

function setup(status: () => Promise<StreamStatus> = async () => streamStatus()) {
  const loadStatus = vi.fn(status);
  const hook = renderHook(() =>
    useTelemetryStream({ createEventSource: (url) => new FakeEventSource(url) as unknown as EventSource, loadStatus }),
  );
  return { ...hook, loadStatus };
}

beforeEach(() => {
  FakeEventSource.reset();
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => vi.useRealTimers());

describe("useTelemetryStream", () => {
  it("checks the backend, opens the stream and charts readings", async () => {
    const { result } = setup();
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    expect(FakeEventSource.latest().url).toBe("http://127.0.0.1:8000/api/v1/telemetry/stream");

    act(() => FakeEventSource.latest().emit("telemetry", liveReading({ at: "2000-01-01T00:00:00Z", cpu: 10 })));
    act(() => FakeEventSource.latest().emit("telemetry", liveReading({ at: "2000-01-01T00:00:02Z", cpu: 20 })));

    expect(result.current.state).toBe("live");
    expect(result.current.points.map((p) => p.cpu)).toEqual([10, 20]);
    expect(result.current.latest?.cpu.utilization.value).toBe(20);
  });

  it("charts an unavailable reading as a gap, not zero", async () => {
    const { result } = setup();
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    act(() => FakeEventSource.latest().emit("telemetry", liveReading({ cpu: null })));
    expect(result.current.points[0]).toMatchObject({ cpu: null, memory: 75 });
  });

  it("keeps a replayed reading once and caps the history", async () => {
    const { result } = setup();
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    const source = FakeEventSource.latest();
    act(() => {
      source.emit("telemetry", liveReading({ at: "2000-01-01T00:00:00Z" }));
      source.emit("telemetry", liveReading({ at: "2000-01-01T00:00:00Z" })); // replay after a reconnect
    });
    expect(result.current.points).toHaveLength(1);
    act(() => {
      for (let i = 1; i <= MAX_POINTS + 10; i++) {
        source.emit("telemetry", liveReading({ at: new Date(Date.UTC(2000, 0, 1, 0, 0, i * 2)).toISOString() }));
      }
    });
    expect(result.current.points).toHaveLength(MAX_POINTS);
  });

  it("does not open a stream while the emergency stop is in effect", async () => {
    const { result, loadStatus } = setup(async () => streamStatus({ stopped: true }));
    await waitFor(() => expect(result.current.state).toBe("stopped"));
    expect(FakeEventSource.instances).toHaveLength(0);
    await new Promise((r) => setTimeout(r, 50));
    expect(loadStatus).toHaveBeenCalledTimes(1); // never retried on its own
  });

  it("closes the stream on an emergency stop and stays stopped", async () => {
    const { result } = setup();
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    const source = FakeEventSource.latest();
    act(() => source.emit("end", { reason: "emergency_stop" }));
    expect(result.current.state).toBe("stopped");
    expect(source.readyState).toBe(FakeEventSource.CLOSED);
  });

  it("goes offline and retries when the backend is unreachable", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let reachable = false;
    const { result, loadStatus } = setup(async () => {
      if (!reachable) throw new TypeError("Failed to fetch");
      return streamStatus();
    });
    await waitFor(() => expect(result.current.state).toBe("offline"));
    reachable = true;
    await act(async () => { await vi.advanceTimersByTimeAsync(2_100); });
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    expect(loadStatus).toHaveBeenCalledTimes(2);
  });

  it("reconnects after the backend shuts down", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { result } = setup();
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    act(() => FakeEventSource.latest().emit("end", { reason: "shutdown" }));
    expect(result.current.state).toBe("offline");
    await act(async () => { await vi.advanceTimersByTimeAsync(2_100); });
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(2));
  });

  it("reports a dropped connection as reconnecting", async () => {
    const { result } = setup();
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    act(() => FakeEventSource.latest().emit("telemetry", liveReading()));
    act(() => FakeEventSource.latest().fail(false));
    expect(result.current.state).toBe("reconnecting");
  });

  it("waits instead of opening a stream when every slot is taken", async () => {
    const { result } = setup(async () => streamStatus({ subscribers: 4, max_subscribers: 4 }));
    await waitFor(() => expect(result.current.state).toBe("busy"));
    expect(FakeEventSource.instances).toHaveLength(0);
  });

  it("closes the stream when paused and on unmount", async () => {
    const { result, unmount } = setup();
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    act(() => result.current.pause());
    expect(result.current.state).toBe("paused");
    expect(FakeEventSource.instances[0]!.readyState).toBe(FakeEventSource.CLOSED);

    act(() => result.current.resume());
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(2));
    unmount();
    expect(FakeEventSource.instances[1]!.readyState).toBe(FakeEventSource.CLOSED);
  });
});
