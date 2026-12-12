import { request } from "./api";

/**
 * Agent usage API (backend/app/routes/usage.py). Read-only: limits are enforced by the backend before every LLM and
 * tool call; these endpoints report what was recorded. Every response has `available`; when it is false the backend's
 * database has no usage tables yet and `detail` says so.
 *
 *   getMyUsage()                 { available, scope:"user", window, since, consumed, limits, remaining, review_statuses, by_agent }
 *   getRepositoryUsage(id)       same + repository, per_review_limits, per_run_limits, by_pr
 *   listReviews(id, params)      { available, total, limit, offset, items: [review with runs] }
 *   getReview(id, reviewId)      review + each run's `result` (findings, investigation, why it stopped), `tool_trace` and
 *                                validated `findings` (null when the findings table does not exist)
 *   listFindings(id, params)     { available, total, limit, offset, counts:{SUSPECTED,REJECTED_EVIDENCE,VERIFIED}, findings }
 */
function qs(params) {
  const q = new URLSearchParams();
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  });
  const s = q.toString();
  return s ? `?${s}` : "";
}

const repo = (id) => `/api/repositories/${encodeURIComponent(id)}`;

export const getMyUsage = (signal) => request("/api/usage/me", { signal });
export const getRepositoryUsage = (id, { prLimit } = {}, signal) => request(`${repo(id)}/usage${qs({ pr_limit: prLimit })}`, { signal });
export const listReviews = (id, { prNumber, status, limit, offset } = {}, signal) =>
  request(`${repo(id)}/reviews${qs({ pr_number: prNumber, status, limit, offset })}`, { signal });
export const getReview = (id, reviewId, signal) => request(`${repo(id)}/reviews/${encodeURIComponent(reviewId)}`, { signal });
export const listFindings = (id, { status, severity, prNumber, limit, offset } = {}, signal) =>
  request(`${repo(id)}/findings${qs({ status, severity, pr_number: prNumber, limit, offset })}`, { signal });
