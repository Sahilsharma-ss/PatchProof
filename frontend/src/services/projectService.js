import { getRepositoryStatus, listRepositories } from "./repositoryService";

/**
 * A "project" is a repository the user has connected to PatchProof.
 *
 * The backend has no "list my projects" endpoint yet (see docs/API_CONTRACTS.md,
 * GET /api/projects). Until it exists, projects are derived from real endpoints:
 * list the repositories available through the GitHub App, then ask each one's
 * status. 404 means "not connected". This costs one request per repository, so
 * it is bounded to a small concurrency and should be replaced by the endpoint.
 *
 * The project id in the UI is the GitHub repository id, the same id the backend uses.
 */
const CONCURRENCY = 4;

async function mapLimit(items, limit, fn) {
  const results = new Array(items.length);
  let next = 0;
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (next < items.length) {
      const i = next;
      next += 1;
      results[i] = await fn(items[i]);
    }
  });
  await Promise.all(workers);
  return results;
}

async function statusOrNull(repoId, signal) {
  try {
    return { status: await getRepositoryStatus(repoId, signal), error: null };
  } catch (err) {
    if (err.name === "AbortError") throw err;
    if (err.status === 404) return { status: null, error: null };     // not connected
    return { status: null, error: err.message };                       // could not tell
  }
}

/** Every repository with its connection state: [{ id, repo, status, connected, statusError }] */
export async function listProjects(signal) {
  const repos = await listRepositories(signal);
  return mapLimit(repos, CONCURRENCY, async (repo) => {
    const { status, error } = await statusOrNull(repo.id, signal);
    return { id: repo.id, repo, status, connected: status !== null, statusError: error };
  });
}

/** One project, or null when the repository is unknown or not connected. */
export async function getProject(repoId, signal) {
  const [repos, { status, error }] = await Promise.all([
    listRepositories(signal),
    statusOrNull(repoId, signal),
  ]);
  const repo = repos.find((r) => String(r.id) === String(repoId));
  if (!repo) return null;
  return { id: repo.id, repo, status, connected: status !== null, statusError: error };
}
