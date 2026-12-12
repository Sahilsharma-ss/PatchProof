import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { AuthProvider } from "../../context/AuthContext";
import { createQueryClient } from "../../query/client";
import { fakeBackend } from "../../test/harness";
import Dashboard from "./Dashboard";

const me = { body: { user: { login: "dev", name: "Dev" } } };
const repos = { body: { total: 0, repositories: [] } };
const statuses = { PENDING: 0, RUNNING: 1, COMPLETED: 3, INCOMPLETE: 0, BUDGET_EXHAUSTED: 0, FAILED: 1 };

function renderDashboard() {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter><AuthProvider><Dashboard /></AuthProvider></MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("dashboard agent usage", () => {
  it("shows the user's consumed and remaining limits and review statuses from the usage API", async () => {
    fakeBackend({
      "GET /api/auth/me": () => me, "GET /api/repositories": () => repos,
      "GET /api/usage/me": () => ({ body: {
        available: true, scope: "user", window: "month", since: "2026-12-01T00:00:00+00:00",
        consumed: { tokens: 2000, cost_usd: "0.050000", llm_calls: 4, tool_calls: 9 },
        limits: { tokens: 10000, cost_usd: "25.00", llm_calls: 500, tool_calls: null },
        remaining: {}, review_statuses: statuses,
        by_agent: [{ agent: "LOGIC", runs: 5, tokens: 2000, cost_usd: "0.050000", llm_calls: 4, tool_calls: 9,
          cost_unknown_calls: 0, avg_wall_ms: null, statuses }],
      } }),
    });
    renderDashboard();
    const section = await screen.findByRole("region", { name: /Agent usage this month/ });
    expect(within(section).getByText("8,000 left of 10,000")).toBeInTheDocument();
    expect(within(section).getByText("$24.95 left of $25.00")).toBeInTheDocument();
    expect(within(section).getByText("No limit configured")).toBeInTheDocument();
    expect(within(section).getAllByText("Running").length).toBeGreaterThan(0);
    expect(within(section).getByText("Logic")).toBeInTheDocument();
    expect(await screen.findByText("Completed review runs this month (UTC)")).toBeInTheDocument();
  });

  it("keeps review metrics unavailable when the backend does not record usage", async () => {
    fakeBackend({
      "GET /api/auth/me": () => me, "GET /api/repositories": () => repos,
      "GET /api/usage/me": () => ({ body: { available: false, detail: "Agent usage tracking is not set up on this database yet." } }),
    });
    renderDashboard();
    expect(await screen.findByText("Agent usage is not recorded yet")).toBeInTheDocument();
    expect(screen.getByText("Completed review runs")).toBeInTheDocument();
    expect(screen.getAllByText("Not available yet").length).toBeGreaterThanOrEqual(4);
  });
});
