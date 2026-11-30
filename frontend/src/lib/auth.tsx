"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

import { api, ApiError } from "./api";
import type { Session } from "./types";

/**
 * The owner's sign-in state. The session itself is an HttpOnly cookie that
 * scripts never see; this context keeps only what the API returns about it,
 * including the CSRF token, in memory (never in localStorage).
 */
export type AuthState =
  | { status: "loading" }
  | { status: "error"; error: ApiError }
  | { status: "ready"; session: Session };

export interface AuthContextValue {
  state: AuthState;
  /** The signed-in session, or null. */
  session: Session | null;
  refresh: () => void;
  login: (username: string, password: string) => Promise<Session>;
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
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    api.session(controller.signal).then(
      (session) => setState({ status: "ready", session }),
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
    setState({ status: "ready", session });
    return session;
  }, []);

  const session = state.status === "ready" && state.session.authenticated ? state.session : null;

  const logout = useCallback(async () => {
    if (session?.csrf_token) {
      try {
        await api.logout(session.csrf_token);
      } catch (error) {
        // Already expired is fine; anything else is reported to the caller.
        if (!(error instanceof ApiError && error.status === 401)) throw error;
      }
    }
    setState({ status: "ready", session: SIGNED_OUT });
  }, [session]);

  const expire = useCallback(() => {
    setState((current) => current.status === "ready"
      ? { status: "ready", session: { ...SIGNED_OUT, owner_initialized: current.session.owner_initialized } }
      : current);
  }, []);

  const value = useMemo(() => ({ state, session, refresh, login, logout, expire }),
    [state, session, refresh, login, logout, expire]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}

export const CREATE_OWNER_COMMAND =
  "cd backend && .venv/bin/python -m aether_api.manage create-owner --username <your-name>";
