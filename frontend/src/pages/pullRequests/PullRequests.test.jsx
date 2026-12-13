import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { base, fakeBackend, page, parse, projectRoutes, renderProjectPage } from "../../test/harness";
import { slice } from "../../test/fixtures";
import PullRequestDetail from "./PullRequestDetail";
import PullRequests from "./PullRequests";

const HEAD = "71bd39c97ac872405efc691b0d801488c0f4478a";
const BASE_SHA = "8263048564bd6006b21bfa3966f8707babce41c5";
const pulls = `${base}/pulls`;
const snap = { kind: "PR", status: "READY", pr_number: 1, head_sha: HEAD, base_commit_sha: BASE_SHA, base_generation: 1, built_at: "2026-12-11T09:32:54Z" };
const env = (data, pg) => ({ snapshot: snap, data, ...(pg ? { page: pg } : {}) });
const sref = (id, name, path = "js/graph.js", line = 1) => ({ symbol_id: id, qualified_name: name, type: "FUNCTION", file_path: path, start_line: line });

const status = (over = {}) => ({
  pr_number: 1, state: "CURRENT", servable: true, reason: null, head_sha: HEAD, base_commit_sha: BASE_SHA, base_generation: 1,
  main_commit_sha: BASE_SHA, main_generation: 1, built_at: "2026-12-11T09:32:54Z", sync_pending: false,
  job: { kind: "PR_OVERLAY", status: "SUCCEEDED", attempts: 1, max_attempts: 5, queued_at: null, finished_at: null, error: null }, ...over,
});

// The layer status, the review-job status and the author's intent answer in every state, unpinned; every other layer
// request is pinned.
const STATUS_PATH = /\/(status|review-status|intent)$/;

const INTENT = { metadata: { title: "Add optional missing-edge distance", body: "Lets a caller count a gap.\nDefault keeps behaviour.",
  body_truncated: false, author: "dev", state: "open", draft: false, base_ref: "master", head_ref: "test-pr", head_sha: HEAD,
  commits: [{ sha: "71bd39c97a", message: "Add distance\n\ndetails", message_truncated: false }], commits_total: 1, head_matches_layer: true },
  error: null };

