// Sign-in, registered devices, pairing, actions and the emergency stop, with
// the backend replaced by TEST FIXTURES (fetch mock) and a fixed sign-in state.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import { renderWithAuth, SIGNED_IN, SIGNED_IN_LOCKED, SIGNED_OUT } from "@/test/auth";
import { FakeEventSource, mockFetch } from "@/test/fakes";
import { action, pairing, registeredDevice, streamStatus } from "@/test/fixtures";

const push = vi.fn();
vi.mock("next/navigation", () => ({ usePathname: () => "/devices", useRouter: () => ({ push }) }));

import { ActionsView } from "./ActionsView";
import { AppShell } from "./AppShell";
import { LiveDashboard } from "./LiveDashboard";
import { LoginView, safeNext } from "./LoginView";
import { RegisteredDevices } from "./RegisteredDevices";

const CSRF = SIGNED_IN.csrf_token!;

beforeEach(() => {
  push.mockReset();
  FakeEventSource.reset();
  vi.stubGlobal("EventSource", FakeEventSource);
});

describe("LoginView", () => {
  it("explains how to create the owner when none exists, and offers no form", () => {
    renderWithAuth(<LoginView />, { ...SIGNED_OUT, owner_initialized: false });
    expect(screen.getByText("No owner account yet")).toBeInTheDocument();
    expect(screen.getByText(/aether_api\.manage create-owner/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
  });

  it("signs in and goes to the devices page", async () => {
    const { auth } = renderWithAuth(<LoginView />);
    await userEvent.type(screen.getByLabelText("Username"), "  fixture_owner ");
    await userEvent.type(screen.getByLabelText("Password"), "TEST_FIXTURE password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(auth.login).toHaveBeenCalledWith("fixture_owner", "TEST_FIXTURE password");
    await waitFor(() => expect(push).toHaveBeenCalledWith("/devices"));
  });

  it("shows a safe message and clears the password on failure", async () => {
    const login = vi.fn(async () => { throw new ApiError(401, "invalid_credentials", "server text"); });
    renderWithAuth(<LoginView />, SIGNED_OUT, { login });
    await userEvent.type(screen.getByLabelText("Username"), "fixture_owner");
    await userEvent.type(screen.getByLabelText("Password"), "TEST_FIXTURE wrong");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The username or password is incorrect.");
    expect(screen.getByLabelText("Password")).toHaveValue("");
    expect(push).not.toHaveBeenCalled();
  });

  it("explains rate limiting", async () => {
    const login = vi.fn(async () => { throw new ApiError(429, "rate_limited", "x"); });
    renderWithAuth(<LoginView />, SIGNED_OUT, { login });
    await userEvent.type(screen.getByLabelText("Username"), "fixture_owner");
    await userEvent.type(screen.getByLabelText("Password"), "p");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Too many failed attempts/);
  });

  it("only follows same-site paths after sign-in", () => {
    expect(safeNext("/actions")).toBe("/actions");
    for (const unsafe of [null, "https://evil.example", "//evil.example", "/\\evil.example", "javascript:alert(1)"]) {
      expect(safeNext(unsafe)).toBe("/devices");
    }
  });
});

describe("RegisteredDevices", () => {
  it("shows statuses without claiming that an unreachable device is off", async () => {
    mockFetch((url) => url.pathname.endsWith("/pairings") ? { body: { items: [] } } : {
      body: {
        items: [
          registeredDevice(),
          registeredDevice({ id: "d2", name: "TEST_FIXTURE offline", status: "offline",
            connectivity: { status: "offline", last_verified_contact_utc: "2000-01-01T00:00:00.000000Z", window_s: 90, stale_after_s: 600 } }),
          registeredDevice({ id: "d3", name: "TEST_FIXTURE pending", status: "pending", registration: "pending",
            connectivity: { status: "not_applicable", last_verified_contact_utc: null, window_s: 90, stale_after_s: 600 }, last_reported: null }),
          registeredDevice({ id: "d4", name: "TEST_FIXTURE revoked", status: "revoked", registration: "revoked",
            revoked_at_utc: "2000-01-01T00:05:00.000000Z", revoked_reason: "revoked_by_owner", last_reported: null }),
          registeredDevice({ id: "d5", name: "TEST_FIXTURE stale", status: "stale",
            connectivity: { status: "stale", last_verified_contact_utc: "2000-01-01T00:00:00.000000Z", window_s: 90, stale_after_s: 600 } }),
          registeredDevice({ id: "d6", name: "TEST_FIXTURE stopped", status: "offline",
            connectivity: { status: "offline", reason: "agent_stopped", agent_stopped_at_utc: "2000-01-01T00:02:00.000000Z",
              last_verified_contact_utc: "2000-01-01T00:01:00.000000Z", window_s: 90, stale_after_s: 600 } }),
          registeredDevice({ id: "d7", name: "TEST_FIXTURE never", status: "offline", last_reported: null,
            connectivity: { status: "offline", reason: "never_connected", last_verified_contact_utc: null, window_s: 90, stale_after_s: 600 } }),
        ],
      },
    });
    renderWithAuth(<RegisteredDevices />, SIGNED_IN);
    const item = async (name: string) => (await screen.findByRole("heading", { name })).closest("li")!;
    expect(await item("TEST_FIXTURE desktop")).toHaveTextContent(/Online.*Verified contact/);
    const online = await item("TEST_FIXTURE desktop");
    expect(online).toHaveTextContent("Last successful heartbeat 2000-01-01 00:00:30 UTC");
    expect(online).toHaveTextContent("(not verified)");
    // Exactly what the agent reported, and nothing it did not.
    expect(online).toHaveTextContent(/Windows · TEST_FIXTURE OS 1 · fixture64/);
    expect(online).toHaveTextContent(/TEST_FIXTURE CPU · 8 logical · 4 physical/);
    expect(online).toHaveTextContent("16.00 GiB");
    expect(online).toHaveTextContent(/GPUNot reported/);
    expect(online).toHaveTextContent("heartbeat, telemetry.cpu, telemetry.memory");
    // Future controls are visible but disabled.
    for (const label of ["Wake", "Restart", "Remote desktop"]) {
      expect(within(online).getByRole("button", { name: label })).toBeDisabled();
    }
    expect(await item("TEST_FIXTURE stale")).toHaveTextContent(/Stale.*may be reconnecting.*offline after 10 minutes/);
    expect(await item("TEST_FIXTURE stopped")).toHaveTextContent(/Offline.*agent said it was stopping at 2000-01-01 00:02:00 UTC/);
    const never = await item("TEST_FIXTURE never");
    expect(never).toHaveTextContent(/has not sent a heartbeat yet/);
    expect(never).toHaveTextContent(/CPUNot reported.*MemoryNot reported/);
    const offline = await item("TEST_FIXTURE offline");
    expect(offline).toHaveTextContent("Offline");
    expect(offline).toHaveTextContent("Power state unknown");
    expect(offline).not.toHaveTextContent(/powered off|shut down/i);
    expect(await item("TEST_FIXTURE pending")).toHaveTextContent("Awaiting approval");
    const revoked = await item("TEST_FIXTURE revoked");
    expect(revoked).toHaveTextContent(/Revoked.*revoked by owner/);
    expect(within(revoked).queryByRole("button", { name: /Revoke/ })).not.toBeInTheDocument();
  });

  it("creates a pairing with the CSRF token and shows the code once", async () => {
    const calls = mockFetch((url, request) => {
      if (request.method === "POST") return { status: 201, body: { pairing: pairing({ name: "Gaming PC" }), pairing_code: "ABCD-EFGH-JKMN" } };
      return { body: { items: [] } };
    });
    renderWithAuth(<RegisteredDevices />, SIGNED_IN);
    await userEvent.type(await screen.findByLabelText("Device name"), "Gaming PC");
    await userEvent.click(screen.getByRole("button", { name: "Create pairing code" }));
    expect(await screen.findByText("ABCD-EFGH-JKMN")).toBeInTheDocument();
    const post = calls.requests.find((r) => r.method === "POST")!;
    expect(post.path).toBe("/api/v1/devices/pairings");
    expect(post.headers["X-CSRF-Token"]).toBe(CSRF);
    expect(post.credentials).toBe("include");
    expect(post.body).toEqual({ name: "Gaming PC", platform: "windows" });
    await userEvent.click(screen.getByRole("button", { name: "Hide code" }));
    expect(screen.queryByText("ABCD-EFGH-JKMN")).not.toBeInTheDocument();
  });

  it("approves a claimed pairing only with the 6-digit code from the device", async () => {
    const claimed = pairing({ state: "awaiting_approval", claimed_at_utc: "2000-01-01T00:01:00.000000Z",
      approval_expires_at_utc: "2000-01-01T00:11:00.000000Z", device_id: "d9" });
    const calls = mockFetch((url, request) => {
      if (request.method === "POST") return { body: registeredDevice() };
      return { body: { items: url.pathname.endsWith("/pairings") ? [claimed] : [] } };
    });
    renderWithAuth(<RegisteredDevices />, SIGNED_IN);
    const input = await screen.findByLabelText("Code shown on the device");
    const approve = screen.getByRole("button", { name: "Approve" });
    expect(approve).toBeDisabled();
    await userEvent.type(input, "12a3456");                   // non-digits are dropped
    expect(input).toHaveValue("123456");
    await userEvent.click(approve);
    await waitFor(() => expect(calls.requests.some((r) => r.method === "POST")).toBe(true));
    const post = calls.requests.find((r) => r.method === "POST")!;
    expect(post.path).toBe(`/api/v1/devices/pairings/${claimed.id}/approve`);
    expect(post.body).toEqual({ confirmation_code: "123456" });
    expect(post.headers["X-CSRF-Token"]).toBe(CSRF);
  });

  it("revokes only after an explicit confirmation", async () => {
    const calls = mockFetch((url, request) => request.method === "POST"
      ? { body: registeredDevice({ status: "revoked", registration: "revoked" }) }
      : { body: { items: url.pathname.endsWith("/pairings") ? [] : [registeredDevice()] } });
    renderWithAuth(<RegisteredDevices />, SIGNED_IN);
    await userEvent.click(await screen.findByRole("button", { name: "Revoke…" }));
    expect(calls.requests.filter((r) => r.method === "POST")).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    expect(calls.requests.filter((r) => r.method === "POST")).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "Revoke…" }));
    await userEvent.click(within(screen.getByRole("group", { name: /Confirm revoking/ })).getByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(calls.requests.filter((r) => r.method === "POST")).toHaveLength(1));
    expect(calls.requests.find((r) => r.method === "POST")!.path).toBe(`/api/v1/devices/${registeredDevice().id}/revoke`);
  });

  it("looks for the claim while a code waits, without resetting what is typed", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let claimed = false;
      const claimedPairing = pairing({ state: "awaiting_approval", claimed_at_utc: "2000-01-01T00:01:00.000000Z",
        approval_expires_at_utc: "2000-01-01T00:11:00.000000Z", device_id: "d9" });
      const calls = mockFetch((url) => ({ body: { items: url.pathname.endsWith("/pairings")
        ? [claimed ? claimedPairing : pairing()] : [] } }));
      renderWithAuth(<RegisteredDevices />, SIGNED_IN);
      expect(await screen.findByText("Waiting for the device")).toBeInTheDocument();
      await userEvent.type(screen.getByLabelText("Device name"), "half typed");
      const before = calls.filter((c) => c.endsWith("/pairings")).length;
      claimed = true;
      await vi.advanceTimersByTimeAsync(5000);
      expect(await screen.findByLabelText("Code shown on the device")).toBeInTheDocument();
      expect(calls.filter((c) => c.endsWith("/pairings")).length).toBeGreaterThan(before);
      expect(screen.getByLabelText("Device name")).toHaveValue("half typed");
      // Once nothing waits for a device, polling stops.
      const settled = calls.length;
      await vi.advanceTimersByTimeAsync(15000);
      expect(calls.length).toBe(settled);
    } finally {
      vi.useRealTimers();
    }
  });

  it("after a reload shows devices but asks for the password before any change", async () => {
    const claimed = pairing({ state: "awaiting_approval", claimed_at_utc: "2000-01-01T00:01:00.000000Z",
      approval_expires_at_utc: "2000-01-01T00:11:00.000000Z", device_id: "d9" });
    const calls = mockFetch((url) => ({ body: { items: url.pathname.endsWith("/pairings") ? [claimed] : [registeredDevice()] } }));
    const { auth } = renderWithAuth(<RegisteredDevices />, SIGNED_IN_LOCKED);
    expect(await screen.findByRole("heading", { name: "TEST_FIXTURE desktop" })).toBeInTheDocument();
    for (const name of [/Revoke/, "Approve", "Reject", "Create pairing code"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(screen.getByText(/Unlock changes below to approve or reject it/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText(/Password to pair/), "TEST_FIXTURE password");
    await userEvent.click(screen.getByRole("button", { name: "Unlock changes" }));
    expect(auth.unlock).toHaveBeenCalledWith("TEST_FIXTURE password");
    expect(calls.requests.every((r) => r.method === "GET")).toBe(true);
  });

  it("explains a wrong password when unlocking", async () => {
    mockFetch(() => ({ body: { items: [] } }));
    renderWithAuth(<RegisteredDevices />, SIGNED_IN_LOCKED, {
      unlock: vi.fn(async () => { throw new ApiError(403, "reauthentication_failed", "x"); }) });
    await userEvent.type(await screen.findByLabelText(/Password to pair/), "TEST_FIXTURE wrong");
    await userEvent.click(screen.getByRole("button", { name: "Unlock changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The password is incorrect.");
    expect(screen.getByLabelText(/Password to pair/)).toHaveValue("");
  });

  it("tells the owner when the session ended", async () => {
    mockFetch(() => ({ status: 401, body: { error: { code: "authentication_required", message: "x" } } }));
    renderWithAuth(<RegisteredDevices />, SIGNED_IN);
    expect(await screen.findByRole("heading", { name: "Your session ended" })).toBeInTheDocument();
  });

  it("shows NVIDIA GPU readings exactly as reported, leaving out what the driver did not give", async () => {
    const base = registeredDevice().last_reported!;
    mockFetch((url) => url.pathname.endsWith("/pairings") ? { body: { items: [] } } : {
      body: { items: [registeredDevice({ last_reported: { ...base,
        capabilities: [...base.capabilities!, "telemetry.gpu"],
        gpus: [
          { vendor: "nvidia", name: "TEST_FIXTURE GPU", memory_total_bytes: 8 * 1024 ** 3, memory_free_bytes: 6 * 1024 ** 3,
            utilization_percent: 12, temperature_c: 45, power_draw_w: 30.25 },
          { vendor: "nvidia", name: "TEST_FIXTURE laptop GPU", memory_total_bytes: 4 * 1024 ** 3 },
        ] } })] },
    });
    renderWithAuth(<RegisteredDevices />, SIGNED_IN);
    const item = (await screen.findByRole("heading", { name: "TEST_FIXTURE desktop" })).closest("li")!;
    expect(item).toHaveTextContent("TEST_FIXTURE GPU · 8.00 GiB VRAM (6.00 GiB free) · 12.0 % busy · 45 °C · 30.3 W");
    expect(item).toHaveTextContent(/TEST_FIXTURE laptop GPU · 4\.00 GiB VRAM(?! \()/);
    expect(item).not.toHaveTextContent(/laptop GPU · 4\.00 GiB VRAM · /);
  });
});

describe("ActionsView", () => {
  it("asks to sign in and requests nothing when signed out", () => {
    const calls = mockFetch(() => ({ body: {} }));
    renderWithAuth(<ActionsView />);
    expect(screen.getByRole("heading", { name: "Sign in to see actions" })).toBeInTheDocument();
    expect(calls).toHaveLength(0);
  });

  it("lists actions read-only with their audit trail", async () => {
    const calls = mockFetch((url) => {
      if (url.pathname.endsWith("/actions/types")) {
        return { body: { items: [
          { type: "monitoring.pause", title: "Pause monitoring", description: "x", available: true, sensitive: true },
          { type: "power.shutdown", title: "Shut the device down", description: "Coming later", available: false, sensitive: null },
        ] } };
      }
      if (url.pathname.endsWith("/devices")) return { body: { items: [registeredDevice()] } };
      if (url.pathname.endsWith(`/actions/${action().id}`)) {
        return { body: { action: action(), audit: [{ id: 1, occurred_at_utc: "2000-01-01T00:01:00.000000Z",
          actor: "owner:fixture_owner", event: "action.requested", outcome: "success", details: { type: "monitoring.pause" } }] } };
      }
      return { body: { items: [action()], total: 1, limit: 20, offset: 0 } };
    });
    renderWithAuth(<ActionsView />, SIGNED_IN);
    const item = (await screen.findByText("Awaiting approval", { selector: ".badge" })).closest("li")!;
    expect(item).toHaveTextContent("monitoring.pause on TEST_FIXTURE desktop");
    expect(item).toHaveTextContent("Needed (sensitive)");
    await userEvent.click(within(item).getByRole("button", { name: "Show audit trail" }));
    expect(await screen.findByRole("list", { name: "Audit trail" })).toHaveTextContent("action.requested");
    expect(screen.getByText("Shut the device down").closest("li")).toHaveTextContent("Coming later");
    // Read-only: no approve, reject, cancel or request controls, and only GET requests.
    for (const name of [/approve/i, /reject/i, /cancel/i, /request/i, /run/i]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(calls.requests.every((r) => r.method === "GET")).toBe(true);
  });
});

describe("Dashboard monitoring controls", () => {
  it("signed out: no controls; the emergency stop is explained with the curl command", async () => {
    mockFetch(() => ({ body: streamStatus({ stopped: true }) }));
    renderWithAuth(<LiveDashboard />);
    expect(await screen.findByText(/telemetry\/resume/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Emergency stop" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Resume monitoring" })).not.toBeInTheDocument();
  });

  it("signed in: the emergency stop sends the CSRF token", async () => {
    const calls = mockFetch((url) => url.pathname.endsWith("/stop")
      ? { body: { stopped: true, streams_ended: 1, recording_interrupted: false } }
      : { body: streamStatus() });
    renderWithAuth(<LiveDashboard />, SIGNED_IN);
    await userEvent.click(await screen.findByRole("button", { name: "Emergency stop" }));
    await waitFor(() => expect(calls.requests.some((r) => r.path === "/api/v1/telemetry/stop")).toBe(true));
    const stop = calls.requests.find((r) => r.path === "/api/v1/telemetry/stop")!;
    expect(stop.method).toBe("POST");
    expect(stop.headers["X-CSRF-Token"]).toBe(CSRF);
  });

  it("signed in after a reload: asks for the password before the emergency stop", async () => {
    mockFetch(() => ({ body: streamStatus() }));
    renderWithAuth(<LiveDashboard />, SIGNED_IN_LOCKED);
    expect(await screen.findByLabelText("Password to use the emergency stop")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Emergency stop" })).not.toBeInTheDocument();
  });

  it("signed in and stopped: offers resume instead of a terminal command", async () => {
    mockFetch(() => ({ body: streamStatus({ stopped: true }) }));
    renderWithAuth(<LiveDashboard />, SIGNED_IN);
    expect(await screen.findByRole("button", { name: "Resume monitoring" })).toBeInTheDocument();
    expect(screen.queryByText(/curl -X POST/)).not.toBeInTheDocument();
  });
});

describe("AppShell account", () => {
  it("shows a sign-in link when signed out", () => {
    renderWithAuth(<AppShell><p>content</p></AppShell>);
    expect(screen.getByText("Not signed in")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "Sign in" }).map((a) => a.getAttribute("href"))).toEqual(["/login", "/login"]);
  });

  it("shows the owner and signs out", async () => {
    const { auth } = renderWithAuth(<AppShell><p>content</p></AppShell>, SIGNED_IN);
    expect(screen.getByText("fixture_owner")).toBeInTheDocument();
    await userEvent.click(screen.getAllByRole("button", { name: "Sign out" })[0]!);
    expect(auth.logout).toHaveBeenCalled();
  });
});
