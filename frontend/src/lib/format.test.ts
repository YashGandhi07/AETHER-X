import { describe, expect, it } from "vitest";

import { liveReading, unavailableMetric } from "@/test/fixtures";

import { formatBytes, formatDuration, formatMs, formatUtc, metricText, metricValue, workloadLabel } from "./format";

describe("formatters", () => {
  it("formats bytes in binary units", () => {
    expect(formatBytes(16 * 1024 ** 3)).toBe("16.00 GiB");
    expect(formatBytes(5 * 1024 ** 2)).toBe("5.0 MiB");
    expect(formatBytes(512)).toBe("512 B");
  });

  it("formats uptime as days, hours and minutes", () => {
    expect(formatDuration(42)).toBe("42 s");
    expect(formatDuration(3 * 3600 + 120)).toBe("3 h 2 m");
    expect(formatDuration(2 * 86400 + 60)).toBe("2 d 0 h 1 m");
  });

  it("keeps sub-millisecond benchmark precision", () => {
    expect(formatMs(0.40052075)).toBe("0.4005 ms");
    expect(formatMs(0.004)).toBe("4.00 µs");
    expect(formatMs(25.123)).toBe("25.12 ms");
  });

  it("shows timestamps in UTC", () => {
    expect(formatUtc("2026-11-13T03:45:35.657164Z")).toBe("2026-11-13 03:45:35 UTC");
  });

  it("names known workloads and passes unknown ones through", () => {
    expect(workloadLabel("vector_add_parallel")).toBe("Vector add (parallel)");
    expect(workloadLabel("something_new")).toBe("something_new");
  });
});

describe("unavailable metrics", () => {
  it("are never turned into zero", () => {
    const missing = unavailableMetric("percent");
    expect(metricText(missing, String)).toBeNull();
    expect(metricValue(missing)).toBeNull();
  });

  it("a measured zero stays zero", () => {
    const zero = liveReading({ cpu: 0 }).cpu.utilization;
    expect(metricValue(zero)).toBe(0);
    expect(metricText(zero, (v) => `${v} %`)).toBe("0 %");
  });
});
