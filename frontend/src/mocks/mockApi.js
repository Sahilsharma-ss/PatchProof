// Simulated backend for demo mode (VITE_API_MOCK=true). Mirrors the real endpoint shapes
// documented in services/repositoryService.js. Nothing here talks to the network.
import { ApiError } from "../services/api";
import { MOCK_CONNECTED, MOCK_REPOSITORIES, MOCK_USER } from "./fixtures";

const SESSION_KEY = "patchproof.mock.session";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Repositories registered during this page load: id -> { startedAt, fails }
const registered = new Map();

function statusFor(id) {
  if (MOCK_CONNECTED[id] && !registered.has(id)) {
    return { repository: byId(id).full_name, github_repo_id: id, ...MOCK_CONNECTED[id] };
  }
  const entry = registered.get(id);
  if (!entry) throw new ApiError(404, "Repository not found.");

  const repo = byId(id);
  const elapsed = Date.now() - entry.startedAt;
  const base = {
    repository: repo.full_name, github_repo_id: id, commit_sha: null, ready_at: null,
    last_fetched_at: null, counts: null, last_scan: null,
  };

  if (elapsed < 1500) return { ...base, state: "PREPARING" };

  const started = new Date(entry.startedAt + 1500).toISOString();
  if (elapsed < 5000) {
    return {
      ...base, state: "SCANNING", last_fetched_at: started,
      last_scan: { status: "RUNNING", type: "FULL", started_at: started, completed_at: null,
        files_added: 0, files_updated: 0, files_unchanged: 0, files_deleted: 0, files_failed: 0, error: null },
    };
  }
  if (entry.fails) {
    return {
      ...base, state: "FAILED",
      last_scan: { status: "FAILED", type: "FULL", started_at: started, completed_at: new Date().toISOString(),
        files_added: 0, files_updated: 0, files_unchanged: 0, files_deleted: 0, files_failed: 0,
        error: "clone/update failed: git clone failed: repository not found (demo failure)" },
    };
  }
  const done = new Date(entry.startedAt + 5000).toISOString();
  return {
    ...base, state: "READY",
    commit_sha: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678", ready_at: done, last_fetched_at: started,
    counts: { files: 64, symbols: 512 },
    last_scan: { status: "COMPLETED", type: "FULL", started_at: started, completed_at: done,
      files_added: 64, files_updated: 0, files_unchanged: 0, files_deleted: 0, files_failed: 0, error: null },
  };
}

function byId(id) {
  const repo = MOCK_REPOSITORIES.find((r) => r.id === Number(id));
  if (!repo) throw new ApiError(403, "This repository is not accessible through PatchProof.");
  return repo;
}

export async function mockRequest(path, { method = "GET" } = {}) {
  await sleep(250);

  if (path === "/api/auth/me") {
    if (!sessionStorage.getItem(SESSION_KEY)) throw new ApiError(401, "Please login with GitHub first.");
    return { authenticated: true, user: MOCK_USER };
  }
  if (path === "/api/auth/logout" && method === "POST") {
    sessionStorage.removeItem(SESSION_KEY);
    return { message: "Logged out successfully" };
  }

  if (!sessionStorage.getItem(SESSION_KEY)) throw new ApiError(401, "Please login with GitHub first.");

  if (path === "/api/repositories") {
    return { total: MOCK_REPOSITORIES.length, repositories: MOCK_REPOSITORIES };
  }

  const clone = path.match(/^\/api\/repositories\/(\d+)\/clone(?:\?.*)?$/);
  if (clone && method === "POST") {
    const id = Number(clone[1]);
    const repo = byId(id);
    registered.set(id, { startedAt: Date.now(), fails: id === 9005 });
    return {
      message: "Repository accepted. Cloning and scanning in the background.",
      repository: repo.full_name,
      status: { ...statusFor(id) },
    };
  }

  const status = path.match(/^\/api\/repositories\/(\d+)\/status$/);
  if (status) return statusFor(Number(status[1]));

  // Agent usage: demo mode has no reviews, and shows that rather than invented numbers.
  const usage = path.match(/^\/api\/(?:usage\/me|repositories\/\d+\/(usage|reviews))(?:\?.*)?$/);
  if (usage) {
    return { available: false, scope: usage[1] || "user", detail: "Demo mode does not run reviews, so no agent usage is recorded." };
  }

  throw new ApiError(404, "Not Found");
}
