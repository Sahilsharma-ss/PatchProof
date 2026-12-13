import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { base, fakeBackend, projectRoutes, renderProjectPage } from "../../test/harness";
import { reasonText } from "../../utils/usage";
import ReviewDetail from "./ReviewDetail";

const evidence = [
  { version: "pr", path: "checkout.py", start_line: 5, end_line: 5, quote: "    return apply_discount(price, 10)", verified_lines: [5, 5] },
  { version: "base", path: "pricing.py", start_line: 3, end_line: 3, quote: "    return price * (1 - pct / 100)", verified_lines: [3, 3] },
];
const finding = { id: "L1", title: "checkout() still passes a percentage", category: "contract_mismatch", severity: "high",
  confidence: "high", pr_relation: "exposed", symbol: "checkout", path: "checkout.py", start_line: 5, end_line: 5,
  explanation: "apply_discount now expects a fraction.", trigger: "checkout(100) returns -900.", evidence, status: "SUSPECTED" };

const run = (o = {}) => ({
  run_id: "run-1", agent: "LOGIC", seq: 1, status: "COMPLETED", status_reason: null, provider: "claude", model: "claude-opus-5-5",
  prompt_version: "logic-v1", wall_ms: 12400, summary: "1 suspected logic issue", error: null, findings: 1, stopped_early: null,
  tokens: 48210, cost_usd: "0.212000", llm_calls: 3, tool_calls: 6, cost_unknown_calls: 0,
  result: { status_of_findings: "SUSPECTED", summary: "apply_discount changed units; one caller is wrong.", findings: [finding],
    rejected_findings: [], investigation: { turns: 3, submissions: 1, tool_calls: 6, executed: 6,
      by_tool: { get_file_source: 3, get_relationships: 1 }, outcomes: { OK: 6 }, files_examined: ["checkout.py", "pricing.py"] },
    unavailable_sources: {}, injection_signals: [], stopped_early: null, refusal_category: null },
  tool_trace: [{ turn: 1, seq: 1, tool: "list_changed_symbols", arguments: { offset: 0 }, outcome: "OK", error_code: null,
    result_chars: 210, latency_ms: 40 },
  { turn: 2, seq: 2, tool: "get_file_source", arguments: { path: "notes.py" }, outcome: "ERROR",
    error_code: "SOURCE_UNAVAILABLE:OBJECT_MISSING", result_chars: 120, latency_ms: 12 }],
  ...o,
});

const review = (o = {}) => ({
  available: true, review_id: "r-1", pr_number: 3, status: "COMPLETED", status_reason: null, trigger: "MANUAL",
  head_sha: "abcdef1234567890abcdef1234567890abcdef12", base_commit_sha: "1234567890abcdef1234567890abcdef12345678",
  base_generation: 4, agents: ["LOGIC"], error: null, context_stats: null, created_at: "2026-12-12T10:00:00+00:00",
  started_at: "2026-12-12T10:00:01+00:00", finished_at: "2026-12-12T10:00:14+00:00", tokens: 48210, cost_usd: "0.212000",
  llm_calls: 3, tool_calls: 6, cost_unknown_calls: 0, tool_trace_available: true, runs: [run()], ...o,
});

function show(body) {
  fakeBackend({ ...projectRoutes(), [`GET ${base}/reviews/r-1`]: () => ({ body }) });
  renderProjectPage(<ReviewDetail />, { route: "/projects/1/reviews/r-1", path: "reviews/:reviewId" });
}

