import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { base, fakeBackend, projectRoutes, renderProjectPage } from "../../test/harness";
import ProjectReviews from "./ProjectReviews";

const consumed = (o = {}) => ({ tokens: 120500, input_tokens: 100000, output_tokens: 20500, cost_usd: "1.234500",
  cost_unknown_calls: 0, llm_calls: 7, tool_calls: 12, llm_latency_ms: 9000, ...o });
const limits = (o = {}) => ({ tokens: 5000000, cost_usd: "25.00", llm_calls: 500, tool_calls: 2000, seconds: null, ...o });
const statuses = (o = {}) => ({ PENDING: 0, RUNNING: 0, COMPLETED: 0, INCOMPLETE: 0, BUDGET_EXHAUSTED: 0, FAILED: 0, ...o });

const usage = (o = {}) => ({
  available: true, scope: "repository", repository: "acme/demo", window: "day", since: "2026-12-12T00:00:00+00:00",
  consumed: consumed(), limits: limits({ llm_calls: null }), remaining: {},
  per_review_limits: limits({ tokens: 1500000, cost_usd: "8.00" }), per_run_limits: limits({ tokens: 600000, cost_usd: "3.00" }),
  review_statuses: statuses({ COMPLETED: 1, BUDGET_EXHAUSTED: 1 }),
  by_agent: [{ agent: "LOGIC", runs: 2, tokens: 120500, cost_usd: "1.234500", llm_calls: 7, tool_calls: 12, cost_unknown_calls: 0,
    avg_wall_ms: 41000, statuses: statuses({ COMPLETED: 1, BUDGET_EXHAUSTED: 1 }) }],
  by_pr: [{ pr_number: 3, reviews: 2, tokens: 120500, cost_usd: "1.234500", llm_calls: 7, tool_calls: 12, cost_unknown_calls: 0,
    last_review_at: "2026-12-12T10:00:00+00:00", last_status: "BUDGET_EXHAUSTED", last_status_reason: "RUN_COST_USD" }],
  ...o,
});

const review = (o = {}) => ({
  review_id: "r-1", pr_number: 3, status: "BUDGET_EXHAUSTED", status_reason: "RUN_COST_USD", trigger: "MANUAL",
  head_sha: "abcdef1234567890abcdef1234567890abcdef12", base_commit_sha: null, base_generation: 4, agents: ["LOGIC"],
  error: "run limit on cost_usd reached", context_stats: { tokens_estimate: 993, max_tokens: 12000, symbols_total: 1,
    symbols_looked_up: 1, symbols_rendered_with_source: 1, truncated: false },
  created_at: "2026-12-12T10:00:00+00:00", started_at: "2026-12-12T10:00:01+00:00", finished_at: "2026-12-12T10:00:42+00:00",
  tokens: 120500, cost_usd: "1.234500", llm_calls: 7, tool_calls: 12, cost_unknown_calls: 0,
  runs: [{ run_id: "run-1", agent: "LOGIC", seq: 1, status: "BUDGET_EXHAUSTED", status_reason: "RUN_COST_USD", provider: "claude",
    model: "claude-opus-5-5", prompt_version: "logic-v1", wall_ms: 41000, summary: null, error: null,
    tokens: 120500, cost_usd: "1.234500", llm_calls: 7, tool_calls: 12, cost_unknown_calls: 0 }],
  ...o,
});

describe("review runs page", () => {
  it("shows repository usage against its limits, by agent and by pull request, from the API", async () => {
    fakeBackend({ ...projectRoutes(), [`GET ${base}/usage`]: () => ({ body: usage() }),
      [`GET ${base}/reviews`]: () => ({ body: { available: true, total: 1, limit: 20, offset: 0, items: [review()] } }) });
    renderProjectPage(<ProjectReviews />, { route: "/projects/1/reviews", path: "reviews" });

    expect(await screen.findByText(/Repository usage today/)).toBeInTheDocument();
    expect(screen.getAllByText("120,500").length).toBeGreaterThan(0);
    expect(screen.getByText("4,879,500 left of 5,000,000")).toBeInTheDocument();
    expect(screen.getByText("$23.77 left of $25.00")).toBeInTheDocument();
    expect(screen.getByText("No limit configured")).toBeInTheDocument();          // llm_calls: null is unlimited, not zero
    const byAgent = screen.getByRole("region", { name: /By agent/ });
    expect(within(byAgent).getByText("Logic")).toBeInTheDocument();
    expect(within(byAgent).getByText("41.0 s")).toBeInTheDocument();
    const byPr = screen.getByRole("region", { name: /By pull request/ });
    expect(within(byPr).getByText("#3")).toBeInTheDocument();
    expect(within(byPr).getByText("Budget exhausted")).toBeInTheDocument();
  });

  it("lists runs, expands a review into its agent runs, and filters by status", async () => {
    const backend = fakeBackend({ ...projectRoutes(), [`GET ${base}/usage`]: () => ({ body: usage() }),
      [`GET ${base}/reviews`]: () => ({ body: { available: true, total: 1, limit: 20, offset: 0, items: [review()] } }) });
    renderProjectPage(<ProjectReviews />, { route: "/projects/1/reviews", path: "reviews" });

    const runs = await screen.findByRole("region", { name: "Runs" });
    const row = await within(runs).findByRole("button", { name: /#3/ });
    expect(within(runs).getByText("abcdef1")).toBeInTheDocument();
    await userEvent.click(row);
    expect(await within(runs).findByText("claude-opus-5-5")).toBeInTheDocument();
    expect(within(runs).getByText(/about 993 tokens of 12,000/)).toBeInTheDocument();
    expect(within(runs).getAllByText(/cost limit for this agent run was reached; partial results were kept/).length).toBe(2);
    expect(within(runs).getByRole("link", { name: /Open review/ })).toHaveAttribute("href", "/projects/1/reviews/r-1");

    await userEvent.selectOptions(within(runs).getByLabelText("Status"), "FAILED");
    await waitFor(() => expect(backend.calls.some((c) => c.path === `${base}/reviews` && c.search.get("status") === "FAILED")).toBe(true));
  });

  it("says usage is not recorded when the backend has no usage tables, instead of showing zeros", async () => {
    const off = { available: false, detail: "Agent usage tracking is not set up on this database yet (migration 0015 is not applied)." };
    fakeBackend({ ...projectRoutes(), [`GET ${base}/usage`]: () => ({ body: off }), [`GET ${base}/reviews`]: () => ({ body: off }) });
    renderProjectPage(<ProjectReviews />, { route: "/projects/1/reviews", path: "reviews" });
    await waitFor(() => expect(screen.getAllByText("Agent usage is not recorded yet").length).toBe(2));
    expect(screen.queryByText("No limit configured")).not.toBeInTheDocument();
  });

  it("shows an empty state when the repository has no reviews", async () => {
    fakeBackend({ ...projectRoutes(), [`GET ${base}/usage`]: () => ({ body: usage({ by_agent: [], by_pr: [], review_statuses: statuses() }) }),
      [`GET ${base}/reviews`]: () => ({ body: { available: true, total: 0, limit: 20, offset: 0, items: [] } }) });
    renderProjectPage(<ProjectReviews />, { route: "/projects/1/reviews", path: "reviews" });
    expect(await screen.findByText("No review runs yet")).toBeInTheDocument();
    expect(screen.getByText("No agent has run in this window.")).toBeInTheDocument();
  });
});
