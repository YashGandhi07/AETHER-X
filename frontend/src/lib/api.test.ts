import { describe, expect, it } from "vitest";

import { FIXTURE_EXPERIMENT_ID, health, systemInfo } from "@/test/fixtures";
import { mockFetch } from "@/test/fakes";

import { api, ApiError, isExperimentId } from "./api";

describe("api client", () => {
  it("returns parsed JSON from the v1 API", async () => {
    const calls = mockFetch(() => ({ body: health }));
    await expect(api.health()).resolves.toEqual(health);
    expect(calls).toEqual(["/api/v1/health"]);
  });

  it("maps the backend's error body to an ApiError", async () => {
    mockFetch(() => ({ status: 503, body: { error: { code: "telemetry_stopped", message: "Stopped." } } }));
    const error = await api.currentTelemetry().catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 503, code: "telemetry_stopped", message: "Stopped.", unreachable: false });
  });

  it("reports an unreachable backend as status 0", async () => {
    mockFetch(() => "network-error");
    const error = (await api.system().catch((e: unknown) => e)) as ApiError;
    expect(error.unreachable).toBe(true);
    expect(error.code).toBe("backend_unreachable");
  });

  it("builds history queries with only the given filters", async () => {
    const calls = mockFetch(() => ({ body: systemInfo }));
    await api.telemetryHistory({ limit: 100, offset: 200, since: "2026-01-01T00:00:00.000Z" });
    expect(calls[0]).toBe("/api/v1/telemetry/history?limit=100&offset=200&since=2026-01-01T00%3A00%3A00.000Z");
  });

  it("accepts only UUIDs as experiment ids", () => {
    expect(isExperimentId(FIXTURE_EXPERIMENT_ID)).toBe(true);
    expect(isExperimentId("../run")).toBe(false);
    expect(isExperimentId("")).toBe(false);
  });
});
