"use client";

import { useState, type FormEvent } from "react";

import { ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";

/**
 * Shown where a change would be possible but this page holds no CSRF token
 * (it was reloaded or opened in a new tab). Re-entering the password gets the
 * token again; reading never needs it.
 */
export function UnlockChanges({ what = "make changes" }: { what?: string }) {
  const { unlock, expire } = useAuth();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await unlock(password);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) expire();
      setError(err instanceof ApiError && err.code === "reauthentication_failed" ? "The password is incorrect."
        : err instanceof ApiError && err.code === "rate_limited" ? "Too many failed attempts. Wait a few minutes."
          : err instanceof ApiError ? err.message : "Unlocking failed.");
    } finally {
      setPassword("");
      setBusy(false);
    }
  }

  return (
    <form className="form-inline" onSubmit={submit} aria-label="Unlock changes">
      <label>
        Password to {what}
        <input className="input" type="password" autoComplete="current-password" required maxLength={1024}
          value={password} onChange={(e) => setPassword(e.target.value)} />
      </label>
      <button type="submit" className="button" disabled={busy || !password}>Unlock changes</button>
      <p className="faint" style={{ flexBasis: "100%", margin: 0 }}>
        After a reload, changes need your password once more. Reading works without it.
      </p>
      {error && <p role="alert" className="form-error" style={{ flexBasis: "100%" }}>{error}</p>}
    </form>
  );
}
