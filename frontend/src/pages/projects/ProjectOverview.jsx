import {
  Bug, Code2, Database, ExternalLink, FileCode, FlaskConical, GitBranch, GitPullRequest, Lock, Globe,
  Network, RefreshCw, ShieldAlert, Sigma,
} from "lucide-react";

import { Link } from "react-router-dom";

import { ActivityTimeline } from "../../components/common/ActivityTimeline";
import { eventsFromProject } from "../../utils/activity";
import { Button, LinkButton } from "../../components/common/Button";
import { Row, Unavailable } from "../../components/common/Card";
import { ErrorState, Notice } from "../../components/common/feedback";
import { MetricCard } from "../../components/common/MetricCard";
import { IndexStatusBadge, StatusBadge } from "../../components/common/StatusBadge";
import { useProject } from "../../components/layout/ProjectLayout";
import { SCAN_TONES } from "../../constants/scan";
import { EntityCoverageCard } from "../../components/retrieval/Entities";
import { ResolutionCoverageCard } from "../../components/retrieval/Resolution";
import { KnowledgeStats, SourceAvailability } from "../../components/retrieval/Stats";
import { RESOLVED, sumKeys } from "../../utils/refs";
import { useSummary } from "../../hooks/retrieval";
import { useRescan } from "../../hooks/useRescan";
import { describeError } from "../../query/errors";
import { durationBetween, fullDate, nf, ownerOf, shortSha, timeAgo } from "../../utils/format";

