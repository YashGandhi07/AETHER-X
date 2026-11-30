// The real AuthProvider against a fetch TEST DOUBLE: where the CSRF token
// comes from, where it is kept, and that reads never supply it.
import { act, render, screen, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import { describe, expect, it } from "vitest";

import { mockFetch } from "@/test/fakes";

import { AuthProvider, useAuth } from "./auth";

const SIGNED_IN_STATE = {
  owner_initialized: true, authenticated: true, username: "fixture_owner",
  expires_at_utc: "2000-01-01T02:00:00.000000Z", absolute_expires_at_utc: "2000-01-01T12:00:00.000000Z",
  csrf_token: null,
};

const handle: { auth: ReturnType<typeof useAuth> | null } = { auth: null };
function Probe() {
  const value = useAuth();
  useEffect(() => {
    handle.auth = value;
  });
  return <p data-testid="token">{value.session ? value.session.csrf_token ?? "locked" : "signed-out"}</p>;
}

describe("AuthProvider", () => {
  it("after a reload is signed in but locked; unlock and login supply the token", async () => {
    const calls = mockFetch((url) => {
      if (url.pathname.endsWith("/auth/session")) return { body: SIGNED_IN_STATE };
      if (url.pathname.endsWith("/auth/unlock")) return { body: { ...SIGNED_IN_STATE, csrf_token: "TEST_FIXTURE-from-unlock" } };
      if (url.pathname.endsWith("/auth/login")) return { body: { ...SIGNED_IN_STATE, csrf_token: "TEST_FIXTURE-from-login" } };
      return { status: 204, body: null };
    });
    render(<AuthProvider><Probe /></AuthProvider>);
    await waitFor(() => expect(screen.getByTestId("token")).toHaveTextContent("locked"));
    await act(() => handle.auth!.unlock("TEST_FIXTURE password"));
    expect(screen.getByTestId("token")).toHaveTextContent("TEST_FIXTURE-from-unlock");
    await act(() => handle.auth!.login("fixture_owner", "TEST_FIXTURE password"));
    expect(screen.getByTestId("token")).toHaveTextContent("TEST_FIXTURE-from-login");
    // A refresh of the sign-in state keeps the in-memory token and never fetches one.
    act(() => handle.auth!.refresh());
    await waitFor(() => expect(calls.filter((c) => c.endsWith("/auth/session"))).toHaveLength(2));
    expect(screen.getByTestId("token")).toHaveTextContent("TEST_FIXTURE-from-login");
    // Nothing is persisted where another script on this origin could read it later.
    expect(JSON.stringify({ ...localStorage })).not.toContain("TEST_FIXTURE-from");
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("TEST_FIXTURE-from");
    expect(document.cookie).not.toContain("TEST_FIXTURE-from");
  });

  it("signs out without needing the token, and forgets it", async () => {
    const calls = mockFetch((url) => url.pathname.endsWith("/auth/session")
      ? { body: SIGNED_IN_STATE } : { status: 204, body: null });
    render(<AuthProvider><Probe /></AuthProvider>);
    await waitFor(() => expect(screen.getByTestId("token")).toHaveTextContent("locked"));
    await act(() => handle.auth!.logout());
    expect(screen.getByTestId("token")).toHaveTextContent("signed-out");
    const logout = calls.requests.find((r) => r.path === "/api/v1/auth/logout")!;
    expect(logout.method).toBe("POST");
    expect(logout.headers["X-CSRF-Token"]).toBeUndefined();
    expect(logout.credentials).toBe("include");
  });
});
