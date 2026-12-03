import { QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { vi } from "vitest";

import { ProjectLayout } from "../components/layout/ProjectLayout";
import { createQueryClient } from "../query/client";

export const COMMIT = "8e4df32e1111111111111111111111111111111a";
export const REPO = { id: 1, name: "demo", full_name: "acme/demo", private: false, description: "d", language: "Python", default_branch: "main", html_url: "https://github.com/acme/demo" };

export const READY_STATUS = {
  repository: "acme/demo", github_repo_id: 1, state: "READY", commit_sha: COMMIT, ready_at: "2026-01-01T00:00:00Z",
  last_fetched_at: "2026-01-01T00:00:00Z", counts: { files: 3, symbols: 5 },
  last_scan: { status: "COMPLETED", type: "FULL", started_at: "2026-01-01T00:00:00Z", completed_at: "2026-01-01T00:00:05Z",
    files_added: 3, files_updated: 0, files_unchanged: 0, files_deleted: 0, files_failed: 0, error: null },
};

export const SNAPSHOT = { kind: "MAIN", status: "READY", commit_sha: COMMIT, branch_name: "main", indexed_at: "2026-01-01T00:00:00Z" };
export const envelope = (data, page) => ({ snapshot: SNAPSHOT, data, ...(page ? { page } : {}) });
export const page = (o = {}) => ({ limit: 50, offset: 0, returned: 0, has_more: false, total: null, ...o });
export const parse = (status = "PARSED", message = null) => ({ status, complete: status === "PARSED", message });

/**
 * Fake backend. `routes` maps "METHOD /path" (query string ignored; regex allowed via a RegExp key list) to a
 * function (url: URL) => { status?, body }. Every request is recorded in `calls`.
 */
export function fakeBackend(routes) {
  const calls = [];
  const table = Object.entries(routes);
  const fetchMock = vi.fn(async (input, init = {}) => {
    const url = new URL(input);
    const method = init.method || "GET";
    calls.push({ method, path: url.pathname, search: url.searchParams, url: url.toString() });
    const key = `${method} ${url.pathname}`;
    const hit = table.find(([k]) => k === key) || table.find(([k]) => k.startsWith("~") && new RegExp(k.slice(1)).test(key));
    if (!hit) return { ok: false, status: 404, json: async () => ({ detail: `no fake route for ${key}` }) };
    const out = await hit[1](url, init);
    const status = out.status ?? 200;
    return { ok: status < 400, status, json: async () => out.body };
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock, count: (pathPart) => calls.filter((c) => c.path.includes(pathPart)).length };
}

export const base = "/api/repositories/1";
export const projectRoutes = (status = READY_STATUS) => ({
  "GET /api/repositories": () => ({ body: { total: 1, repositories: [REPO] } }),
  [`GET ${base}/status`]: () => ({ body: status }),
});

/** Render `ui` as the page at `route` inside the real ProjectLayout (so useProject() works). */
export function renderProjectPage(ui, { route = "/projects/1", path = "", client = createQueryClient() } = {}) {
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[route]}>
        <Routes>
          <Route path="projects/:projectId" element={<ProjectLayout />}>
            <Route path={path || undefined} index={!path} element={ui} />
            <Route path="*" element={ui} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, client };
}
