// TEST FIXTURES for browser tests: a fake NORTHFLINT backend served through
// Playwright request interception. Values are synthetic, not measurements.
import type { Page } from "@playwright/test";

import {
  benchmarkComparison,
  comparableHistory,
  action,
  benchmarkHistory,
  pairing,
  registeredDevice,
  experiment,
  health,
  liveReading,
  savedReading,
  streamStatus,
  systemInfo,
  telemetryHistory,
} from "../src/test/fixtures";

const API = "http://127.0.0.1:8000/api/v1";
const CSRF = "TEST_FIXTURE-csrf";

function sse(readings: ReturnType<typeof liveReading>[]): string {
  return "retry: 5000\n\n" + readings
    .map((r, i) => `id: ${i + 1}\nevent: telemetry\ndata: ${JSON.stringify(r)}\n\n`)
    .join("");
}

export interface FakeBackendOptions {
  stopped?: boolean;
  offline?: boolean;
  /** Start signed in (otherwise sign in through the login form with any password but "wrong"). */
  signedIn?: boolean;
  ownerInitialized?: boolean;
  /** Serve two like-for-like experiments, so a comparison can be made. */
  comparableExperiments?: boolean;
}

export async function fakeBackend(page: Page, options: FakeBackendOptions = {}) {
  let signedIn = !!options.signedIn;
  // Like the real backend: the token comes only from login and unlock, never from GET /auth/session.
  const session = (csrf: string | null = null) => signedIn
    ? { owner_initialized: true, authenticated: true, username: "fixture_owner", expires_at_utc: "2000-01-01T02:00:00.000000Z",
        absolute_expires_at_utc: "2000-01-01T12:00:00.000000Z", csrf_token: csrf }
    : { owner_initialized: options.ownerInitialized ?? true, authenticated: false, username: null, expires_at_utc: null,
        absolute_expires_at_utc: null, csrf_token: null };

  await page.route(`${API}/**`, async (route) => {
    if (options.offline) return route.abort("connectionrefused");
    const request = route.request();
    // Credentialed CORS, like the real backend: the exact origin, never "*".
    const cors = {
      "Access-Control-Allow-Origin": request.headers()["origin"] ?? "",
      "Access-Control-Allow-Credentials": "true",
      Vary: "Origin",
    };
    if (request.method() === "OPTIONS") {
      return route.fulfill({ status: 200, headers: { ...cors, "Access-Control-Allow-Methods": "GET, POST",
        "Access-Control-Allow-Headers": "Content-Type, X-CSRF-Token, Idempotency-Key, X-Request-ID" } });
    }
    const url = new URL(request.url());
    const path = url.pathname.replace("/api/v1", "");
    const json = (body: unknown, status = 200) => route.fulfill({ status, json: body, headers: cors });
    const needsSession = path.startsWith("/devices") || path.startsWith("/actions") || path === "/auth/logout";
    if (needsSession && !signedIn) return json({ error: { code: "authentication_required", message: "Sign in." } }, 401);
    const tokenFree = ["/auth/login", "/auth/unlock", "/auth/logout"];
    if (request.method() === "POST" && !tokenFree.includes(path) && request.headers()["x-csrf-token"] !== CSRF) {
      return json({ error: { code: "csrf_failed", message: "TEST_FIXTURE: missing CSRF token" } }, 403);
    }

    if (path === "/auth/session") return json(session());
    if (path === "/auth/login") {
      const body = request.postDataJSON() as { password?: string };
      if (body.password === "wrong") return json({ error: { code: "invalid_credentials", message: "x" } }, 401);
      signedIn = true;
      return json(session(CSRF));
    }
    if (path === "/auth/unlock") {
      if (!signedIn) return json({ error: { code: "authentication_required", message: "Sign in." } }, 401);
      const body = request.postDataJSON() as { password?: string };
      if (body.password === "wrong") return json({ error: { code: "reauthentication_failed", message: "x" } }, 403);
      return json(session(CSRF));
    }
    if (path === "/auth/logout") {
      signedIn = false;
      return route.fulfill({ status: 204, headers: cors });
    }
    if (path === "/devices") {
      return json({ items: [registeredDevice(), registeredDevice({ id: "d2", name: "TEST_FIXTURE offline PC", status: "offline",
        connectivity: { status: "offline", last_verified_contact_utc: "2000-01-01T00:00:00.000000Z", window_s: 90, stale_after_s: 600 } })] });
    }
    if (path === "/devices/pairings" && request.method() === "POST") {
      return json({ pairing: pairing({ name: "TEST_FIXTURE new" }), pairing_code: "ABCD-EFGH-JKMN" }, 201);
    }
    if (path === "/devices/pairings") return json({ items: [] });
    if (path === "/actions/types") {
      return json({ items: [
        { type: "device.ping", title: "Ping", description: "TEST_FIXTURE", available: true, sensitive: false },
        { type: "power.shutdown", title: "Shut the device down", description: "Coming later; not available.", available: false, sensitive: null },
      ] });
    }
    if (path === "/actions") return json({ items: [action()], total: 1, limit: 20, offset: 0 });
    if (path.startsWith("/actions/")) return json({ action: action(), audit: [] });

    if (path === "/telemetry/stream/status") return json(streamStatus({ stopped: !!options.stopped }));
    if (path === "/telemetry/stream") {
      const now = Date.now();
      return route.fulfill({
        status: 200,
        headers: { ...cors, "Content-Type": "text/event-stream", "Cache-Control": "no-cache" },
        body: sse([0, 1, 2].map((i) => liveReading({ at: new Date(now - (2 - i) * 2000).toISOString(), cpu: 10 + i * 5 }))),
      });
    }
    if (path === "/telemetry/current") return json(liveReading());
    if (path === "/telemetry/history") {
      return json(telemetryHistory([savedReading(2, "2000-01-01T00:00:02Z"), savedReading(1, "2000-01-01T00:00:00Z", null)]));
    }
    if (path === "/benchmarks") return json(options.comparableExperiments ? comparableHistory() : benchmarkHistory());
    if (path === "/benchmarks/compare") return json(benchmarkComparison());
    if (path.startsWith("/benchmarks/")) return json(experiment);
    if (path === "/system") return json(systemInfo);
    if (path === "/health") return json(health);
    return json({ error: { code: "not_found", message: "TEST_FIXTURE: unknown" } }, 404);
  });
}
