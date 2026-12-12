import { useState } from "react";
import { Link } from "react-router-dom";
import { Bot, ChevronDown, ChevronRight, FlaskConical, GitPullRequest, Gauge } from "lucide-react";

import { Card } from "../../components/common/Card";
import { EmptyState, ErrorState, Notice, Skeleton } from "../../components/common/feedback";
import { useProject } from "../../components/layout/ProjectLayout";
import { Pager } from "../../components/retrieval/Pager";
import { AgentUsageTable, PrUsageTable, StatusCounts, StatusWithReason, UsageMeters } from "../../components/usage/Usage";
import { REVIEW_STATUSES, agentLabel, usd, windowLabel } from "../../utils/usage";
import { useRepositoryUsage, useReviews } from "../../hooks/usage";
import { fullDate, nf, shortSha, timeAgo, durationBetween } from "../../utils/format";

const PAGE = 20;

function Unavailable({ detail }) {
  return (
    <Notice tone="neutral" title="Agent usage is not recorded yet">
      {detail || "The backend's database has no agent usage tables."}
    </Notice>
  );
}

function RunsDetail({ review, repoId }) {
  const stats = review.context_stats;
  return (
    <div className="space-y-3 bg-surface-2 px-4 py-3 text-sm">
      {review.runs.length === 0 ? (
        <p className="text-subtle">No agent ran in this review{review.agents?.length === 0 ? " (context only)" : ""}.</p>
      ) : (
        <table className="w-full">
          <thead>
            <tr className="text-left text-xs text-muted">
              <th className="py-1 pr-3 font-medium">Agent</th><th className="py-1 pr-3 font-medium">Status</th>
              <th className="py-1 pr-3 font-medium">Model</th><th className="py-1 pr-3 font-medium">Tokens</th>
              <th className="py-1 pr-3 font-medium">Cost</th><th className="py-1 pr-3 font-medium">LLM / tool calls</th>
              <th className="py-1 pr-3 font-medium">Findings</th><th className="py-1 pr-3 font-medium">Time</th>
            </tr>
          </thead>
          <tbody>
            {review.runs.map((r) => (
              <tr key={r.run_id} className="align-top">
                <td className="py-1 pr-3 font-medium">{agentLabel(r.agent)}</td>
                <td className="py-1 pr-3"><StatusWithReason status={r.status} reason={r.status_reason} /></td>
                <td className="py-1 pr-3 font-mono text-xs">{r.model || "—"}</td>
                <td className="py-1 pr-3 tabular-nums">{nf.format(r.tokens)}</td>
                <td className="py-1 pr-3 tabular-nums">{usd(r.cost_usd)}</td>
                <td className="py-1 pr-3 tabular-nums">{r.llm_calls} / {r.tool_calls}</td>
                <td className="py-1 pr-3 tabular-nums">
                  {r.findings === null || r.findings === undefined ? "—" : r.findings}
                  {r.rejected_findings > 0 && <span className="text-xs text-subtle"> (+{r.rejected_findings} rejected)</span>}
                  {r.stopped_early && <div className="font-mono text-xs text-subtle" title="Stopped early">{r.stopped_early}</div>}
                </td>
                <td className="py-1 pr-3 tabular-nums">{r.wall_ms === null ? "—" : `${(r.wall_ms / 1000).toFixed(1)} s`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {stats && (
        <p className="text-xs text-muted">
          Initial context: about {nf.format(stats.tokens_estimate)} tokens of {nf.format(stats.max_tokens)};{" "}
          {stats.symbols_looked_up} of {stats.symbols_total} changed symbols looked up, {stats.symbols_rendered_with_source} with source
          {stats.truncated ? " (truncated to the budget)" : ""}.
        </p>
      )}
      {review.error && <p className="break-words font-mono text-xs text-subtle">{review.error}</p>}
      <Link to={`/projects/${repoId}/reviews/${review.review_id}`} className="inline-block text-sm font-medium text-brand hover:underline">
        Open review: findings, investigation and tool trace →
      </Link>
    </div>
  );
}

function ReviewRow({ review, repoId }) {
  const [open, setOpen] = useState(false);
  const Icon = open ? ChevronDown : ChevronRight;
  return (
    <>
      <tr className="cursor-pointer hover:bg-surface-2" onClick={() => setOpen(!open)}>
        <td className="px-3 py-2">
          <button type="button" className="flex items-center gap-1 font-medium" aria-expanded={open}
            onClick={(e) => { e.stopPropagation(); setOpen(!open); }}>
            <Icon size={14} aria-hidden="true" /> #{review.pr_number}
          </button>
        </td>
        <td className="px-3 py-2"><StatusWithReason status={review.status} reason={review.status_reason} /></td>
        <td className="px-3 py-2 font-mono text-xs" title={review.head_sha || ""}>{shortSha(review.head_sha) || "—"}</td>
        <td className="px-3 py-2 text-xs">{review.trigger}</td>
        <td className="px-3 py-2 tabular-nums">{nf.format(review.tokens)}</td>
        <td className="px-3 py-2 tabular-nums">{usd(review.cost_usd)}</td>
        <td className="px-3 py-2 tabular-nums">{review.llm_calls} / {review.tool_calls}</td>
        <td className="px-3 py-2 text-xs" title={fullDate(review.created_at)}>
          {timeAgo(review.created_at)}
          {review.finished_at && <div className="text-subtle">{durationBetween(review.started_at || review.created_at, review.finished_at)}</div>}
        </td>
      </tr>
      {open && (
        <tr>
          <td colSpan={8} className="p-0"><RunsDetail review={review} repoId={repoId} /></td>
        </tr>
      )}
    </>
  );
}

function ReviewList({ repoId }) {
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const q = useReviews(repoId, { status: status || undefined, limit: PAGE, offset });

  if (q.isError) return <ErrorState title="Could not load review runs" message={q.error.message} onRetry={q.refetch} />;
  if (q.isPending) return <Skeleton className="h-32" />;
  if (!q.data.available) return <Unavailable detail={q.data.detail} />;

  const { items, total } = q.data;
  return (
    <div>
      <label className="mb-3 flex items-center gap-2 text-sm text-muted">
        Status
        <select className="rounded-md border border-line bg-surface px-2 py-1 text-fg" value={status}
          onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
          <option value="">All</option>
          {REVIEW_STATUSES.map((s) => <option key={s} value={s}>{s.replace("_", " ").toLowerCase()}</option>)}
        </select>
      </label>
      {items.length === 0 ? (
        <EmptyState icon={FlaskConical} title={status ? "No review runs with this status" : "No review runs yet"}>
          A review run analyzes one pull request with the PatchProof agents. Runs appear here with their status,
          token use and cost as soon as they start.
        </EmptyState>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-line">
          <table className="w-full text-sm">
            <thead className="border-b border-line text-left text-xs text-muted">
              <tr>
                <th className="px-3 py-2 font-medium">Pull request</th><th className="px-3 py-2 font-medium">Status</th>
                <th className="px-3 py-2 font-medium">Head</th><th className="px-3 py-2 font-medium">Trigger</th>
                <th className="px-3 py-2 font-medium">Tokens</th><th className="px-3 py-2 font-medium">Cost</th>
                <th className="px-3 py-2 font-medium">LLM / tool calls</th><th className="px-3 py-2 font-medium">Started</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {items.map((r) => <ReviewRow key={r.review_id} review={r} repoId={repoId} />)}
            </tbody>
          </table>
        </div>
      )}
      <Pager page={{ limit: PAGE, offset, returned: items.length, has_more: offset + items.length < total }}
        onOffset={setOffset} busy={q.isFetching} />
    </div>
  );
}

export default function ProjectReviews() {
  const { project } = useProject();
  const usage = useRepositoryUsage(project.id);
  const u = usage.data;

  return (
    <div className="space-y-8">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Review Runs</h1>
        <p className="mt-1 max-w-2xl text-sm text-muted">
          Every AI review of a pull request in this repository, with what it consumed. Limits are enforced by the
          backend before each model call; a review that reaches one stops with its partial results kept.
        </p>
      </header>

      {usage.isError ? (
        <ErrorState title="Could not load usage" message={usage.error.message} onRetry={usage.refetch} />
      ) : usage.isPending ? (
        <Skeleton className="h-28" />
      ) : !u.available ? (
        <Unavailable detail={u.detail} />
      ) : (
        <>
          <section aria-labelledby="repo-usage" className="space-y-3">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h2 id="repo-usage" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
                <Gauge size={17} aria-hidden="true" /> Repository usage {windowLabel(u)}
              </h2>
              <StatusCounts statuses={u.review_statuses} />
            </div>
            <UsageMeters report={u} />
            <p className="text-xs text-subtle">
              Each review is also limited to {u.per_review_limits.tokens === null ? "unlimited" : nf.format(u.per_review_limits.tokens)} tokens
              and {u.per_review_limits.cost_usd === null ? "unlimited cost" : usd(u.per_review_limits.cost_usd, 2)}; each agent run
              to {u.per_run_limits.tokens === null ? "unlimited" : nf.format(u.per_run_limits.tokens)} tokens
              and {u.per_run_limits.cost_usd === null ? "unlimited cost" : usd(u.per_run_limits.cost_usd, 2)}. Costs are estimates
              from published per-token prices.
            </p>
          </section>
          <Card id="by-agent" title="By agent" icon={Bot}><AgentUsageTable rows={u.by_agent} /></Card>
          <Card id="by-pr" title="By pull request" icon={GitPullRequest}><PrUsageTable rows={u.by_pr} /></Card>
        </>
      )}

      <section aria-labelledby="runs">
        <h2 id="runs" className="mb-3 text-lg font-semibold tracking-tight">Runs</h2>
        <ReviewList repoId={project.id} />
      </section>
    </div>
  );
}