export default function ProjectOverview() {
  const { project, reload } = useProject();
  const { repo, status } = project;
  const state = status?.state ?? "NOT_STARTED";
  const scan = status?.last_scan;
  const active = state === "PREPARING" || state === "SCANNING";

  const summaryQuery = useSummary();
  const counts = summaryQuery.data?.data.counts ?? null;
  const summaryError = summaryQuery.isError ? describeError(summaryQuery.error) : null;
  const resolved = counts ? sumKeys(counts.calls_by_resolution, RESOLVED) + sumKeys(counts.imports_by_resolution, RESOLVED) : null;
  const both = (k) => (counts ? (counts.calls_by_resolution[k] || 0) + (counts.imports_by_resolution[k] || 0) : 0);
  const [external, unresolved, pending, ambiguous] = ["EXTERNAL", "UNRESOLVED", "PENDING", "AMBIGUOUS"].map(both);
  const refCount = counts ? counts.calls_total + counts.imports_total : null;
  const loading = summaryQuery.isPending;
  const health = summaryQuery.data?.data.repository?.index_health;
  const kbScan = summaryQuery.data?.data.last_scan;
  const resolutionFailed = !!kbScan?.resolution_failed;

  const { busy: refreshing, error: refreshError, run: refreshRepository } = useRescan(project.id, reload);

  const scanTone = SCAN_TONES[scan?.status];
  const lastSuccess = scan && (scan.status === "COMPLETED" || scan.status === "COMPLETED_WITH_ERRORS");
  const events = eventsFromProject(project).sort((a, b) => new Date(b.at) - new Date(a.at));

  return (
    <div className="space-y-8">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 text-sm text-muted">
            <span>{ownerOf(repo.full_name)}</span>
            <StatusBadge tone="neutral" icon={repo.private ? Lock : Globe}>{repo.private ? "Private" : "Public"}</StatusBadge>
            <IndexStatusBadge state={state} />
          </div>
          <h1 className="mt-1 truncate text-2xl font-semibold tracking-tight">{repo.name}</h1>
          <p className="mt-1 max-w-2xl text-sm text-muted">{repo.description || "No description provided."}</p>
          <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-1.5 text-xs text-muted">
            {repo.language && <span className="inline-flex items-center gap-1.5"><Code2 size={13} aria-hidden="true" />{repo.language}</span>}
            {repo.default_branch && <span className="inline-flex items-center gap-1.5"><GitBranch size={13} aria-hidden="true" /><span className="font-mono">{repo.default_branch}</span></span>}
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          <Button variant="primary" onClick={refreshRepository} loading={refreshing} disabled={active}
            title="Update the clone from GitHub and rescan changed files">
            {!refreshing && <RefreshCw size={14} aria-hidden="true" />} Refresh and rescan
          </Button>
          <Button variant="secondary" disabled title="Pull request review is not available yet">
            <GitPullRequest size={14} aria-hidden="true" /> Review Pull Request
          </Button>
          <LinkButton href={repo.html_url} variant="secondary">
            Open on GitHub <ExternalLink size={13} aria-hidden="true" />
          </LinkButton>
        </div>
      </header>

      {refreshError && <ErrorState title="Could not refresh" message={refreshError} onRetry={refreshRepository} />}
      {state === "FAILED" && (
        <ErrorState title="The last scan failed" message={scan?.error || "No details were reported."} onRetry={refreshRepository} />
      )}
      {!active && resolutionFailed && (
        <Notice tone="warning" title="Reference resolution failed in the last scan">
          The files and symbols were stored, but references could not be resolved, so they show as pending.
          The next refresh retries resolution automatically, even if nothing changed.{" "}
          <Link className="text-brand hover:underline" to={`scans/${kbScan.scan_id}`}>Scan details</Link>
        </Notice>
      )}
      {!active && !resolutionFailed && health === "DEGRADED" && (
        <Notice tone="warning" title="Indexing is degraded">
          The last indexing run did not finish. The data shown is from the last successful scan.
        </Notice>
      )}
      {active && (
        <Notice tone="info" title={state === "SCANNING" ? "Scanning repository" : "Preparing repository"}>
          Cloning and parsing run in the background. This page updates automatically.
        </Notice>
      )}

      <section aria-labelledby="summary">
        <h2 id="summary" className="mb-3 text-lg font-semibold tracking-tight">Repository summary</h2>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <MetricCard label="Indexed files" icon={FileCode} loading={loading} value={counts ? nf.format(counts.files_total) : null} />
          <MetricCard label="Extracted symbols" icon={Sigma} loading={loading} value={counts ? nf.format(counts.symbols_total) : null} />
          <MetricCard label="Extracted references" icon={Network} loading={loading} value={counts ? nf.format(refCount) : null}
            hint={counts ? `${nf.format(counts.calls_total)} raw calls · ${nf.format(counts.imports_total)} imports` : undefined} />
          <MetricCard label="Resolved references" icon={Network} loading={loading} value={counts ? nf.format(resolved) : null}
            hint={counts ? `exact or inferred · ${nf.format(external)} external · ${nf.format(unresolved)} unresolved · ${nf.format(pending)} pending${ambiguous ? ` · ${nf.format(ambiguous)} ambiguous` : ""}` : undefined} />
          <MetricCard label="Open pull requests" icon={GitPullRequest} />
          <MetricCard label="Completed reviews" icon={FlaskConical} />
          <MetricCard label="Verified findings" icon={Bug} />
          <MetricCard label="Critical findings" icon={ShieldAlert} />
        </div>
      </section>

      {summaryError && <ErrorState title="Could not load repository statistics" message={summaryError.message} onRetry={() => summaryQuery.refetch()} />}
      {counts && <KnowledgeStats counts={counts} />}
      <ResolutionCoverageCard coverage={summaryQuery.data?.data.resolution} />
      <EntityCoverageCard coverage={summaryQuery.data?.data.resolution?.entity_references} />

      <div className="grid gap-6 lg:grid-cols-2">
        <section aria-labelledby="health" className="rounded-lg border border-line bg-surface p-5">
          <h2 id="health" className="flex items-center gap-2 font-medium"><Database size={16} aria-hidden="true" /> Repository health and indexing</h2>
          <dl className="mt-2 divide-y divide-line">
            <Row label="MAIN snapshot"><IndexStatusBadge state={state} /></Row>
            <Row label="Indexed commit">
              {status?.commit_sha ? <span className="font-mono" title={status.commit_sha}>{shortSha(status.commit_sha)}</span> : <Unavailable why="Not indexed yet" />}
            </Row>
            <Row label="Latest commit on the target branch"><Unavailable /></Row>
            <Row label="Index is current"><Unavailable why="Cannot tell yet" /></Row>
            <Row label="Last successful scan">
              {lastSuccess ? <span title={fullDate(scan.completed_at)}>{timeAgo(scan.completed_at)}</span> : <Unavailable why="None yet" />}
            </Row>
            <Row label="Last fetched from GitHub">
              {status?.last_fetched_at ? <span title={fullDate(status.last_fetched_at)}>{timeAgo(status.last_fetched_at)}</span> : <Unavailable why="Never" />}
            </Row>
            <Row label="References not resolved to a target">{counts ? nf.format(refCount - resolved) : <Unavailable />}</Row>
            <Row label="Parsing problems">{counts ? nf.format((counts.files_by_parse_status.PARTIAL || 0) + (counts.files_by_parse_status.FAILED || 0)) : <Unavailable />}</Row>
            <Row label="Source readable from Git">{state === "READY" ? <SourceAvailability /> : <Unavailable why="Not indexed yet" />}</Row>
            <Row label="Parser languages">Python, JavaScript, TypeScript, Java</Row>
          </dl>
          <p className="mt-3 text-xs text-subtle">
            A cloned repository is not the same as a fully indexed one; &quot;Indexed&quot; here means files and symbols were stored.
          </p>
        </section>

        <section aria-labelledby="scans" className="rounded-lg border border-line bg-surface p-5">
          <h2 id="scans" className="font-medium">Recent scans</h2>
          {scan ? (
            <div className="mt-2">
              <dl className="divide-y divide-line">
                <Row label="Type">{scan.type}</Row>
                <Row label="Status">{scanTone && <StatusBadge tone={scanTone[0]}>{scanTone[1]}</StatusBadge>}</Row>
                <Row label="Commit"><span className="font-mono">{shortSha(status.commit_sha) || "—"}</span></Row>
                <Row label="Files">
                  <span className="tabular-nums" title="added / updated / unchanged / deleted / failed">
                    {scan.files_added} added · {scan.files_updated} updated · {scan.files_unchanged} unchanged · {scan.files_deleted} deleted
                    {scan.files_failed > 0 && <span className="text-warning"> · {scan.files_failed} failed</span>}
                  </span>
                </Row>
                <Row label="Duration"><span className="tabular-nums">{durationBetween(scan.started_at, scan.completed_at) || "—"}</span></Row>
                <Row label="When">{timeAgo(scan.completed_at || scan.started_at)}</Row>
              </dl>
              {scan.error && <p className="mt-3 break-words text-xs text-muted">{scan.error}</p>}
            </div>
          ) : (
            <p className="mt-3 text-sm text-muted">No scans yet.</p>
          )}
          <p className="mt-3 text-xs"><Link className="text-brand hover:underline" to="scans">View the full scan history</Link></p>
        </section>
      </div>

      <section aria-labelledby="latest-review" className="rounded-lg border border-dashed border-line-strong p-5">
        <h2 id="latest-review" className="font-medium">Latest review report</h2>
        <p className="mt-1 text-sm text-muted">
          No review has been run. Pull request review, hypothesis generation and test verification are not available yet,
          so there are no findings or test results to show for this repository.
        </p>
      </section>

      <section aria-labelledby="timeline">
        <h2 id="timeline" className="mb-3 text-lg font-semibold tracking-tight">Repository activity</h2>
        {events.length ? <ActivityTimeline events={events} /> : <p className="text-sm text-muted">No activity yet.</p>}
      </section>
    </div>
  );
}
