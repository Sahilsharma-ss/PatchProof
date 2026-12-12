// Formatting helpers for agent usage (shared by components/usage and the pages).

export const REVIEW_STATUSES = ["PENDING", "RUNNING", "COMPLETED", "INCOMPLETE", "BUDGET_EXHAUSTED", "FAILED"];

/** Agent names are what the backend recorded (e.g. LOGIC); shown as "Logic". */
export const agentLabel = (name) => (name ? name.charAt(0) + name.slice(1).toLowerCase().replace(/_/g, " ") : "—");

export const usd = (v, digits = 4) => (v === null || v === undefined ? "—" : `$${Number(v).toFixed(digits)}`);

export const windowLabel = (report) => (report.window === "month" ? "this month (UTC)" : "today (UTC)");
