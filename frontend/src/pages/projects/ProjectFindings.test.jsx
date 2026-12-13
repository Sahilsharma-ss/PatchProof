import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { base, fakeBackend, projectRoutes, renderProjectPage } from "../../test/harness";
import ProjectFindings from "./ProjectFindings";

const f = (o = {}) => ({
  finding_id: "f-1", run_id: "run-1", review_id: "r-1", pr_number: 3, head_sha: "abcdef1234567890", agent: "LOGIC", seq: 1,
  local_id: "L1", status: "SUSPECTED", category: "contract_mismatch", severity: "high", confidence: "high",
  pr_relation: "exposed", title: "checkout() still passes a percentage", explanation: "apply_discount takes a fraction now.",
  trigger: "checkout(100) returns -900.", symbol: "checkout", path: "checkout.py", start_line: 5, end_line: 5, version: "pr",
  evidence: [{ version: "pr", path: "checkout.py", start_line: 5, end_line: 5, quote: "return apply_discount(price, 10)",
    valid: true, problem: null, verified_lines: [5, 5] }],
  affected_symbols: [], rejection_reasons: [], merged_from: [], merged_titles: [], created_at: "2026-12-12T10:00:00+00:00", ...o,
});

function show(handler) {
  const calls = [];
  fakeBackend({ ...projectRoutes(), [`GET ${base}/findings`]: (url) => { calls.push(url); return handler(url); } });
  renderProjectPage(<ProjectFindings />, { route: "/projects/1/findings", path: "findings" });
  return calls;
}

const page = (findings, counts = { SUSPECTED: 1, REJECTED_EVIDENCE: 1, VERIFIED: 0 }) =>
  ({ body: { available: true, total: findings.length, limit: 20, offset: 0, counts, findings } });

describe("project findings page", () => {
  it("lists suspected findings grouped by review with a link to the review", async () => {
    show(() => page([f()]));
    expect(await screen.findByText("checkout() still passes a percentage")).toBeInTheDocument();
    expect(screen.getByText("1 suspected")).toBeInTheDocument();
    expect(screen.getByText("1 rejected")).toBeInTheDocument();
    expect(screen.getByText("Pull request #3")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open review →" })).toHaveAttribute("href", "/projects/1/reviews/r-1");
    expect(screen.getByText(/confirmed at lines 5/)).toBeInTheDocument();
  });

  it("names the agent of each finding, now that logic and security agents both report", async () => {
    show(() => page([f(), f({ finding_id: "f-2", agent: "SECURITY", local_id: "S1", category: "injection", severity: "critical",
      title: "SQL injection in find_user", path: "app/users.py", start_line: 7, end_line: 7 })]));
    expect(await screen.findByText("SQL injection in find_user")).toBeInTheDocument();
    expect(screen.getByText("Security")).toBeInTheDocument();
    expect(screen.getByText("Logic")).toBeInTheDocument();
    expect(screen.getByText(/Issues reported by the review agents \(logic and security\)/)).toBeInTheDocument();
  });

  it("filters by status and severity through the API", async () => {
    const calls = show((url) => {
      const status = url.searchParams.get("status");
      return page(status === "REJECTED_EVIDENCE"
        ? [f({ status: "REJECTED_EVIDENCE", title: "Invented rounding bug", rejection_reasons: ["refused by the agent: no quote"] })]
        : [f()]);
    });
    await screen.findByText("checkout() still passes a percentage");
    await userEvent.selectOptions(screen.getByLabelText("Status"), "REJECTED_EVIDENCE");
    expect(await screen.findByText("Invented rounding bug")).toBeInTheDocument();
    expect(screen.getByText("refused by the agent: no quote")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Severity"), "critical");
    await screen.findByText("Invented rounding bug");
    const last = calls[calls.length - 1].searchParams;
    expect([last.get("status"), last.get("severity")]).toEqual(["REJECTED_EVIDENCE", "critical"]);
  });

  it("explains an empty result and an unavailable table", async () => {
    show(() => page([], { SUSPECTED: 0, REJECTED_EVIDENCE: 0, VERIFIED: 0 }));
    expect(await screen.findByText("No suspected findings")).toBeInTheDocument();
    expect(screen.getByText(/No findings does not mean no bugs/)).toBeInTheDocument();
  });

  it("says when findings are not stored on this database", async () => {
    show(() => ({ body: { available: false, detail: "Migration 0017 is not applied." } }));
    expect(await screen.findByText("Findings are not stored on this database yet")).toBeInTheDocument();
  });
});
