import { request } from "./api";

/**
 * Pull request layer API (backend/app/routes/pull_requests.py). `repositoryId` is the GitHub repository id.
 * Every response except the list and `status` is { snapshot: { pr_number, head_sha, base_generation, ... }, data, page? }
 * and is refused (409 STALE_OVERLAY) when the layer is not CURRENT. Passing `headSha` pins a request to one head commit:
 * the backend answers 409 PIN_MISMATCH instead of mixing data from two heads on one page.
 */
function qs(params) {
  const q = new URLSearchParams();
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  });
  const s = q.toString();
  return s ? `?${s}` : "";
}

const base = (id) => `/api/repositories/${encodeURIComponent(id)}/pulls`;
const pr = (id, n, tail, params, signal) =>
  request(`${base(id)}/${encodeURIComponent(n)}${tail ? `/${tail}` : ""}${qs(params)}`, { signal });

export const listPullRequests = (id, { limit, offset } = {}, signal) => request(`${base(id)}${qs({ limit, offset })}`, { signal });
export const getPullRequestStatus = (id, n, signal) => pr(id, n, "status", null, signal);
/** { metadata: { title, body, author, base_ref, head_ref, draft, commits, head_matches_layer, ... } | null, error } read live from GitHub. */
export const getPullRequestIntent = (id, n, signal) => pr(id, n, "intent", null, signal);
export const getPullRequestSummary = (id, n, headSha, signal) => pr(id, n, "", { head_sha: headSha }, signal);
export const listChangedFiles = (id, n, headSha, { limit = 200 } = {}, signal) =>
  pr(id, n, "changes/files", { head_sha: headSha, limit }, signal);
export const listChangedSymbols = (id, n, headSha, { limit = 200 } = {}, signal) =>
  pr(id, n, "changes/symbols", { head_sha: headSha, limit }, signal);
export const listOverrides = (id, n, headSha, { limit = 200 } = {}, signal) =>
  pr(id, n, "overrides", { head_sha: headSha, limit }, signal);
export const getImpact = (id, n, headSha, { limit = 200 } = {}, signal) => pr(id, n, "impact", { head_sha: headSha, limit }, signal);
export const getRelationships = (id, n, headSha, symbolId, signal) =>
  pr(id, n, `symbols/${encodeURIComponent(symbolId)}/relationships`, { head_sha: headSha }, signal);
export const getSymbol = (id, n, headSha, symbolId, signal) =>
  pr(id, n, `symbols/${encodeURIComponent(symbolId)}`, { head_sha: headSha, include: "children" }, signal);
export const getSymbolSource = (id, n, headSha, symbolId, signal) =>
  pr(id, n, `symbols/${encodeURIComponent(symbolId)}/source`, { head_sha: headSha }, signal);

// AI review job of the pull request (docs/33, Stages 6-7). The status never refuses; the request is OWNER-only (403 otherwise)
// and idempotent: repeated requests return the job already queued or running.
export const getReviewStatus = (id, n, signal) => pr(id, n, "review-status", null, signal);
export const requestReview = (id, n, { rerun = false } = {}) =>
  request(`${base(id)}/${encodeURIComponent(n)}/reviews`, { method: "POST", body: { rerun } });
