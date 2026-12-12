import { Link } from "react-router-dom";
import { CircleSlash, Clock, Loader2, Wallet } from "lucide-react";

import { StatusBadge } from "../common/StatusBadge";
import { nf } from "../../utils/format";
import { REVIEW_STATUSES, agentLabel, reasonText, usd } from "../../utils/usage";

/**
 * Agent usage building blocks. Every number shown comes from the usage API (recorded LLM and tool calls); a missing
 * limit means "no limit configured", never zero. Agent names are whatever the backend recorded, so a new agent appears
 * in every table without a frontend change.
 */

const STATUS_STYLE = {
  PENDING: { tone: "neutral", label: "Pending", icon: Clock },
  RUNNING: { tone: "info", label: "Running", icon: Loader2, spinning: true },
  COMPLETED: { tone: "success", label: "Completed" },
  INCOMPLETE: { tone: "warning", label: "Incomplete" },
  BUDGET_EXHAUSTED: { tone: "warning", label: "Budget exhausted", icon: Wallet },
  FAILED: { tone: "danger", label: "Failed" },
};

export function ReviewStatusBadge({ status }) {
  const s = STATUS_STYLE[status] || { tone: "neutral", label: status || "Unknown", icon: CircleSlash };
  return <StatusBadge tone={s.tone} icon={s.icon} spinning={s.spinning}>{s.label}</StatusBadge>;
}

/** Status badge with the stored reason code and, when it is known, what it means. Used wherever a review or run is listed. */
export function StatusWithReason({ status, reason, compact = false }) {
  const text = reasonText(reason);
  return (
    <div>
      <ReviewStatusBadge status={status} />
      {reason && <div className="mt-0.5 font-mono text-xs text-subtle">{reason}</div>}
      {text && !compact && <div className="mt-0.5 max-w-xs text-xs text-muted">{text}</div>}
    </div>
  );
}

const DIMENSIONS = [
  { key: "tokens", label: "Tokens", fmt: (v) => nf.format(v) },
  { key: "cost_usd", label: "Estimated cost", fmt: (v) => usd(v, 2) },
  { key: "llm_calls", label: "LLM API calls", fmt: (v) => nf.format(v) },
  { key: "tool_calls", label: "Tool calls", fmt: (v) => nf.format(v) },
];

/** consumed / limit with a bar; `limit` null = unlimited. */
export function UsageMeter({ label, used, limit, fmt = String }) {
  const u = Number(used || 0);
  const l = limit === null || limit === undefined ? null : Number(limit);
  const pct = l ? Math.min(100, (u / l) * 100) : 0;
  const bar = pct >= 100 ? "bg-danger" : pct >= 80 ? "bg-warning" : "bg-brand";
  return (
    <div className="rounded-lg border border-line bg-surface p-4">
      <div className="text-[13px] text-muted">{label}</div>
      <div className="mt-1.5 text-xl font-semibold tabular-nums">{fmt(u)}</div>
      {l === null ? (
        <p className="mt-2 text-xs text-subtle">No limit configured</p>
      ) : (
        <>
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-2" role="progressbar" aria-label={`${label} used`}
            aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
            <div className={`h-full ${bar}`} style={{ width: `${pct}%` }} />
          </div>
          <p className="mt-1.5 text-xs text-subtle">
            {fmt(Math.max(l - u, 0))} left of {fmt(l)}
          </p>
        </>
      )}
    </div>
  );
}

/** The four meters for one scope (user or repository) from a usage report. */
export function UsageMeters({ report }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {DIMENSIONS.map((d) => (
        <UsageMeter key={d.key} label={d.label} used={report.consumed[d.key]} limit={report.limits[d.key]} fmt={d.fmt} />
      ))}
    </div>
  );
}

/** Counts of reviews by status, only the non-zero ones. */
export function StatusCounts({ statuses }) {
  const shown = REVIEW_STATUSES.filter((s) => (statuses?.[s] || 0) > 0);
  if (shown.length === 0) return <span className="text-sm text-subtle">No reviews in this window</span>;
  return (
    <div className="flex flex-wrap gap-2">
      {shown.map((s) => (
        <span key={s} className="inline-flex items-center gap-1.5">
          <ReviewStatusBadge status={s} /> <span className="text-sm tabular-nums">{statuses[s]}</span>
        </span>
      ))}
    </div>
  );
}

const th = "px-3 py-2 text-left text-xs font-medium text-muted";
const td = "px-3 py-2 tabular-nums";

export function AgentUsageTable({ rows }) {
  if (!rows?.length) return <p className="text-sm text-subtle">No agent has run in this window.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="border-b border-line">
          <tr>
            <th className={th}>Agent</th><th className={th}>Runs</th><th className={th}>Tokens</th>
            <th className={th}>Cost</th><th className={th}>LLM calls</th><th className={th}>Tool calls</th>
            <th className={th}>Avg. time</th><th className={th}>Outcomes</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {rows.map((r) => (
            <tr key={r.agent}>
              <td className="px-3 py-2 font-medium">{agentLabel(r.agent)}</td>
              <td className={td}>{nf.format(r.runs)}</td>
              <td className={td}>{nf.format(r.tokens)}</td>
              <td className={td}>{usd(r.cost_usd)}{r.cost_unknown_calls > 0 && <span className="text-subtle" title="Calls to a model without a known price are not in the cost"> *</span>}</td>
              <td className={td}>{nf.format(r.llm_calls)}</td>
              <td className={td}>{nf.format(r.tool_calls)}</td>
              <td className={td}>{r.avg_wall_ms === null ? "—" : `${(r.avg_wall_ms / 1000).toFixed(1)} s`}</td>
              <td className="px-3 py-2"><StatusCounts statuses={r.statuses} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function PrUsageTable({ rows }) {
  if (!rows?.length) return <p className="text-sm text-subtle">No pull request was reviewed in this window.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="border-b border-line">
          <tr>
            <th className={th}>Pull request</th><th className={th}>Reviews</th><th className={th}>Tokens</th>
            <th className={th}>Cost</th><th className={th}>LLM calls</th><th className={th}>Tool calls</th><th className={th}>Last status</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {rows.map((r) => (
            <tr key={r.pr_number}>
              <td className="px-3 py-2 font-medium">#{r.pr_number}</td>
              <td className={td}>{nf.format(r.reviews)}</td>
              <td className={td}>{nf.format(r.tokens)}</td>
              <td className={td}>{usd(r.cost_usd)}</td>
              <td className={td}>{nf.format(r.llm_calls)}</td>
              <td className={td}>{nf.format(r.tool_calls)}</td>
              <td className="px-3 py-2"><StatusWithReason status={r.last_status} reason={r.last_status_reason} compact /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Reviews that ended without completing (dashboard), each with why and a link to its report. */
export function AttentionList({ items }) {
  if (!items?.length) return <p className="text-sm text-subtle">Every review you started in this window completed.</p>;
  return (
    <ul className="divide-y divide-line">
      {items.map((a) => (
        <li key={a.review_id} className="flex flex-wrap items-start justify-between gap-3 py-2.5 text-sm">
          <div className="min-w-0">
            <Link to={`/projects/${a.repository_id}/reviews/${a.review_id}`} className="font-medium hover:underline">
              {a.repository} #{a.pr_number}
            </Link>
            <p className="text-xs text-muted">{reasonText(a.status_reason) || a.error || "Stopped before completing."}</p>
          </div>
          <StatusWithReason status={a.status} reason={a.status_reason} compact />
        </li>
      ))}
    </ul>
  );
}
