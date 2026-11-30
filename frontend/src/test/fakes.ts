import { vi } from "vitest";

/** TEST DOUBLE for the browser EventSource: tests push events into it by hand. */
export class FakeEventSource {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  static instances: FakeEventSource[] = [];

  readyState = FakeEventSource.OPEN;
  onerror: ((event: Event) => void) | null = null;
  private listeners = new Map<string, ((event: MessageEvent<string>) => void)[]>();

  constructor(readonly url: string) {
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: (event: MessageEvent<string>) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  close() {
    this.readyState = FakeEventSource.CLOSED;
  }

  emit(type: string, data: unknown) {
    const event = new MessageEvent(type, { data: JSON.stringify(data) });
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }

  fail(closed: boolean) {
    this.readyState = closed ? FakeEventSource.CLOSED : FakeEventSource.CONNECTING;
    this.onerror?.(new Event("error"));
  }

  static latest(): FakeEventSource {
    const source = FakeEventSource.instances.at(-1);
    if (!source) throw new Error("no EventSource was opened");
    return source;
  }

  static reset() {
    FakeEventSource.instances = [];
  }
}

export interface RecordedRequest {
  path: string;
  method: string;
  headers: Record<string, string>;
  body: unknown;
  credentials: RequestCredentials | undefined;
}

type Route = (url: URL, request: RecordedRequest) => { status?: number; body: unknown } | "network-error";

/**
 * Replaces fetch with a router over the backend's paths (TEST DOUBLE; no network).
 * Returns the requested paths; `.requests` holds method, headers and body of each.
 */
export function mockFetch(route: Route) {
  const requests: RecordedRequest[] = [];
  const calls = [] as unknown as string[] & { requests: RecordedRequest[] };
  // Non-enumerable, so `expect(calls).toEqual([...paths])` still compares paths only.
  Object.defineProperty(calls, "requests", { value: requests, enumerable: false });
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input));
    const recorded: RecordedRequest = {
      path: url.pathname + url.search,
      method: init?.method ?? "GET",
      headers: { ...(init?.headers as Record<string, string> | undefined) },
      body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
      credentials: init?.credentials,
    };
    calls.push(recorded.path);
    requests.push(recorded);
    const result = route(url, recorded);
    if (result === "network-error") throw new TypeError("Failed to fetch");
    if (result.status === 204) return new Response(null, { status: 204 });
    return new Response(JSON.stringify(result.body), {
      status: result.status ?? 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}
