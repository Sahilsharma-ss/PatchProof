import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { ProjectLayout } from "../../components/layout/ProjectLayout";
import { createQueryClient } from "../../query/client";
import { base, COMMIT, envelope, fakeBackend, page, parse, projectRoutes, READY_STATUS, renderProjectPage, REPO } from "../../test/harness";
import { brief, counts, dirListing, file, scan } from "../../test/fixtures";
import KnowledgeBase from "../knowledge/KnowledgeBase";
import ProjectOverview from "./ProjectOverview";
import ProjectScanDetail from "./ProjectScanDetail";
import ProjectScans from "./ProjectScans";

const summary = (c = counts()) => ({ body: envelope({ repository: { github_repo_id: 1, full_name: "acme/demo", name: "demo" }, snapshot_state: "READY", counts: c, last_scan: null }) });

describe("repository overview", () => {
  it("shows real statistics, parsing quality and the honest resolution state", async () => {
    fakeBackend({ ...projectRoutes(), [`GET ${base}/summary`]: () => summary() });
    renderProjectPage(<ProjectOverview />);
    await screen.findByText("Extracted references");
    expect((await screen.findAllByText("14")).length).toBeGreaterThan(0);              // 10 calls + 4 imports
    expect(screen.getByText("10 raw calls · 4 imports")).toBeInTheDocument();
    expect(screen.getByText("exact or inferred · 1 external · 0 unresolved · 13 pending")).toBeInTheDocument();
    expect(screen.getByText("Partially parsed")).toBeInTheDocument();
    expect(screen.getByText(/No call or import is resolved to a symbol or file/)).toBeInTheDocument();
    expect(screen.getByText(/1 file could not be parsed completely/)).toBeInTheDocument();
    expect(screen.getAllByText("Pending").length).toBe(2);
    // features that do not exist stay unavailable
    expect(screen.getByRole("button", { name: /Review Pull Request/ })).toBeDisabled();
  });

  it("says plainly when reference resolution failed, and links to the scan", async () => {
    const failed = { body: envelope({ repository: { github_repo_id: 1, full_name: "acme/demo", name: "demo", index_health: "DEGRADED" },
      snapshot_state: "READY", counts: counts(), last_scan: scan("scan-9", { status: "COMPLETED_WITH_ERRORS", resolution_failed: true }) }) };
    fakeBackend({ ...projectRoutes(), [`GET ${base}/summary`]: () => failed });
    renderProjectPage(<ProjectOverview />);
    expect(await screen.findByText("Reference resolution failed in the last scan")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Scan details" })).toHaveAttribute("href", "/projects/1/scans/scan-9");
    expect(screen.queryByText("Indexing is degraded")).not.toBeInTheDocument();
  });

  it("shows degraded health without blaming resolution when resolution did not fail", async () => {
    const degraded = { body: envelope({ repository: { github_repo_id: 1, full_name: "acme/demo", name: "demo", index_health: "DEGRADED" },
      snapshot_state: "READY", counts: counts(), last_scan: scan("scan-9") }) };
    fakeBackend({ ...projectRoutes(), [`GET ${base}/summary`]: () => degraded });
    renderProjectPage(<ProjectOverview />);
    expect(await screen.findByText("Indexing is degraded")).toBeInTheDocument();
    expect(screen.queryByText("Reference resolution failed in the last scan")).not.toBeInTheDocument();
  });

  it("shows no warning for a healthy repository", async () => {
    fakeBackend({ ...projectRoutes(), [`GET ${base}/summary`]: () => summary() });
    renderProjectPage(<ProjectOverview />);
    await screen.findByText("Extracted references");
    expect(screen.queryByText("Reference resolution failed in the last scan")).not.toBeInTheDocument();
    expect(screen.queryByText("Indexing is degraded")).not.toBeInTheDocument();
  });

  it("never invents numbers when statistics fail to load", async () => {
    fakeBackend({ ...projectRoutes(), [`GET ${base}/summary`]: () => ({ status: 500, body: { detail: "db down" } }) });
    renderProjectPage(<ProjectOverview />);
    expect(await screen.findByText("Could not load repository statistics")).toBeInTheDocument();
    expect(screen.queryByText("0")).not.toBeInTheDocument();
    expect(screen.getAllByText("Not available yet").length).toBeGreaterThan(0);
  });

  it("checks source availability only when asked", async () => {
    const be = fakeBackend({ ...projectRoutes(), [`GET ${base}/summary`]: () => summary(),
      [`GET ${base}/snapshot`]: () => ({ body: envelope({ snapshot_id: "x", kind: "MAIN", status: "READY", commit_sha: COMMIT, branch_name: "main", created_at: null, ready_at: null, last_scan: null, source: { checked: true, available: false, reason: "CLONE_MISSING" } }) }) });
    renderProjectPage(<ProjectOverview />);
    await screen.findByText("Extracted references");
    expect(be.count("/snapshot")).toBe(0);
    await userEvent.click(screen.getByRole("button", { name: "Check source availability" }));
    expect(await screen.findByText(/Unavailable \(clone missing\)/)).toBeInTheDocument();
    expect(be.calls.find((c) => c.path.endsWith("/snapshot")).search.get("check_source")).toBe("true");
  });

  it("refetches statistics after a rescan is started (cache invalidation)", async () => {
    let n = 0;
    const be = fakeBackend({ ...projectRoutes(), [`GET ${base}/summary`]: () => summary(counts({ files_total: 3 + n++ })),
      [`POST ${base}/clone`]: () => ({ status: 202, body: { message: "ok", repository: "acme/demo", status: READY_STATUS } }) });
    renderProjectPage(<ProjectOverview />);
    await screen.findByText("Extracted references");
    expect(be.count("/summary")).toBe(1);
    await userEvent.click(screen.getByRole("button", { name: /Refresh and rescan/ }));
    await waitFor(() => expect(be.count("/summary")).toBe(2));
    expect(be.calls.some((c) => c.method === "POST" && c.path.endsWith("/clone"))).toBe(true);
  });
});

describe("scan history", () => {
  const routes = (over = {}) => ({ ...projectRoutes(), [`GET ${base}/summary`]: () => summary(),
    [`GET ${base}/scans`]: (url) => { const off = Number(url.searchParams.get("offset") || 0);
      return { body: envelope([scan(`scan-${off}`, off ? {} : { status: "COMPLETED_WITH_ERRORS", error_message: "1 file failed", files_failed: 1, scan_type: "FULL" })], page({ limit: 20, offset: off, returned: 1, has_more: off === 0 })) }; },
    ...over });

  it("lists every recorded scan with real counts, status and commit", async () => {
    fakeBackend(routes());
    renderProjectPage(<ProjectScans />, { route: "/projects/1/scans", path: "scans" });
    expect(await screen.findByText("Completed with errors")).toBeInTheDocument();
    expect(screen.getByText("Initial or full scan", { selector: "td" })).toBeInTheDocument();
    expect(screen.getAllByText(COMMIT.slice(0, 7)).length).toBeGreaterThan(0);
    expect(screen.getByRole("link", { name: /Open \(has errors\)/ })).toBeInTheDocument();
  });

  it("paginates the history", async () => {
    const be = fakeBackend(routes());
    renderProjectPage(<ProjectScans />, { route: "/projects/1/scans", path: "scans" });
    await userEvent.click(await screen.findByRole("button", { name: /Next/ }));
    await waitFor(() => expect(be.calls.filter((c) => c.path.endsWith("/scans")).map((c) => c.search.get("offset"))).toEqual(["0", "20"]));
  });

  it("does not claim past scans have per-scan file results", async () => {
    fakeBackend(routes({ [`GET ${base}/scans/scan-0`]: () => ({ body: envelope({ scan: scan("scan-0", { error_message: "bad" }), problems_scope: "CURRENT_SNAPSHOT",
      current_problem_counts: { PARTIAL: 1 }, current_problem_files: [{ file_path: "src/p.py", language: "python", parse_status: "PARTIAL", quality: parse("PARTIAL", "syntax error"), line_count: 4 }], current_problem_files_truncated: false }) }) }));
    renderProjectPage(<ProjectScanDetail />, { route: "/projects/1/scans/scan-0", path: "scans/:scanId" });
    expect(await screen.findByText("Not per-scan results")).toBeInTheDocument();
    expect(screen.getByText("src/p.py")).toBeInTheDocument();
    expect(screen.getByText("Errors reported by this scan")).toBeInTheDocument();
    expect(screen.queryByText(/files added in this scan/i)).not.toBeInTheDocument();
  });

  it("marks a scan whose reference resolution failed", async () => {
    fakeBackend(routes({ [`GET ${base}/scans/scan-0`]: () => ({ body: envelope({ scan: scan("scan-0", { resolution_failed: true,
      error_message: "reference resolution failed: StringDataRightTruncation: value too long (log ref ab12cd34)" }), problems_scope: "CURRENT_SNAPSHOT",
      current_problem_counts: {}, current_problem_files: [], current_problem_files_truncated: false }) }) }));
    renderProjectPage(<ProjectScanDetail />, { route: "/projects/1/scans/scan-0", path: "scans/:scanId" });
    expect(await screen.findByText(/Failed: references were left pending/)).toBeInTheDocument();
    expect(screen.getByText(/log ref ab12cd34/)).toBeInTheDocument();
  });

  it("shows the empty state", async () => {
    fakeBackend(routes({ [`GET ${base}/scans`]: () => ({ body: envelope([], page({ limit: 20 })) }) }));
    renderProjectPage(<ProjectScans />, { route: "/projects/1/scans", path: "scans" });
    expect(await screen.findByText("No scans recorded")).toBeInTheDocument();
  });
});

describe("repository switching and snapshot isolation", () => {
  const REPO2 = { ...REPO, id: 2, name: "other", full_name: "acme/other" };
  const two = (extra = {}) => ({
    "GET /api/repositories": () => ({ body: { total: 2, repositories: [REPO, REPO2] } }),
    [`GET ${base}/status`]: () => ({ body: READY_STATUS }),
    "GET /api/repositories/2/status": () => ({ body: { ...READY_STATUS, github_repo_id: 2, commit_sha: "c".repeat(40) } }),
    [`GET ${base}/tree`]: () => ({ body: dirListing("", [], [file("only_in_one.py")]) }),
    "GET /api/repositories/2/tree": () => ({ body: dirListing("", [], [file("only_in_two.py")]) }),
    ...extra,
  });
  const tree = (client, id) => render(
    <QueryClientProvider client={client}><MemoryRouter initialEntries={[`/projects/${id}/knowledge-base`]}>
      <Routes><Route path="projects/:projectId" element={<ProjectLayout />}><Route path="knowledge-base" element={<KnowledgeBase />} /></Route></Routes>
    </MemoryRouter></QueryClientProvider>);

  it("never shows one repository's data for another and requests the right ids", async () => {
    const be = fakeBackend(two());
    const client = createQueryClient();
    const first = tree(client, 1);
    await screen.findByText("only_in_one.py");
    first.unmount();
    tree(client, 2);
    await screen.findByText("only_in_two.py");
    expect(screen.queryByText("only_in_one.py")).not.toBeInTheDocument();
    expect(be.calls.filter((c) => c.path.endsWith("/tree")).map((c) => c.path)).toEqual([`${base}/tree`, "/api/repositories/2/tree"]);
  });

  it("keeps cache keys separate per repository and snapshot generation", async () => {
    fakeBackend(two());
    const client = createQueryClient();
    tree(client, 1);
    await screen.findByText("only_in_one.py");
    const keys = client.getQueryCache().getAll().map((q) => q.queryKey.slice(0, 3));
    expect(new Set(keys.map((k) => k[1]))).toEqual(new Set(["1"]));
    expect(keys.every((k) => k[2].startsWith(COMMIT))).toBe(true);
  });

  it("drops cached answers of an older snapshot when a new one is published", async () => {
    let status = READY_STATUS;
    fakeBackend({ ...two(), [`GET ${base}/status`]: () => ({ body: status }) });
    const client = createQueryClient();
    const view = tree(client, 1);
    await screen.findByText("only_in_one.py");
    const oldKey = client.getQueryCache().getAll()[0].queryKey[2];
    // the page is polled while scanning; emulate a new snapshot becoming ready
    status = { ...READY_STATUS, commit_sha: "d".repeat(40), ready_at: "2026-02-02T00:00:00Z" };
    view.unmount();
    tree(client, 1);
    await waitFor(() => expect(client.getQueryCache().getAll().every((q) => q.queryKey[2] !== oldKey || q.queryKey[0] !== "retrieval")).toBe(true));
  });
});

describe("symbol brief fixture sanity", () => { it("uses distinct qualified names", () => expect(brief("a", "x").qualified_name).not.toBe("x")); });
