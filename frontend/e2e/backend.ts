// TEST FIXTURES for browser tests: a fake AETHER X backend served through
// Playwright request interception. Values are synthetic, not measurements.
import type { Page } from "@playwright/test";

import {
  benchmarkHistory,
  experiment,
  health,
  liveReading,
  savedReading,
  streamStatus,
  systemInfo,
  telemetryHistory,
} from "../src/test/fixtures";

const API = "http://127.0.0.1:8000/api/v1";
const CORS = { "Access-Control-Allow-Origin": "*" };

function sse(readings: ReturnType<typeof liveReading>[]): string {
  return "retry: 5000\n\n" + readings
    .map((r, i) => `id: ${i + 1}\nevent: telemetry\ndata: ${JSON.stringify(r)}\n\n`)
    .join("");
}

export async function fakeBackend(page: Page, options: { stopped?: boolean; offline?: boolean } = {}) {
  await page.route(`${API}/**`, async (route) => {
    if (options.offline) return route.abort("connectionrefused");
    const url = new URL(route.request().url());
    const path = url.pathname.replace("/api/v1", "");
    const json = (body: unknown) => route.fulfill({ status: 200, json: body, headers: CORS });
    if (path === "/telemetry/stream/status") return json(streamStatus({ stopped: !!options.stopped }));
    if (path === "/telemetry/stream") {
      const now = Date.now();
      return route.fulfill({
        status: 200,
        headers: { ...CORS, "Content-Type": "text/event-stream", "Cache-Control": "no-cache" },
        body: sse([0, 1, 2].map((i) => liveReading({ at: new Date(now - (2 - i) * 2000).toISOString(), cpu: 10 + i * 5 }))),
      });
    }
    if (path === "/telemetry/current") return json(liveReading());
    if (path === "/telemetry/history") {
      return json(telemetryHistory([savedReading(2, "2000-01-01T00:00:02Z"), savedReading(1, "2000-01-01T00:00:00Z", null)]));
    }
    if (path === "/benchmarks") return json(benchmarkHistory());
    if (path.startsWith("/benchmarks/")) return json(experiment);
    if (path === "/system") return json(systemInfo);
    if (path === "/health") return json(health);
    return route.fulfill({ status: 404, json: { error: { code: "not_found", message: "TEST_FIXTURE: unknown" } } });
  });
}