function detailRoutes(st = status(), intent = INTENT) {
  return {
    ...projectRoutes(),
    [`GET ${pulls}/1/status`]: () => ({ body: st }),
    [`GET ${pulls}/1/intent`]: () => ({ body: intent }),
    [`GET ${pulls}/1`]: () => ({ body: env({ status: st, files: { added: 0, modified: 1, deleted: 0, effective_files: 19 },
      overrides: { resolutions: 1, edges: 0 }, impact: { run_id: "r", status: "COMPLETED", truncated: false, seed_count: 1, node_count: 2, analysis_version: 1 } }) }),
    [`GET ${pulls}/1/changes/files`]: () => ({ body: env([{ path: "js/graph.js", change: "MODIFIED", language: "javascript", line_count: 270,
      is_test: false, parse: parse() }], page()) }),
    [`GET ${pulls}/1/changes/symbols`]: () => ({ body: env([{ path: "js/graph.js", change: "CONTRACT_CHANGED", qualified_name: "calculatePathDistance",
      symbol_type: "FUNCTION", start_line: 248, symbol_id: "head-1", base_symbol_id: "base-1", body_changed: true, body_unknown: false }], page()) }),
    [`GET ${pulls}/1/impact`]: () => ({ body: env({ run: { run_id: "r", status: "COMPLETED", truncated: false, seed_count: 1, node_count: 2, analysis_version: 1 },
      nodes: [
        { node_ref: "s:1", channel: "CONTRACT", node_kind: "SYMBOL", state: "IMPACTED", is_seed: true, distance: 0, file_path: "js/graph.js",
          qualified_name: "calculatePathDistance", start_line: 247, reason: "contract changed" },
        { node_ref: "s:2", channel: "BEHAVIOR", node_kind: "SYMBOL", state: "UNCERTAIN", is_seed: false, distance: 1, file_path: "js/graph.js",
          qualified_name: "getMaxFlow", start_line: 59, reason: "call resolved" },
      ] }, page()) }),
    [`GET ${pulls}/1/overrides`]: () => ({ body: env([{ kind: "CALL", ref_id: "c9", file_path: "js/app.js", line: 264, name: "getMaxFlow",
      base_resolution: "EXACT", base_target: sref("m-2", "getMaxFlow"), resolution: "EXACT", target: sref("m-2", "getMaxFlow") }], page()) }),
    [`GET ${pulls}/1/symbols/head-1`]: () => ({ body: env({ symbol_id: "head-1", name: "calculatePathDistance", qualified_name: "calculatePathDistance",
      type: "FUNCTION", file_path: "js/graph.js", language: "javascript", start_line: 248, end_line: 270, signature: "function calculatePathDistance(path, edges, missingEdgeDistance = 0)",
      return_type: null, docstring: null, definition_index: 0, complexity: 6, parameters: [
        { position: 0, name: "path", is_optional: false }, { position: 2, name: "missingEdgeDistance", default: "0", is_optional: true }],
      parent: null, children: [], metadata: {}, raw_call_count: 1 }) }),
    [`GET ${pulls}/1/symbols/head-1/relationships`]: () => ({ body: env({ symbol: sref("head-1", "calculatePathDistance"),
      callers: [{ call_id: "k1", line: 149, callee_expr: "calculatePathDistance", caller: sref("m-2", "getMaxFlow", "js/graph.js", 59), resolution: "EXACT", overridden: false }],
      calls_out: [{ call_id: "k2", line: 257, callee_expr: "edges.find", caller: null, target: null, resolution: "UNRESOLVED" }],
      edges_out: [], edges_in: [], truncated: false }) }),
    [`GET ${pulls}/1/symbols/head-1/source`]: () => ({ body: env(slice({ path: "js/graph.js", language: "javascript", commit_sha: HEAD,
      text: "function calculatePathDistance(path, edges, missingEdgeDistance = 0) {\n", start_line: 248, end_line: 248 })) }),
    [`GET ${base}/symbols/base-1/source`]: () => ({ body: { snapshot: null, data: slice({ path: "js/graph.js", language: "javascript", commit_sha: BASE_SHA,
      text: "function calculatePathDistance(path, edges) {\n", start_line: 247, end_line: 247 }) } }),
  };
}

const renderDetail = () => renderProjectPage(<PullRequestDetail />, { route: "/projects/1/pull-requests/1", path: "pull-requests/:prNumber" });

describe("pull request list", () => {
  it("lists analysed pull requests with their state and links to each", async () => {
    fakeBackend({ ...projectRoutes(), [`GET ${pulls}`]: () => ({ body: { data: [{ pr_number: 1, state: "CURRENT", servable: true, head_sha: HEAD,
      base_generation: 1, built_at: "2026-12-11T09:32:54Z", sync_pending: false }], page: page({ returned: 1 }) } }) });
    renderProjectPage(<PullRequests />, { route: "/projects/1/pull-requests", path: "pull-requests" });
    expect(await screen.findByRole("link", { name: "#1" })).toHaveAttribute("href", "/projects/1/pull-requests/1");
    expect(screen.getByText("Analysed")).toBeInTheDocument();
    expect(screen.getByText("71bd39c")).toBeInTheDocument();
  });

  it("explains how a pull request gets here when there is none", async () => {
    fakeBackend({ ...projectRoutes(), [`GET ${pulls}`]: () => ({ body: { data: [], page: page() } }) });
    renderProjectPage(<PullRequests />, { route: "/projects/1/pull-requests", path: "pull-requests" });
    expect(await screen.findByText("No pull requests yet")).toBeInTheDocument();
  });
});

