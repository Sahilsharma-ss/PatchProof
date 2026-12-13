// Formatting helpers for agent usage (shared by components/usage and the pages).

export const REVIEW_STATUSES = ["PENDING", "RUNNING", "COMPLETED", "INCOMPLETE", "BUDGET_EXHAUSTED", "FAILED"];

/** Agent names are what the backend recorded (e.g. LOGIC); shown as "Logic". */
export const agentLabel = (name) => (name ? name.charAt(0) + name.slice(1).toLowerCase().replace(/_/g, " ") : "—");

export const usd = (v, digits = 4) => (v === null || v === undefined ? "—" : `$${Number(v).toFixed(digits)}`);

export const windowLabel = (report) => (report.window === "month" ? "this month (UTC)" : "today (UTC)");

const SCOPES = { RUN: "this agent run", REVIEW: "this review", REPOSITORY: "the repository", USER: "your account" };
const DIMS = { TOKENS: "token", COST_USD: "cost", LLM_CALLS: "LLM call", TOOL_CALLS: "tool call", SECONDS: "time" };

const REASONS = {
  STALE_SNAPSHOT: "The pull request or its base changed while the review ran; results are for the earlier version.",
  NO_RESULT: "The model ended without submitting a review.",
  MAX_TURNS: "The agent reached its maximum number of turns before submitting.",
  MODEL_REFUSAL: "The model declined to continue.",
  CONTEXT_LIMIT: "The conversation reached its size limit, so the agent was asked to submit with what it had.",
  NOT_FOUND: "The pull request could not be found.",
  DATABASE_ERROR: "A database error stopped the review.",
  INTERNAL_ERROR: "An internal error stopped the agent.",
  INVALID_OUTCOME: "The agent returned an invalid result.",
  LLM_UNAVAILABLE: "The model provider was unavailable.",
  LLM_RATE_LIMITED: "The model provider rate-limited the request.",
  LLM_TIMEOUT: "The model request timed out.",
  LLM_AUTH: "The model provider rejected the credentials.",
  LLM_BAD_REQUEST: "The model provider rejected the request.",
  CONFIGURATION_ERROR: "The agent configuration is invalid.",
  SKIPPED_NOT_SECURITY_RELEVANT: "Skipped without a model call: the pull request changes only documentation, styling, images, or comments and formatting in code.",
};

/** A plain-language explanation of a stored status reason or early stop (e.g. RUN_COST_USD, BUDGET_LOW:run_tokens). */
export function reasonText(code) {
  if (!code) return null;
  if (REASONS[code]) return REASONS[code];
  const low = /^BUDGET_LOW:(\w+?)_(\w+)$/.exec(code);
  if (low) {
    const scope = SCOPES[low[1].toUpperCase()], dim = DIMS[low[2].toUpperCase()];
    if (scope && dim) return `Close to the ${dim} limit for ${scope}: the agent was asked to submit what it could support.`;
  }
  const m = /^(RUN|REVIEW|REPOSITORY|USER)_(TOKENS|COST_USD|LLM_CALLS|TOOL_CALLS|SECONDS)$/.exec(code);
  if (m) return `The ${DIMS[m[2]]} limit for ${SCOPES[m[1]]} was reached; partial results were kept.`;
  return null;
}

/** The validated findings of a run: stored rows, else those kept in the result, else the agent's own list (older runs). */
export function runFindings(run) {
  const r = run.result;
  if (Array.isArray(run.findings)) return { list: run.findings, validated: true };
  if (r && Array.isArray(r.validated_findings)) return { list: r.validated_findings, validated: true };
  if (r && Array.isArray(r.findings)) return { list: r.findings, validated: false };
  return null;
}
