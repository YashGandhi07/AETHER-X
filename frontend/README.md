# AETHER X dashboard (`frontend/`)

Next.js 16 (App Router), React 19 and TypeScript 6. A local web dashboard for
the FastAPI backend in `backend/`: live CPU and memory over Server-Sent Events,
saved telemetry history, benchmark experiments, this machine's hardware and
the backend's configuration.

Runtime dependencies are only `next`, `react` and `react-dom`. Charts are
plain SVG and styles are one CSS file of design tokens; there is no UI or
chart library.

## Run it

```bash
# 1. The backend, from the repository root (see backend/README.md)
backend/.venv/bin/uvicorn aether_api.main:app --app-dir backend --host 127.0.0.1 --port 8000

# 2. The dashboard
cd frontend
npm ci
npm run dev          # http://127.0.0.1:3000
```

Optional: `npx next telemetry disable` turns off Next.js's anonymous usage
reporting for your user account (CI sets `NEXT_TELEMETRY_DISABLED=1`).

| Page | Data | Source |
|---|---|---|
| Dashboard `/` | live CPU %, memory %, available memory, logical CPUs, uptime, live chart | `GET /telemetry/stream` (SSE), `GET /telemetry/stream/status` |
| Devices `/devices` | this machine's identity, latest reading, hardware; capability list | `GET /system`, `GET /telemetry/current` (one reading per visit) |
| Benchmarks `/benchmarks` | saved experiments with timing statistics | `GET /benchmarks` |
| Experiment `/benchmarks/{id}` | statistics, every sample, configuration, run, host, engine build | `GET /benchmarks/{id}` |
| Compare `/benchmarks/compare` | two like-for-like experiments side by side, the observed difference, a test of whether these runs differ, and its caveats | `GET /benchmarks`, `GET /benchmarks/compare` |
| Telemetry History `/telemetry` | saved readings (chart and table), time-range filter | `GET /telemetry/history` |
| Settings `/settings` | backend health, stream configuration, emergency-stop commands | `GET /health`, `GET /telemetry/stream/status` |

## Behaviour

* **Real data only.** Every value comes from the backend. An unavailable
  metric is shown as "Unavailable" with the backend's reason and drawn as a
  gap in charts; it is never shown as 0.
* **Live vs saved.** Live data is badged "Live · not saved"; history is
  "Saved · not live" and comes from PostgreSQL. The dashboard never writes.
* **Monitoring status:** Connecting, Live, Reconnecting, Backend offline,
  Monitoring stopped (backend emergency stop), Stream limit reached, Paused.
  Before opening the stream the dashboard reads `/telemetry/stream/status`,
  so it can tell these apart (EventSource cannot see HTTP status codes).
* **Reconnection.** Dropped connections are retried by the browser (the
  server's `retry: 5000`); an offline backend, a full stream limit or a
  server shutdown are retried after 2, 5, 10, then every 30 s. Streams the
  server rotates after an hour reconnect at once. An emergency stop is never
  retried automatically: the page explains how to resume and offers "Check
  again".
* **No background sampling.** The stream (and so the backend's shared
  sampler) is open only while the dashboard is on screen and not paused.
  Leaving the page or pressing "Pause live updates" closes it.
* **Signing in.** `/login` signs the owner in (create the account first with
  `python -m aether_api.manage create-owner`; there is no default one). The
  session is an HttpOnly cookie the page never sees. The CSRF token comes only
  from sign-in or "Unlock changes" (both need the password), is kept in page
  memory only and is sent as `X-CSRF-Token` on every write. After a reload
  the dashboard still reads everything; changes ask for the password once.
  Open the dashboard at `http://127.0.0.1:3000`: from `localhost:3000` the
  API's cookie is cross-site and sign-in does not stick.
* **Only working controls.** Signed out, the dashboard only reads. Signed in,
  it offers what the backend authorizes: the emergency stop and resume,
  device pairing (with the code the device displays), revocation (after a
  confirmation) and sign out. The Actions page is read-only. Benchmarks and
  recordings are still started from the command line. Remote desktop, game
  streaming, power management, GPU telemetry and iPhone access are listed as
  "Coming later" with no buttons.
* **Device status.** Online means an authenticated heartbeat in the last 90 s;
  stale means heartbeats were missed (up to 10 minutes); offline is explained
  by its reason (the agent said it stopped, never connected, or no recent
  contact) and never as "off". Each device shows the OS, CPU, memory and
  capabilities its agent reported, labelled "not verified"; anything not
  reported says so (the agent does not detect GPUs, so none is shown). Wake,
  Restart and Remote desktop are shown disabled: not available yet. While
  a pairing code waits for its device, the page checks for the claim every
  5 s (a database read, no hardware sampling).

## Security

* `npm run dev` and `npm run start` listen on **127.0.0.1 only**.
* The browser calls the backend directly (no Next.js proxy), so the backend's
  localhost and `Origin` checks still apply to every request. A proxy would
  make every request look local.
* Requests include credentials (the session cookie) only towards the API
  origin, which allows exactly the configured dashboard origins. See
  [`backend/SECURITY.md`](../backend/SECURITY.md) for the full model.
* `NEXT_PUBLIC_AETHER_API_URL` (default `http://127.0.0.1:8000`, see
  `.env.example`) must stay a loopback address.
* Response headers: a Content-Security-Policy that allows connections only to
  the app itself and the API origin, `frame-ancestors 'none'`, `nosniff`,
  `no-referrer`, and camera/microphone/location disabled.

## Checks

```bash
npm run lint        # ESLint (next/core-web-vitals + TypeScript rules), zero warnings allowed
npm run typecheck   # tsc --noEmit, strict
npm test            # Vitest + Testing Library (unit and page integration tests)
npm run build       # production build
npm run test:e2e    # Playwright against the production build (desktop + iPhone 13 viewports)
```

All tests use **TEST FIXTURES** (`src/test/fixtures.ts`, values marked
`TEST_FIXTURE`): unit tests mock `fetch` and `EventSource`; browser tests
intercept requests to the API. No test needs or loads the real backend.
Playwright uses your installed Google Chrome locally and its own Chromium in
CI.

## Layout

```
src/app/          routes (thin server components that set page titles)
src/components/   page views and shared UI (AppShell, MetricCard, LineChart, states)
src/lib/          API client and types, formatting, data hooks (useApi, useTelemetryStream)
src/test/         test fixtures and fakes
e2e/              Playwright tests and the intercepted fake backend
```
