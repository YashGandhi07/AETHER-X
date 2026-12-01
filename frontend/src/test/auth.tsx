// TEST DOUBLE for the sign-in context: renders components with a fixed,
// synthetic session instead of asking the backend.
import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";

import { AuthContext, type AuthContextValue } from "@/lib/auth";
import type { Session } from "@/lib/types";

export const SIGNED_OUT: Session = {
  owner_initialized: true, authenticated: false, username: null, expires_at_utc: null,
  absolute_expires_at_utc: null, csrf_token: null,
};

/** Signed in AND holding the CSRF token (signed in or unlocked in this page). */
export const SIGNED_IN: Session = {
  owner_initialized: true, authenticated: true, username: "fixture_owner",
  expires_at_utc: "2000-01-01T02:00:00.000000Z", absolute_expires_at_utc: "2000-01-01T12:00:00.000000Z",
  csrf_token: "TEST_FIXTURE-csrf-token",
};

/** Signed in, but the page was reloaded: no CSRF token until unlocked. */
export const SIGNED_IN_LOCKED: Session = { ...SIGNED_IN, csrf_token: null };

export function authValue(session: Session = SIGNED_OUT, overrides: Partial<AuthContextValue> = {}): AuthContextValue {
  return {
    state: { status: "ready", session },
    session: session.authenticated ? session : null,
    refresh: vi.fn(),
    login: vi.fn(async () => SIGNED_IN),
    unlock: vi.fn(async () => undefined),
    logout: vi.fn(async () => undefined),
    expire: vi.fn(),
    ...overrides,
  };
}

export function renderWithAuth(ui: ReactElement, session: Session = SIGNED_OUT, overrides: Partial<AuthContextValue> = {}) {
  const value = authValue(session, overrides);
  return { ...render(<AuthContext.Provider value={value}>{ui}</AuthContext.Provider>), auth: value };
}