describe("pull request detail", () => {
  it("shows changed files, declarations, impact and re-checked references, every request pinned to the head", async () => {
    const be = fakeBackend(detailRoutes());
    renderDetail();
    const decls = await screen.findByRole("region", { name: "Changed declarations" });
    expect(await within(decls).findByText("calculatePathDistance")).toBeInTheDocument();
    expect(within(decls).getByText("Signature changed")).toBeInTheDocument();
    const files = screen.getByRole("region", { name: "Changed files" });
    expect(await within(files).findByText("js/graph.js")).toBeInTheDocument();
    const impact = screen.getByRole("region", { name: "Possibly affected code" });
    expect(await within(impact).findByText("getMaxFlow")).toBeInTheDocument();
    expect(within(impact).getByText("changed here")).toBeInTheDocument();                            // the seed is marked
    expect(await screen.findByText(/1 of 1 resolve to the same target/)).toBeInTheDocument();       // honest about no-op re-checks
    expect(screen.getByText("Pull request title, description, author, branches and commit messages (read live from GitHub)")).toBeInTheDocument();
    const pinned = be.calls.filter((c) => c.path.startsWith(`${pulls}/1`) && !STATUS_PATH.test(c.path));
    expect(pinned.length).toBeGreaterThan(0);
    pinned.forEach((c) => expect(c.search.get("head_sha")).toBe(HEAD));
  });

  it("opens a declaration: signature, callers, unresolved calls, and code before and after", async () => {
    const user = userEvent.setup();
    const be = fakeBackend(detailRoutes());
    renderDetail();
    await user.click(await screen.findByRole("button", { name: "Show details of calculatePathDistance" }));
    expect(await screen.findByText("function calculatePathDistance(path, edges, missingEdgeDistance = 0)")).toBeInTheDocument();
    expect(screen.getByText("(path, missingEdgeDistance = 0)")).toBeInTheDocument();
    const decls = screen.getByRole("region", { name: "Changed declarations" });
    expect(await within(decls).findByText("getMaxFlow")).toBeInTheDocument();                      // the caller
    expect(within(decls).getByText("edges.find")).toBeInTheDocument();                             // the unresolved call
    expect(screen.getByText(/Before: main branch at 8263048/)).toBeInTheDocument();
    expect(screen.getByText(/After: pull request head 71bd39c/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByText("Indexed commit")).toHaveLength(2));               // two code views
    expect(be.calls.some((c) => c.path === `${base}/symbols/base-1/source`)).toBe(true);           // before: main branch
    expect(be.calls.some((c) => c.path === `${pulls}/1/symbols/head-1/source`)).toBe(true);         // after: PR head
  });

  it("lists the AI reviews of this pull request, filtered by its number, each linking to its report", async () => {
    const review = (id, head, findings, status = "COMPLETED") => ({ review_id: id, pr_number: 1, status, status_reason: null, head_sha: head,
      created_at: "2026-12-12T09:00:00Z", runs: [{ run_id: `${id}-r`, agent: "LOGIC", findings }] });
    const be = fakeBackend({ ...detailRoutes(), [`GET ${base}/reviews`]: () => ({ body: { available: true, total: 2, limit: 10, offset: 0,
      items: [review("rv-2", HEAD, 2), review("rv-1", BASE_SHA, 0)] } }) });
    renderDetail();
    const reviews = await screen.findByRole("region", { name: "AI reviews of this pull request" });
    expect(await within(reviews).findByText("2 suspected finding(s)")).toBeInTheDocument();
    expect(within(reviews).getByText("older commit")).toBeInTheDocument();                       // the review of a previous head
    const links = within(reviews).getAllByRole("link", { name: "Open review →" });
    expect(links[0]).toHaveAttribute("href", "/projects/1/reviews/rv-2");
    expect(be.calls.find((c) => c.path === `${base}/reviews`).search.get("pr_number")).toBe("1");
  });

  it("says when no review has run for the pull request", async () => {
    fakeBackend({ ...detailRoutes(), [`GET ${base}/reviews`]: () => ({ body: { available: true, total: 0, limit: 10, offset: 0, items: [] } }) });
    renderDetail();
    expect(await screen.findByText("No review yet")).toBeInTheDocument();
  });

  it("shows the author's title, description and commits as plain text", async () => {
    const evil = { ...INTENT, metadata: { ...INTENT.metadata, body: "<b>bold</b> <script>alert(1)</script>" } };
    fakeBackend(detailRoutes(status(), evil));
    renderDetail();
    const card = await screen.findByRole("region", { name: "Author's description" });
    expect(await within(card).findByText("Add optional missing-edge distance")).toBeInTheDocument();
    expect(within(card).getByText("<b>bold</b> <script>alert(1)</script>")).toBeInTheDocument();   // escaped, not rendered
    expect(card.querySelector("script")).toBeNull();
    expect(within(card).getByText("test-pr → master")).toBeInTheDocument();
    expect(within(card).getByText("Add distance")).toBeInTheDocument();                              // first line of the message
    expect(await screen.findByText(": Add optional missing-edge distance")).toBeInTheDocument();      // title in the heading
  });

  it("says why the description is missing", async () => {
    fakeBackend(detailRoutes(status(), { metadata: null, error: "GITHUB_UNAVAILABLE" }));
    renderDetail();
    expect(await screen.findByText("Description not available")).toBeInTheDocument();
    expect(screen.getByText(/GitHub could not be reached right now/)).toBeInTheDocument();
  });

  it("warns when GitHub has a newer commit than the analysed one", async () => {
    fakeBackend(detailRoutes(status(), { ...INTENT, metadata: { ...INTENT.metadata, head_sha: "c".repeat(40), head_matches_layer: false } }));
    renderDetail();
    expect(await screen.findByText("GitHub has a newer commit")).toBeInTheDocument();
  });

  it("shows the description even while the analysis cannot be served", async () => {
    fakeBackend(detailRoutes(status({ state: "BUILDING", servable: false })));
    renderDetail();
    expect(await screen.findByText("Add optional missing-edge distance", { selector: "h3" })).toBeInTheDocument();
  });

  it("does not ask for details of a layer that cannot be served", async () => {
    const be = fakeBackend(detailRoutes(status({ state: "STALE", servable: false, reason: "base moved" })));
    renderDetail();
    expect(await screen.findByText("Details are not available right now")).toBeInTheDocument();
    expect(screen.getByText("Re-analysing (main branch moved)")).toBeInTheDocument();
    expect(be.calls.filter((c) => c.path.startsWith(`${pulls}/1`) && !STATUS_PATH.test(c.path))).toHaveLength(0);
  });
});

