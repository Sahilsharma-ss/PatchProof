import { ArrowLeft, Bot, ExternalLink, FileCode2, FlaskConical, GitPullRequest, MessageSquareText, Network, Repeat, Sigma } from "lucide-react";
import { Link, useParams } from "react-router-dom";

import { LinkButton } from "../../components/common/Button";
import { Card, Row, Rows } from "../../components/common/Card";
import { EmptyState, ErrorState, Notice, Skeleton } from "../../components/common/feedback";
import { MetricCard } from "../../components/common/MetricCard";
import { useProject } from "../../components/layout/ProjectLayout";
import {
  AgentContextChecklist, AuthorIntent, ChangedFilesTable, ChangedSymbolsTable, ImpactTable, LayerBadge, OverridesTable,
} from "../../components/pullRequests/PrSections";
import { QueryState } from "../../components/retrieval/QueryState";
import { StatusWithReason } from "../../components/usage/Usage";
import { ReviewAction, ReviewNotices } from "../../components/pullRequests/ReviewControl";
import {
  useChangedFiles, useChangedSymbols, useImpact, useOverrides, usePullRequestIntent, usePullRequestStatus, usePullRequestSummary,
  useReviewControl,
} from "../../hooks/pullRequests";
import { useReviews } from "../../hooks/usage";
import { fullDate, shortSha, timeAgo } from "../../utils/format";

const NOT_SERVABLE = {
  STALE: "The main branch moved since this pull request was analysed. A new analysis is queued; it is shown again once it is done.",
  BUILDING: "The analysis is running.",
  NOT_BUILT: "The analysis is queued and waits for a worker.",
  FAILED: "The last analysis failed. It is retried automatically up to its attempt limit.",
};

export default function PullRequestDetail() {
  const { prNumber } = useParams();
  const n = Number(prNumber);
  const { project } = useProject();
  const status = usePullRequestStatus(n);

  return (
    <div className="space-y-6">
      <LinkButton to=".." relative="path" variant="secondary" size="sm"><ArrowLeft size={14} aria-hidden="true" /> All pull requests</LinkButton>
      <QueryState query={status} rows={4}>
        {(st) => <PullRequestBody n={n} st={st} fullName={project.repo?.full_name} repoId={project.id} />}
      </QueryState>
    </div>
  );
}

function PullRequestBody({ n, st, fullName, repoId }) {
  const head = st.servable ? st.head_sha : null;          // every section below is pinned to this head
  const summary = usePullRequestSummary(n, head, st.servable);
  const files = useChangedFiles(n, head, st.servable);
  const symbols = useChangedSymbols(n, head, st.servable);
  const impact = useImpact(n, head, st.servable);
  const overrides = useOverrides(n, head, st.servable);
  const review = useReviewControl(repoId, n);
  const intent = usePullRequestIntent(n, st.head_sha);   // GitHub, not the layer: shown in every state
  const title = intent.data?.metadata?.title;
  const job = st.job;

  return (
    <>
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="flex flex-wrap items-center gap-3 text-2xl font-semibold tracking-tight">
            <span>Pull request #{n}{title ? <span className="font-normal text-muted">: {title}</span> : null}</span> <LayerBadge state={st.state} />
          </h1>
          <p className="mt-1 text-sm text-muted">
            What PatchProof knows about this change. This is the information a review agent will be able to read.
          </p>
        </div>
        {fullName && (
          <LinkButton href={`https://github.com/${fullName}/pull/${n}`} variant="secondary" size="sm">
            Open on GitHub <ExternalLink size={14} aria-hidden="true" />
          </LinkButton>
        )}
      </header>

      <Card id="pr-intent" title="Author's description" icon={MessageSquareText}>
        <AuthorIntent query={intent} />
      </Card>

      <Card id="pr-analysis" title="Analysis" icon={GitPullRequest}>
        <Rows>
          <Row label="Head commit (pull request)"><span className="font-mono text-xs" title={st.head_sha || ""}>{shortSha(st.head_sha) || "—"}</span></Row>
          <Row label="Base commit (main branch)"><span className="font-mono text-xs" title={st.base_commit_sha || ""}>{shortSha(st.base_commit_sha) || "—"}</span></Row>
          <Row label="Analysed">{st.built_at ? <span title={fullDate(st.built_at)}>{timeAgo(st.built_at)}</span> : "Not yet"}</Row>
          <Row label="Last job">{job ? `${job.kind} ${job.status.toLowerCase()} (attempt ${job.attempts} of ${job.max_attempts})` : "—"}</Row>
          {st.sync_pending && <Row label="Update">A newer analysis is queued</Row>}
        </Rows>
        {job?.error && <div className="mt-4"><Notice tone="warning" title="Error reported by the last job"><span className="font-mono text-xs">{job.error}</span></Notice></div>}
      </Card>

      {!st.servable ? (
        <Notice tone="info" title="Details are not available right now">{NOT_SERVABLE[st.state] || st.reason || "The analysis cannot be shown."}</Notice>
      ) : (
        <>
          <section aria-label="Counts" className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
            <MetricCard label="Files changed" loading={summary.isPending}
              value={summary.data ? summary.data.data.files.added + summary.data.data.files.modified + summary.data.data.files.deleted : undefined} />
            <MetricCard label="Declarations changed" loading={symbols.isPending} value={symbols.data?.data.length} />
            <MetricCard label="Callers and code possibly affected" loading={impact.isPending} value={impact.data ? impact.data.data?.run.node_count ?? 0 : undefined} />
            <MetricCard label="References re-checked" loading={summary.isPending} value={summary.data?.data.overrides.resolutions} />
            <MetricCard label="Files in the analysed view" loading={summary.isPending} value={summary.data?.data.files.effective_files} />
          </section>

          <Card id="pr-files" title="Changed files" icon={FileCode2}>
            <QueryState query={files} isEmpty={(e) => !e.data.length} empty={{ title: "No changed files" }}>
              {(e) => <ChangedFilesTable files={e.data} />}
            </QueryState>
          </Card>

          <Card id="pr-symbols" title="Changed declarations" icon={Sigma}>
            <p className="mb-3 text-xs text-muted">Open a row to see its signature, callers and callees, and its code before and after.</p>
            <QueryState query={symbols} isEmpty={(e) => !e.data.length} empty={{ title: "No declaration changed" }}>
              {(e) => <ChangedSymbolsTable n={n} head={head} baseSha={st.base_commit_sha} symbols={e.data} />}
            </QueryState>
          </Card>

          <Card id="pr-impact" title="Possibly affected code" icon={Network}>
            <p className="mb-3 text-xs text-muted">
              Code that can be affected by this change through calls and imports. It is a list of places to check, not of confirmed problems.
            </p>
            <QueryState query={impact} isEmpty={(e) => !e.data || !e.data.nodes.length}
              empty={{ title: "No impact analysis", children: "No impact analysis exists for this pull request." }}>
              {(e) => (
                <>
                  {e.data.run.status !== "COMPLETED" && (
                    <div className="mb-3"><Notice tone="warning" title={`Impact analysis ${e.data.run.status.toLowerCase()}`}>Affected code is not fully known.</Notice></div>
                  )}
                  {e.data.run.truncated && <div className="mb-3"><Notice tone="warning" title="Cut by a limit">The analysis stopped before reaching every affected place.</Notice></div>}
                  <ImpactTable nodes={e.data.nodes} />
                </>
              )}
            </QueryState>
          </Card>

          <Card id="pr-overrides" title="References re-checked because of this pull request" icon={Repeat}>
            <QueryState query={overrides} isEmpty={(e) => !e.data.length} empty={{ title: "None" }}>
              {(e) => <OverridesTable rows={e.data} />}
            </QueryState>
          </Card>
        </>
      )}

      <Card id="pr-reviews" title="AI reviews of this pull request" icon={FlaskConical}
        action={<ReviewAction n={n} status={review.status} mutation={review.mutation} />}>
        <ReviewNotices status={review.status} mutation={review.mutation} />
        <PullRequestReviews repoId={repoId} n={n} head={st.head_sha} generation={st.base_generation} />
      </Card>

      <Card id="pr-agent" title="What a review agent can read" icon={Bot}>
        <AgentContextChecklist />
      </Card>
    </>
  );
}