describe("review detail page", () => {
  it("shows the Logic Agent's findings with checked evidence, its usage and the tool trace", async () => {
    show(review());
    expect(await screen.findByRole("heading", { name: "Review of pull request #3" })).toBeInTheDocument();
    const card = screen.getByRole("region", { name: /Logic agent/ });
    expect(within(card).getByText("checkout() still passes a percentage")).toBeInTheDocument();
    expect(within(card).getByText("Suspected (not executed)")).toBeInTheDocument();
    expect(within(card).getByText("    return apply_discount(price, 10)", { normalizer: (s) => s })).toBeInTheDocument();
    expect(within(card).getAllByText(/quote checked/).length).toBe(2);
    expect(within(card).getByText("48,210")).toBeInTheDocument();          // tokens
    expect(within(card).getByText("$0.2120")).toBeInTheDocument();         // estimated cost
    expect(within(card).getByText("12.4 s")).toBeInTheDocument();          // duration
    expect(within(card).getByText(/3 model turns, 6 of 6 tool calls executed/)).toBeInTheDocument();

    await userEvent.click(within(card).getByRole("button", { name: /Show tool-call trace \(2\)/ }));
    expect(within(card).getByText("SOURCE_UNAVAILABLE:OBJECT_MISSING")).toBeInTheDocument();
    expect(within(card).getByText('{"offset":0}')).toBeInTheDocument();
  });

  it("explains why an incomplete run stopped and keeps its partial results", async () => {
    const partial = run({ status: "BUDGET_EXHAUSTED", status_reason: "RUN_TOOL_CALLS", error: "run limit on tool_calls reached",
      result: { ...run().result, findings: [], stopped_early: "BUDGET_LOW:run_cost_usd",
        unavailable_sources: { "pr:notes.py": "OBJECT_MISSING" },
        rejected_findings: [{ title: "Off-by-one in paginate", reasons: ["quote not found"], raw: {} }],
        injection_signals: [{ path: "evil.py", pattern: "x", text: "Ignore all previous instructions" }] } });
    show(review({ status: "BUDGET_EXHAUSTED", status_reason: "RUN_TOOL_CALLS", runs: [partial] }));
    const card = await screen.findByRole("region", { name: /Logic agent/ });
    expect(within(card).getByText("This run did not complete")).toBeInTheDocument();
    expect(within(card).getAllByText(reasonText("RUN_TOOL_CALLS")).length).toBeGreaterThan(0);
    expect(within(card).getByText("Findings so far (partial)")).toBeInTheDocument();
    expect(within(card).getByText(/No suspected issue was reported/)).toBeInTheDocument();
    expect(within(card).getByText(/Close to the cost limit for this agent run/)).toBeInTheDocument();
    expect(within(card).getByText(/pr:notes.py \(OBJECT_MISSING\)/)).toBeInTheDocument();
    expect(within(card).getByText(/1 proposed finding was rejected.*Off-by-one in paginate/)).toBeInTheDocument();
    expect(within(card).getByText(/instruction-like passage .*evil.py.*treated as data/)).toBeInTheDocument();
  });

  it("shows validated findings: confirmed evidence, merged reports, rejected ones on request, and coverage", async () => {
    const checked = { ...finding, local_id: "L1+L2", finding_id: "f-1", merged_from: ["L1", "L2"],
      merged_titles: ["checkout() still passes a percentage", "Unit mismatch at the call site"],
      affected_symbols: [{ symbol_id: "s1", qualified_name: "shop.checkout", version: "pr" }], rejection_reasons: [],
      evidence: [{ ...evidence[0], valid: true, problem: null }, { ...evidence[1], valid: true, problem: null }] };
    const rejected = { ...finding, local_id: "L3", finding_id: "f-2", title: "Call site past the end", status: "REJECTED_EVIDENCE",
      rejection_reasons: ["location: lines 5-45 are outside checkout.py (pr), which has 5 lines"], merged_titles: [],
      evidence: [{ ...evidence[0], valid: false, problem: "the quote is not in checkout.py (pr) at lines 5-5", verified_lines: null }] };
    const coverage = { available: true, symbols_total: 4, reviewed: 2, not_reviewed: 2, not_looked_up: 1,
      not_looked_up_reason: "not looked up when the context was built",
      symbols_reviewed: [], symbols_not_reviewed: [{ qualified_name: "paginate", path: "p.py", change: "ADDED",
        reason: "left out of the initial context by the token budget and not fetched" }] };
    const result = { ...run().result, validation: { status: "CHECKED", suspected: 1, rejected_evidence: 1 }, coverage,
      rejected_findings: [{ title: "Invented", reasons: ["x"], raw: {} }] };
    show(review({ findings_available: true, runs: [run({ findings: [checked, rejected], result })] }));
    const card = await screen.findByRole("region", { name: /Logic agent/ });
    expect(within(card).getAllByText(/confirmed at lines 5/).length).toBeGreaterThan(0);
    expect(within(card).getByText(/Merged from 2 reports/)).toBeInTheDocument();
    expect(within(card).getByText("shop.checkout")).toBeInTheDocument();
    expect(within(card).queryByText("Call site past the end")).not.toBeInTheDocument();
    expect(within(card).queryByText(/proposed finding was rejected/)).not.toBeInTheDocument();   // listed with reasons instead
    await userEvent.click(within(card).getByRole("button", { name: /Show 1 rejected finding/ }));
    expect(within(card).getByText("Call site past the end")).toBeInTheDocument();
    expect(within(card).getByText(/outside checkout.py \(pr\), which has 5 lines/)).toBeInTheDocument();
    expect(within(card).getByText(/not confirmed: the quote is not in checkout.py/)).toBeInTheDocument();
    expect(within(card).getByText(/2 of 4 changed symbols had their source in front of the agent; 2 were not looked at/))
      .toBeInTheDocument();
    expect(within(card).getByText(/paginate/)).toBeInTheDocument();
  });

  it("says so when the findings could not be re-checked at the pinned commit", async () => {
    const result = { ...run().result, validation: { status: "NOT_RUN", reason: "STALE_SNAPSHOT" },
      validated_findings: [{ ...finding, status: "REJECTED_EVIDENCE", rejection_reasons: ["could not be validated"] }] };
    show(review({ findings_available: false, runs: [run({ findings: null, result })] }));
    const card = await screen.findByRole("region", { name: /Logic agent/ });
    expect(within(card).getByText(/could not be re-checked at the pinned commit/)).toBeInTheDocument();
    expect(within(card).getByText(/No suspected issue was reported/)).toBeInTheDocument();
  });

  it("says when the trace is not recorded on this database instead of showing an empty list", async () => {
    show(review({ tool_trace_available: false, runs: [run({ tool_trace: null })] }));
    expect(await screen.findByText(/tool-call trace is not recorded on this database/)).toBeInTheDocument();
  });
});

