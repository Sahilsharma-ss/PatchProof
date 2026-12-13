import { Link, useParams } from "react-router-dom";
import { ArrowLeft, Bot, Clock, Coins, Cpu, Wrench } from "lucide-react";

import { Card } from "../../components/common/Card";
import { MetricCard } from "../../components/common/MetricCard";
import { ErrorState, Notice, Skeleton } from "../../components/common/feedback";
import { useProject } from "../../components/layout/ProjectLayout";
import { RunReport } from "../../components/usage/RunReport";
import { StatusWithReason } from "../../components/usage/Usage";
import { agentLabel, reasonText, usd } from "../../utils/usage";
import { useReview } from "../../hooks/usage";

const ACTIVE = new Set(["PENDING", "RUNNING"]);
import { durationBetween, fullDate, nf, shortSha } from "../../utils/format";

const seconds = (ms) => (ms === null || ms === undefined ? null : `${(ms / 1000).toFixed(1)} s`);

function RunCard({ run }) {
  const unfinished = run.status !== "COMPLETED";
  return (
    <Card id={`run-${run.run_id}`} title={`${agentLabel(run.agent)} agent`} icon={Bot}
      action={<StatusWithReason status={run.status} reason={run.status_reason} compact />}>
      {unfinished && (reasonText(run.status_reason) || run.error) && (
        <div className="mb-4">
          <Notice tone="warning" title="This run did not complete">
            {reasonText(run.status_reason) || run.error}
          </Notice>
        </div>
      )}
      <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <MetricCard label="Tokens" icon={Cpu} value={nf.format(run.tokens)} />
        <MetricCard label="Estimated cost" icon={Coins} value={usd(run.cost_usd)}
          hint={run.cost_unknown_calls ? `${run.cost_unknown_calls} call(s) without a known price` : undefined} />
        <MetricCard label="LLM API calls" icon={Bot} value={nf.format(run.llm_calls)} />
        <MetricCard label="Tool calls" icon={Wrench} value={nf.format(run.tool_calls)} />
        <MetricCard label="Duration" icon={Clock} value={seconds(run.wall_ms)} />
      </div>
      <p className="mb-4 font-mono text-xs text-subtle">{run.provider} · {run.model} · prompt {run.prompt_version}</p>
      <RunReport run={run} />
    </Card>
  );
}

export default function ReviewDetail() {
  const { reviewId } = useParams();
  const { project } = useProject();
  const q = useReview(project.id, reviewId);
  const back = (
    <Link to={`/projects/${project.id}/reviews`} className="inline-flex items-center gap-1 text-sm text-muted hover:text-fg">
      <ArrowLeft size={14} aria-hidden="true" /> Review Runs
    </Link>
  );

  if (q.isError) {
    return <div className="space-y-4">{back}<ErrorState title="Could not load this review" message={q.error.message} onRetry={q.refetch} /></div>;
  }
  if (q.isPending) return <div className="space-y-4">{back}<Skeleton className="h-40" /></div>;
  const v = q.data;
  if (!v.available) {
    return <div className="space-y-4">{back}<Notice tone="neutral" title="Agent usage is not recorded yet">{v.detail}</Notice></div>;
  }

  return (
    <div className="space-y-6">
      {back}
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Review of pull request #{v.pr_number}</h1>
          <p className="mt-1 text-sm text-muted">
            Head <span className="font-mono" title={v.head_sha}>{shortSha(v.head_sha)}</span>, base{" "}
            <span className="font-mono" title={v.base_commit_sha || ""}>{shortSha(v.base_commit_sha) || "—"}</span>
            {" "}· {v.trigger} · <span title={fullDate(v.created_at)}>{fullDate(v.created_at)}</span>
            {v.finished_at && ` · ${durationBetween(v.started_at || v.created_at, v.finished_at)}`}
          </p>
        </div>
        <StatusWithReason status={v.status} reason={v.status_reason} />
      </header>
      {v.findings_final === false && (
        <Notice tone="warning" title={ACTIVE.has(v.status) ? "This review is still running" : "This review did not finish"}>
          {ACTIVE.has(v.status)
            ? "Its findings are shown once it finishes. This page updates by itself."
            : "It was stopped before its results were published, so its findings are not shown. Run the review again for results."}
        </Notice>
      )}
      <p className="text-sm text-muted">
        Findings are <strong>suspected</strong>: the code each one quotes was re-read at the pinned commit and says what was
        quoted, but nothing has been executed. Findings whose evidence could not be confirmed are kept as rejected. Total for this review: {nf.format(v.tokens)} tokens, {usd(v.cost_usd)}, {v.llm_calls} LLM calls,
        {" "}{v.tool_calls} tool calls.
      </p>
      {v.runs.length === 0 ? (
        <p className="text-sm text-subtle">No agent ran in this review.</p>
      ) : (
        v.runs.map((r) => <RunCard key={r.run_id} run={r} />)
      )}
    </div>
  );
}
