"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "./api";

export type ApiState<T> =
  | { status: "loading"; data?: undefined; error?: undefined }
  | { status: "success"; data: T; error?: undefined }
  | { status: "error"; data?: undefined; error: ApiError };

/**
 * Runs `load` on mount and whenever `key` changes (`key` must describe every
 * input of `load`); aborts the request on unmount or when a newer one starts.
 * `reload()` repeats it on demand.
 */
export function useApi<T>(load: (signal: AbortSignal) => Promise<T>, key: string,
  options: { keepPrevious?: boolean } = {}) {
  const [result, setResult] = useState<{ request: string; state: ApiState<T> } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  });

  const request = `${key}#${attempt}`;
  useEffect(() => {
    const controller = new AbortController();
    loadRef.current(controller.signal).then(
      (data) => setResult({ request, state: { status: "success", data } }),
      (error: unknown) => {
        if (controller.signal.aborted) return;
        const apiError = error instanceof ApiError ? error : new ApiError(0, "unexpected", String(error));
        setResult({ request, state: { status: "error", error: apiError } });
      },
    );
    return () => controller.abort();
  }, [request]);

  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  // A result for an older request is never shown as the current one, except
  // that `keepPrevious` keeps showing the last success while a reload runs
  // (background refreshes must not blank the page or reset what is being typed).
  const state: ApiState<T> = result?.request === request ? result.state
    : options.keepPrevious && result?.state.status === "success" ? result.state : { status: "loading" };
  return { ...state, reload };
}
