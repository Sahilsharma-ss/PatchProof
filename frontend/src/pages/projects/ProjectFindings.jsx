import { useState } from "react";
import { Link } from "react-router-dom";
import { Bug } from "lucide-react";

import { StatusBadge } from "../../components/common/StatusBadge";
import { EmptyState, ErrorState, Notice, Skeleton } from "../../components/common/feedback";
import { useProject } from "../../components/layout/ProjectLayout";
import { Pager } from "../../components/retrieval/Pager";
import { Findings } from "../../components/usage/RunReport";
import { useFindings } from "../../hooks/usage";
import { nf, shortSha, timeAgo, fullDate } from "../../utils/format";

/**
 * Validated findings of this repository (GET /api/repositories/{id}/findings). SUSPECTED by default; rejected findings are
 * records of what an agent claimed and why the evidence failed, listed only when asked for.
 */

const PAGE = 20;
const STATUS_OPTIONS = [
  ["SUSPECTED", "Suspected"],
  ["REJECTED_EVIDENCE", "Rejected (evidence)"],
  ["VERIFIED", "Verified"],
  ["ALL", "All"],
];
const SEVERITIES = ["critical", "high", "medium", "low"];

function Select({ label, value, onChange, children }) {
  return (
    <label className="flex items-center gap-2 text-sm text-muted">
      {label}
      <select className="rounded-md border border-line bg-surface px-2 py-1 text-fg" value={value}
        onChange={(e) => onChange(e.target.value)}>
        {children}
      </select>
    </label>
  );
}

function Group({ items, repoId }) {
  // findings of one review, in order; the header links to the review report
  const f = items[0];
  return (
    <section className="space-y-2">
      <h3 className="flex flex-wrap items-center gap-2 text-sm">
        <Link to={`/projects/${repoId}/pull-requests/${f.pr_number}`} className="font-medium hover:underline">Pull request #{f.pr_number}</Link>
        <span className="font-mono text-xs text-subtle" title={f.head_sha || ""}>{shortSha(f.head_sha)}</span>
        <span className="text-xs text-muted" title={fullDate(f.created_at)}>{timeAgo(f.created_at)}</span>
        <Link to={`/projects/${repoId}/reviews/${f.review_id}`} className="text-xs font-medium text-brand hover:underline">
          Open review →
        </Link>
      </h3>
      <Findings findings={items} showAgent />
    </section>
  );
}

export default function ProjectFindings() {
  const { project } = useProject();
  const [status, setStatus] = useState("SUSPECTED");
  const [severity, setSeverity] = useState("");
  const [offset, setOffset] = useState(0);
  const q = useFindings(project.id, { status, severity: severity || undefined, limit: PAGE, offset });

  let body;
  if (q.isError) {
    body = <ErrorState title="Could not load findings" message={q.error.message} onRetry={q.refetch} />;
  } else if (q.isPending) {
    body = <Skeleton className="h-40" />;
  } else if (!q.data.available) {
    body = <Notice tone="neutral" title="Findings are not stored on this database yet">{q.data.detail}</Notice>;
  } else if (q.data.findings.length === 0) {
    body = (
      <EmptyState icon={Bug} title={status === "SUSPECTED" && !severity ? "No suspected findings" : "No findings match"}>
        Findings appear here after a review run, once their evidence has been re-checked at the pinned commit.
        No findings does not mean no bugs: check each review's coverage.
      </EmptyState>
    );
  } else {
    const groups = [];
    for (const f of q.data.findings) {
      const last = groups[groups.length - 1];
      if (last && last[0].review_id === f.review_id) last.push(f);
      else groups.push([f]);
    }
    body = (
      <div className="space-y-6">
        {groups.map((g) => <Group key={g[0].review_id + g[0].seq} items={g} repoId={project.id} />)}
        <Pager page={{ limit: PAGE, offset, returned: q.data.findings.length, has_more: offset + q.data.findings.length < q.data.total }}
          onOffset={setOffset} busy={q.isFetching} />
      </div>
    );
  }

  const counts = q.data?.available ? q.data.counts : null;
  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Findings</h1>
        <p className="mt-1 text-sm text-muted">
          Issues reported by the review agents (logic and security). <strong>Suspected</strong> means the quoted code was re-read at the pinned
          commit and says what was quoted; nothing has been executed. Verified findings need execution-based verification,
          which is not built yet.
        </p>
        {counts && (
          <p className="mt-2 flex flex-wrap gap-2 text-xs">
            <StatusBadge tone="ai">{nf.format(counts.SUSPECTED)} suspected</StatusBadge>
            <StatusBadge tone="warning">{nf.format(counts.REJECTED_EVIDENCE)} rejected</StatusBadge>
            <StatusBadge tone="neutral">{nf.format(counts.VERIFIED)} verified</StatusBadge>
          </p>
        )}
      </header>
      <div className="flex flex-wrap gap-4">
        <Select label="Status" value={status} onChange={(v) => { setStatus(v); setOffset(0); }}>
          {STATUS_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </Select>
        <Select label="Severity" value={severity} onChange={(v) => { setSeverity(v); setOffset(0); }}>
          <option value="">All</option>
          {SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
        </Select>
      </div>
      {body}
    </div>
  );
}