/**
 * Review runs recorded for this pull request (backend/app/routes/usage.py), newest first, each linking to its report. Each is
 * labelled against the layer shown on this page: "current" (same head commit and same MAIN generation), "older base" (same
 * head, reviewed against an earlier MAIN) or "older commit". Findings of a review that is still running, or was abandoned, are
 * not results (`findings_final` false) and are not counted.
 */
function PullRequestReviews({ repoId, n, head, generation }) {
  const q = useReviews(repoId, { prNumber: n, limit: 10 });
  if (q.isPending) return <Skeleton className="h-16" />;
  if (q.isError) return <ErrorState title="Could not load review runs" message={q.error.message} onRetry={q.refetch} />;
  if (!q.data.available) return <Notice tone="info" title="Review runs are not available">{q.data.detail}</Notice>;
  if (!q.data.items.length) return <EmptyState title="No review yet">No review run has been recorded for this pull request.</EmptyState>;
  return (
    <ul className="divide-y divide-line text-sm">
      {q.data.items.map((r) => (
        <li key={r.review_id} className="flex flex-wrap items-center gap-3 py-2">
          <StatusWithReason status={r.status} reason={r.status_reason} compact />
          <span className="font-mono text-xs" title={r.head_sha || ""}>{shortSha(r.head_sha) || "—"}</span>
          <ReviewGeneration review={r} head={head} generation={generation} />
          <span className="text-xs text-muted">{findingsText(r)}</span>
          {r.created_at && <span className="text-xs text-subtle" title={fullDate(r.created_at)}>{timeAgo(r.created_at)}</span>}
          <Link to={`/projects/${repoId}/reviews/${r.review_id}`} className="text-xs font-medium text-brand hover:underline">Open review →</Link>
        </li>
      ))}
    </ul>
  );
}

function ReviewGeneration({ review: r, head, generation }) {
  if (!head || !r.head_sha) return null;
  if (r.head_sha !== head) return <span className="text-xs text-muted">older commit</span>;
  if (generation != null && r.base_generation != null && r.base_generation !== generation) {
    return <span className="text-xs text-muted" title="Same commit, reviewed before the main branch last moved">older base</span>;
  }
  return <span className="rounded bg-brand/10 px-1.5 py-0.5 text-xs font-medium text-brand">current</span>;
}

function findingsText(r) {
  if (r.findings_final === false) {
    return r.status === "PENDING" || r.status === "RUNNING" ? "findings appear when the review finishes" : "no findings (did not finish)";
  }
  return `${r.runs.reduce((k, run) => k + (run.findings || 0), 0)} suspected finding(s)`;
}
