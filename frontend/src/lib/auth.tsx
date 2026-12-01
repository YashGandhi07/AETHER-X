"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

import { api, ApiError } from "./api";
import type { Session } from "./types";

/**
 * The owner's sign-in state. The session itself is an HttpOnly cookie that
 * scripts never see. The CSRF token, needed for every change, is returned
 * only in exchange for the password (sign-in, unlock) and kept in this
 * page's memory: never in storage, never re-fetchable by a plain read. After
 * a reload the page can still read everything; changes ask for the password
 * once ("unlock"). That way another app later served on this origin cannot
 * pick the token up from a signed-in browser.
 */
export type AuthState =
  | { status: "loading" }
  | { status: "error"; error: ApiError }
  | { status: "ready"; session: Session };

export interface AuthContextValue {
  state: AuthState;
  /** The signed-in session, or null. `csrf_token` is null until signed in or unlocked in this page. */
  session: Session | null;
  refresh: () => void;
  login: (username: string, password: string) => Promise<Session>;
  /** Re-enter the password to allow changes again in this page. */
  unlock: (password: string) => Promise<void>;
  logout: () => Promise<void>;
  /** Call when the API says the session is gone (HTTP 401) so the UI stops assuming it. */
  expire: () => void;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

const SIGNED_OUT: Session = {
  owner_initialized: true, authenticated: false, username: null, expires_at_utc: null,
  absolute_expires_at_utc: null, csrf_token: null,
};

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "loading" });
  const [csrfToken, setCsrfToken] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    api.session(controller.signal).then(
      (session) => {
        setState({ status: "ready", session });
        if (!session.authenticated) setCsrfToken(null);
      },
      (error: unknown) => {
        if (controller.signal.aborted) return;
        setState({ status: "error", error: error instanceof ApiError ? error : new ApiError(0, "unexpected", String(error)) });
      },
    );
    return () => controller.abort();
  }, [attempt]);

  const refresh = useCallback(() => setAttempt((n) => n + 1), []);

  const login = useCallback(async (username: string, password: string) => {
    const session = await api.login(username, password);
    setCsrfToken(session.csrf_token);
    setState({ status: "ready", session: { ...session, csrf_token: null } });
    return session;
  }, []);

  const unlock = useCallback(async (password: string) => {
    const session = await api.unlock(password);
    setCsrfToken(session.csrf_token);
  }, []);

  const expire = useCallback(() => {
    setCsrfToken(null);
    setState((current) => current.status === "ready"
      ? { status: "ready", session: { ...SIGNED_OUT, owner_initialized: current.session.owner_initialized } }
      : current);
  }, []);

  const signedIn = state.status === "ready" && state.session.authenticated ? state.session : null;
  const session = useMemo(() => signedIn ? { ...signedIn, csrf_token: csrfToken } : null, [signedIn, csrfToken]);

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } catch (error) {
      // Already ended is fine; anything else is reported to the caller.
      if (!(error instanceof ApiError && error.status === 401)) throw error;
    }
    setCsrfToken(null);
    setState({ status: "ready", session: SIGNED_OUT });
  }, []);

  const value = useMemo(() => ({ state, session, refresh, login, unlock, logout, expire }),
    [state, session, refresh, login, unlock, logout, expire]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}

export const CREATE_OWNER_COMMAND =
  "cd backend && .venv/bin/python -m aether_api.manage create-owner --username <your-name>";
