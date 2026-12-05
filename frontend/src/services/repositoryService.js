import { request } from "./api";

/**
 * Repositories the user can reach through the PatchProof GitHub App.
 * GET /api/repositories -> { total, repositories: [{ id, name, full_name, private,
 *   description, language, default_branch, html_url, installation_id }] }
 */
export async function listRepositories(signal) {
  const data = await request("/api/repositories", { signal });
  return data.repositories || [];
}

/**
 * Register a repository and start cloning + scanning it in the background.
 * POST /api/repositories/{id}/clone -> 202 { message, repository, status }
 * (older backends answer 200 with { message, repository, local_path, commit_sha }
 *  and have no status endpoint; the wizard copes with both)
 */
export function cloneRepository(repositoryId, { full = false } = {}) {
  // Queues a durable job for the indexing worker: an incremental refresh, or (full) an explicit full rebuild.
  return request(`/api/repositories/${repositoryId}/clone${full ? "?full=true" : ""}`, { method: "POST" });
}

/**
 * Onboarding / indexing status.
 * GET /api/repositories/{id}/status -> {
 *   repository, github_repo_id,
 *   state: NOT_STARTED | PREPARING | SCANNING | READY | FAILED,
 *   commit_sha, ready_at, last_fetched_at,
 *   counts: { files, symbols } | null,
 *   last_scan: { status, type, started_at, completed_at, files_added, files_updated,
 *                files_unchanged, files_deleted, files_failed, error } | null }
 * 404 means "not registered for this user" (or an older backend without the endpoint).
 */
export function getRepositoryStatus(repositoryId, signal) {
  return request(`/api/repositories/${repositoryId}/status`, { signal });
}
