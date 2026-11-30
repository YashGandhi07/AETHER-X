/** Base URL of the local FastAPI backend. Loopback by default: the backend has no authentication. */
export const API_BASE_URL = (process.env.NEXT_PUBLIC_AETHER_API_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
export const API_V1 = `${API_BASE_URL}/api/v1`;