describe("AI review job on the pull request page", () => {
  const reviewStatus = (over = {}) => ({
    pr_number: 1, available: true, can_trigger: true, auto_review: false, pr_state: { state: "OPEN", is_draft: false, head_sha: HEAD },
    current: { head_sha: HEAD, base_generation: 1, layer_current: true, behind_pr_head: false },
    active_job: null, last_job: null, latest_review_for_head: null, reviewed: false, automatic: null, ...over,
  });
  const job = (status, over = {}) => ({ job_id: "j-1", status, trigger: "MANUAL", rerun: false, target_sha: HEAD, attempts: 1,
    max_attempts: 2, waiting_for_layer: false, outcome: null, error: null, ...over });
  const rv = (id, head, gen, over = {}) => ({ review_id: id, pr_number: 1, status: "COMPLETED", status_reason: null, head_sha: head,
    base_generation: gen, findings_final: true, created_at: "2026-12-12T09:00:00Z", runs: [{ run_id: `${id}-r`, agent: "LOGIC", findings: 1 }], ...over });
  const list = (items) => ({ body: { available: true, total: items.length, limit: 10, offset: 0, items } });

  function backend({ st, reviews = [], post }) {
    const state = { st, reviews };
    const be = fakeBackend({
      ...detailRoutes(),
      [`GET ${pulls}/1/review-status`]: () => ({ body: state.st }),
      [`GET ${base}/reviews`]: () => list(state.reviews),
      [`POST ${pulls}/1/reviews`]: (url, init) => post(JSON.parse(init.body), state),
    });
    return { be, state };
  }

  it("starts a review, follows it while queued and running, then refreshes the reviews and offers to run again", async () => {
    const user = userEvent.setup();
    const { be, state } = backend({ st: reviewStatus(), post: (body, s) => {
      s.st = reviewStatus({ active_job: job("QUEUED") });
      return { status: 202, body: { job_id: "j-1", status: "QUEUED", deduplicated: false, sent: body } };
    } });
    const { client } = renderDetail();
    const card = await screen.findByRole("region", { name: "AI reviews of this pull request" });
    await user.click(await within(card).findByRole("button", { name: "Run review for pull request #1" }));
    expect(await within(card).findByText("Review queued…")).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: /Run review/ })).not.toBeInTheDocument();      // no second click while queued
    const posts = be.calls.filter((c) => c.method === "POST");
    expect(posts).toHaveLength(1);
    expect(JSON.parse(be.fetchMock.mock.calls.find(([, i]) => i?.method === "POST")[1].body)).toEqual({ rerun: false });

    state.st = reviewStatus({ active_job: job("RUNNING") });
    await client.invalidateQueries({ queryKey: ["pr"] });
    expect(await within(card).findByText("Review running…")).toBeInTheDocument();

    const before = be.count(`${base}/reviews`);
    state.reviews = [rv("rv-9", HEAD, 1)];
    state.st = reviewStatus({ reviewed: true, last_job: job("SUCCEEDED", { outcome: "COMPLETED" }) });
    await client.invalidateQueries({ queryKey: ["pr"] });
    expect(await within(card).findByRole("button", { name: "Run again for pull request #1" })).toBeInTheDocument();
    await waitFor(() => expect(be.count(`${base}/reviews`)).toBeGreaterThan(before));                 // refreshed without a reload
    expect(await within(card).findByText("1 suspected finding(s)")).toBeInTheDocument();
  });

  it("sends rerun for Run again, and shows why a request was refused", async () => {
    const user = userEvent.setup();
    const { be } = backend({ st: reviewStatus({ reviewed: true }), post: () => ({ status: 409,
      body: { detail: "This commit already has a finished review.", code: "ALREADY_REVIEWED" } }) });
    renderDetail();
    await user.click(await screen.findByRole("button", { name: "Run again for pull request #1" }));
    expect(await screen.findByText("Already reviewed")).toBeInTheDocument();
    expect(screen.getByText("This commit already has a finished review.")).toBeInTheDocument();
    expect(JSON.parse(be.fetchMock.mock.calls.find(([, i]) => i?.method === "POST")[1].body)).toEqual({ rerun: true });
  });

  it("offers Retry review after a failed job and explains when automatic reviews stopped", async () => {
    backend({ st: reviewStatus({ last_job: job("FAILED", { error: "the provider is not configured" }), automatic: "ATTEMPTS_EXHAUSTED" }),
      post: () => ({ status: 202, body: {} }) });
    renderDetail();
    expect(await screen.findByRole("button", { name: "Retry review for pull request #1" })).toBeInTheDocument();
    expect(screen.getByText("The last review job failed")).toBeInTheDocument();
    expect(screen.getByText("the provider is not configured")).toBeInTheDocument();
    expect(screen.getByText(/Automatic review stopped after repeated attempts/)).toBeInTheDocument();
  });

  it("shows no button to a member and a waiting job while the analysis updates", async () => {
    backend({ st: reviewStatus({ can_trigger: false, active_job: job("QUEUED", { waiting_for_layer: true }) }), post: () => ({ status: 403, body: {} }) });
    renderDetail();
    expect(await screen.findByText("Waiting for the analysis to update…")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /review for pull request/ })).not.toBeInTheDocument();
  });

  it("labels reviews of the current commit and base, an older base and an older commit, and does not count unfinished findings", async () => {
    backend({ st: reviewStatus({ can_trigger: false }), post: () => ({ status: 403, body: {} }), reviews: [
      rv("rv-4", HEAD, 1, { status: "RUNNING", findings_final: false, runs: [{ run_id: "x", agent: "LOGIC", findings: null }] }),
      rv("rv-3", HEAD, 1), rv("rv-2", HEAD, 0), rv("rv-1", BASE_SHA, 0)] });
    renderDetail();
    const card = await screen.findByRole("region", { name: "AI reviews of this pull request" });
    expect(await within(card).findByText("findings appear when the review finishes")).toBeInTheDocument();
    expect(within(card).getAllByText("current")).toHaveLength(2);
    expect(within(card).getByText("older base")).toBeInTheDocument();
    expect(within(card).getByText("older commit")).toBeInTheDocument();
  });
});
