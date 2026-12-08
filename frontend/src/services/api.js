import { API_URL, USE_MOCK_API } from "../config/env";

export class ApiError extends Error {
  constructor(status, message, data = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;   // 0 = the backend could not be reached at all
    this.data = data;       // the parsed error body, e.g. { detail, code, reason } from the retrieval API
    this.code = data?.code ?? null;
  }
}

// Fired when a request that needs a login comes back 401, so the auth state
// (a React context) can react without every caller handling it.
export const UNAUTHORIZED_EVENT = "patchproof:unauthorized";

function messageFrom(data, fallback) {
  const detail = data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail.map((d) => d?.msg || String(d)).join("; ");
  }
  return fallback;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/**
 * JSON request to the PatchProof backend.
 *   - always sends the session cookie
 *   - throws ApiError with a readable message
 *   - GET requests are retried once if the backend is unreachable
 *   - pass `signal` (AbortController) to cancel
 */
export async function request(path, { method = "GET", body, signal, silent401 = false } = {}) {
  if (USE_MOCK_API) {
    const { mockRequest } = await import("../mocks/mockApi.js");
    return mockRequest(path, { method, body, signal });
  }

  const attempts = method === "GET" ? 2 : 1;
  let lastError;

  for (let i = 0; i < attempts; i += 1) {
    try {
      const res = await fetch(`${API_URL}${path}`, {
        method,
        credentials: "include",
        headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        signal,
      });

      const data = await res.json().catch(() => null);

      if (!res.ok) {
        if (res.status === 401 && !silent401) {
          window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
        }
        throw new ApiError(res.status, messageFrom(data, `Request failed (${res.status})`), data);
      }
      return data;
    } catch (err) {
      if (err.name === "AbortError" || err instanceof ApiError) throw err;
      lastError = new ApiError(0, `Cannot reach the PatchProof backend at ${API_URL}.`);
      if (i + 1 < attempts) await sleep(400);
    }
  }
  throw lastError;
}
