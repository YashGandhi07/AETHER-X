import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import { renderWithAuth, SIGNED_IN } from "@/test/auth";
import { mockFetch } from "@/test/fakes";
import { health, streamStatus } from "@/test/fixtures";

vi.mock("next/navigation", () => ({ usePathname: () => "/benchmarks/abc" }));

import { AppShell, isActive, NAV_ITEMS } from "./AppShell";
import { SettingsView } from "./SettingsView";
import { ErrorState } from "./ui";

describe("AppShell", () => {
  it("lists every section and marks the current one", () => {
    renderWithAuth(<AppShell><p>content</p></AppShell>);
    const desktop = screen.getByRole("navigation", { name: "Primary" });
    expect(Array.from(desktop.querySelectorAll("a")).map((a) => a.textContent)).toEqual(
      NAV_ITEMS.map((item) => item.label),
    );
    const current = screen.getAllByRole("link", { current: "page" });
    expect(current.map((a) => a.getAttribute("href"))).toEqual(["/benchmarks", "/benchmarks"]); // desktop + mobile
  });

  it("shows the NORTHFLINT brand", () => {
    renderWithAuth(<AppShell><p>content</p></AppShell>);
    const homes = screen.getAllByRole("link", { name: "NORTHFLINT dashboard home" }); // desktop + mobile
    expect(homes.length).toBeGreaterThan(0);
    for (const home of homes) {
      expect(home).toHaveTextContent("NORTHFLINT");
      expect(home).not.toHaveTextContent(/aether/i);
    }
  });

  it("offers a skip link as the first focusable element", async () => {
    renderWithAuth(<AppShell><p>content</p></AppShell>);
    await userEvent.tab();
    expect(screen.getByRole("link", { name: "Skip to content" })).toHaveFocus();
  });

  it("matches nested routes but not the root for every path", () => {
    expect(isActive("/", "/")).toBe(true);
    expect(isActive("/", "/devices")).toBe(false);
    expect(isActive("/telemetry", "/telemetry")).toBe(true);
    expect(isActive("/benchmarks", "/benchmarksX")).toBe(false);
  });
});

describe("ErrorState", () => {
  it("tells the user how to start an unreachable backend", () => {
    render(<ErrorState error={new ApiError(0, "backend_unreachable", "x")} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Backend not reachable");
    expect(screen.getByRole("alert")).toHaveTextContent("uvicorn aether_api.main:app");
  });

  it("shows the API's message and code otherwise", async () => {
    const retry = vi.fn();
    render(<ErrorState error={new ApiError(503, "database_unavailable", "The database is unavailable.")} onRetry={retry} />);
    expect(screen.getByRole("alert")).toHaveTextContent("database_unavailable");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retry).toHaveBeenCalledOnce();
  });
});

describe("Settings", () => {
  it("signed out: shows the backend and stream configuration read-only", async () => {
    mockFetch((url) => ({ body: url.pathname.endsWith("/health") ? health : streamStatus({ subscribers: 1, sampling: true }) }));
    renderWithAuth(<SettingsView />);
    expect(await screen.findByText("1 of 4")).toBeInTheDocument();
    expect(screen.getByText("http://127.0.0.1:8000")).toBeInTheDocument();
    expect(screen.getByText(/telemetry\/stop/)).toBeInTheDocument();
    // Resuming from a terminal needs the local operator token (Section 7D); stopping does not.
    const commands = screen.getByText(/telemetry\/stop/).textContent ?? "";
    expect(commands).toMatch(/telemetry\/resume -H "X-AETHER-Local-Token: \$\(cat ~\/\.aether-x\/local-api-token\)"/);
    expect(commands).not.toMatch(/telemetry\/stop -H/);
    expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(["Refresh"]);
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login");
  });

  it("signed in: signs out everywhere only after a confirmation", async () => {
    const calls = mockFetch((url) => ({ body: url.pathname.endsWith("/revoke-all") ? { sessions_ended: 2 }
      : url.pathname.endsWith("/health") ? health : streamStatus() }));
    const { auth } = renderWithAuth(<SettingsView />, SIGNED_IN);
    await userEvent.click(screen.getByRole("button", { name: "Sign out everywhere…" }));
    expect(calls.requests.some((r) => r.method === "POST")).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Sign out everywhere" }));
    expect(await screen.findByText("2 session(s) ended.")).toBeInTheDocument();
    const post = calls.requests.find((r) => r.method === "POST")!;
    expect(post.path).toBe("/api/v1/auth/sessions/revoke-all");
    expect(post.headers["X-CSRF-Token"]).toBe(SIGNED_IN.csrf_token);
    expect(auth.expire).toHaveBeenCalled();
  });
});