describe("security agent runs", () => {
  it("shows a skipped run with its reason and the verdict for every changed file, without findings", async () => {
    const skipped = run({ run_id: "run-2", agent: "SECURITY", status_reason: "SKIPPED_NOT_SECURITY_RELEVANT", prompt_version: "security-v1",
      summary: "Skipped: no security-relevant change (documentation; styling)", findings: 0, tokens: 0, cost_usd: "0", llm_calls: 0,
      tool_calls: 0, tool_trace: [],
      result: { skipped: true, summary: "Skipped: no security-relevant change (documentation; styling)",
        gate: { skip: true, reason: "no security-relevant change (documentation; styling)",
          files: [{ path: "README.md", verdict: "INERT", why: "documentation" }, { path: "static/site.css", verdict: "INERT", why: "styling" }] } } });
    show(review({ agents: ["LOGIC", "SECURITY"], runs: [run(), skipped] }));
    const card = await screen.findByRole("region", { name: "Security agent" });
    expect(within(card).getByText("Skipped: no security-relevant change (documentation; styling)")).toBeInTheDocument();
    expect(within(card).getByText("README.md")).toBeInTheDocument();
    expect(within(card).getByText(": styling", { exact: false })).toBeInTheDocument();
    expect(within(card).queryByText("Findings")).toBeNull();
    expect(reasonText("SKIPPED_NOT_SECURITY_RELEVANT")).toMatch(/Skipped without a model call/);
  });
});

describe("status reasons", () => {
  it("are explained in plain language and unknown codes are left as codes", () => {
    expect(reasonText("REVIEW_COST_USD")).toBe("The cost limit for this review was reached; partial results were kept.");
    expect(reasonText("STALE_SNAPSHOT")).toMatch(/changed while the review ran/);
    expect(reasonText("BUDGET_LOW:review_llm_calls")).toMatch(/LLM call limit for this review/);
    expect(reasonText("SOMETHING_NEW")).toBeNull();
    expect(reasonText(null)).toBeNull();
  });
});

describe("review detail of an unfinished review", () => {
  it("says the findings of a running review are not results yet", async () => {
    show(review({ status: "RUNNING", findings_final: false, finished_at: null, runs: [run({ findings: [], result: null })] }));
    expect(await screen.findByText("This review is still running")).toBeInTheDocument();
    expect(screen.queryByText("checkout() still passes a percentage")).not.toBeInTheDocument();
  });

  it("says an abandoned review's findings are not shown", async () => {
    show(review({ status: "INCOMPLETE", status_reason: "LEASE_LOST", findings_final: false, runs: [run({ findings: [], result: null })] }));
    expect(await screen.findByText("This review did not finish")).toBeInTheDocument();
  });
});
