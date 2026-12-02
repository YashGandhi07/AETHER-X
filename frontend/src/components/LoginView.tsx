"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { ApiError } from "@/lib/api";
import { CREATE_OWNER_COMMAND, useAuth } from "@/lib/auth";
import { formatUtc } from "@/lib/format";

import { Badge, ErrorState, LoadingState, PageHeader } from "./ui";

/** Only same-site paths are followed after sign-in (no open redirects). */
export function safeNext(raw: string | null): string {
  return raw && raw.startsWith("/") && !raw.startsWith("//") && !raw.includes("\\") ? raw : "/devices";
}

function describe(error: unknown): string {
  if (!(error instanceof ApiError)) return "Sign-in failed unexpectedly.";
  if (error.unreachable) return "The NORTHFLINT backend is not reachable.";
  if (error.code === "invalid_credentials") return "The username or password is incorrect.";
  if (error.code === "rate_limited") return "Too many failed attempts. Wait a few minutes, then try again.";
  return error.message;
}

export function LoginView() {
  const { state, session, login, logout, refresh } = useAuth();
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username.trim(), password);
      setPassword("");
      router.push(safeNext(new URLSearchParams(window.location.search).get("next")));
    } catch (err) {
      setError(describe(err));
      setPassword("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader title="Sign in" description="Owner sign-in for this NORTHFLINT installation." />
      <section className="card narrow" aria-labelledby="sign-in-title">
        <h2 id="sign-in-title" className="visually-hidden">Owner sign-in</h2>
        {state.status === "loading" && <LoadingState label="Checking sign-in state" />}
        {state.status === "error" && <ErrorState error={state.error} onRetry={refresh} />}
        {state.status === "ready" && !state.session.owner_initialized && (
          <div className="stack">
            <Badge tone="warn">No owner account yet</Badge>
            <p>
              There is no default account or password. Create the owner account once, on this
              machine, from the repository root:
            </p>
            <pre>{CREATE_OWNER_COMMAND}</pre>
            <p className="faint">It asks for the password twice and never accepts it as an argument.</p>
            <button type="button" className="button" onClick={refresh}>Check again</button>
          </div>
        )}
        {session && (
          <div className="stack">
            <p>
              Signed in as <strong>{session.username}</strong>. The session ends{" "}
              {session.expires_at_utc ? formatUtc(session.expires_at_utc) : "soon"} unless used.
            </p>
            <div className="row">
              <button type="button" className="button" onClick={() => router.push("/devices")}>Go to devices</button>
              <button type="button" className="button button-ghost" onClick={() => void logout()}>Sign out</button>
            </div>
          </div>
        )}
        {state.status === "ready" && state.session.owner_initialized && !session && (
          <form className="form" onSubmit={submit} noValidate>
            <label>
              Username
              <input name="username" autoComplete="username" autoCapitalize="none" spellCheck={false}
                required maxLength={64} value={username} onChange={(e) => setUsername(e.target.value)} />
            </label>
            <label>
              Password
              <input name="password" type="password" autoComplete="current-password" required maxLength={1024}
                value={password} onChange={(e) => setPassword(e.target.value)} />
            </label>
            {error && <p role="alert" className="form-error">{error}</p>}
            <button type="submit" className="button button-primary" disabled={busy || !username || !password}>
              {busy ? "Signing in…" : "Sign in"}
            </button>
            <p className="faint">
              Sessions end after 2 hours without use and 12 hours after sign-in. Repeated wrong
              passwords are blocked for 15 minutes.
            </p>
          </form>
        )}
      </section>
    </>
  );
}
