import { RefreshCw, ScanLine } from "lucide-react";

import { Button } from "../../components/common/Button";
import { Card, Row, Rows } from "../../components/common/Card";
import { EmptyState, ErrorState, Notice } from "../../components/common/feedback";
import { MetricCard } from "../../components/common/MetricCard";
import { PlannedSection } from "../../components/common/PlannedPage";
import { StatusBadge } from "../../components/common/StatusBadge";
import { useProject } from "../../components/layout/ProjectLayout";
import { SCAN_TONES, SCAN_TYPE_LABELS } from "../../constants/scan";
import { useRescan } from "../../hooks/useRescan";
import { durationBetween, fullDate, shortSha, timeAgo } from "../../utils/format";

export default function ProjectScans() {
  const { project, reload } = useProject();
  const { status } = project;
  const scan = status?.last_scan;
  const { busy, error, run } = useRescan(project.id, reload);
  const active = status?.state === "PREPARING" || status?.state === "SCANNING";
  const tone = SCAN_TONES[scan?.status];

  return (
    <div className="space-y-8">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Repository Scans</h1>
          <p className="mt-1 max-w-2xl text-sm text-muted">
            A scan builds or updates the structural knowledge about this repository. A review, in contrast,
            uses that knowledge to analyze a proposed change.
          </p>
        </div>
        <Button variant="primary" onClick={run} loading={busy} disabled={active}
          title="Update the clone from GitHub and rescan changed files">
          {!busy && <RefreshCw size={14} aria-hidden="true" />} Run repository scan
        </Button>
      </header>

      {error && <ErrorState title="Could not start a scan" message={error} onRetry={run} />}

      {!scan ? (
        <EmptyState icon={ScanLine} title="No scans yet"
          action={<Button variant="primary" onClick={run} loading={busy}>Run repository scan</Button>}>
          Run a scan to clone the repository and build its knowledge base.
        </EmptyState>
      ) : (
        <>
          <section aria-label="Latest scan counts" className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
            <MetricCard label="Files added" value={scan.files_added} />
            <MetricCard label="Files updated" value={scan.files_updated} />
            <MetricCard label="Files unchanged" value={scan.files_unchanged} />
            <MetricCard label="Files deleted" value={scan.files_deleted} />
            <MetricCard label="Files failed to parse" value={scan.files_failed} />
          </section>

          <Card id="latest-scan" title="Latest scan" icon={ScanLine}>
            <Rows>
              <Row label="Scan type">{SCAN_TYPE_LABELS[scan.type] || scan.type}</Row>
              <Row label="Snapshot">MAIN</Row>
              <Row label="Status">{tone && <StatusBadge tone={tone[0]}>{tone[1]}</StatusBadge>}</Row>
              <Row label="Commit">
                {status.commit_sha
                  ? <span className="font-mono" title={status.commit_sha}>{shortSha(status.commit_sha)}</span>
                  : <span className="text-subtle">Not published</span>}
              </Row>
              <Row label="Started"><span title={fullDate(scan.started_at)}>{timeAgo(scan.started_at)}</span></Row>
              <Row label="Finished">
                {scan.completed_at ? <span title={fullDate(scan.completed_at)}>{timeAgo(scan.completed_at)}</span> : "Still running"}
              </Row>
              <Row label="Duration">{durationBetween(scan.started_at, scan.completed_at) || "—"}</Row>
              <Row label="Symbols in the snapshot">{status.counts ? status.counts.symbols : "—"}</Row>
            </Rows>
            {scan.error && (
              <div className="mt-4">
                <Notice tone={scan.status === "FAILED" ? "warning" : "neutral"} title="Details reported by the scan">
                  <span className="break-words font-mono text-xs">{scan.error}</span>
                </Notice>
              </div>
            )}
          </Card>
        </>
      )}

      <PlannedSection
        title="Scan history"
        needs={["GET /api/projects/{id}/scans", "GET /api/projects/{id}/scans/{scanId}"]}
      >
        The backend returns only the latest scan. Past scans, per-scan details, the language distribution,
        symbol and reference statistics, skipped files and processing logs need a scans endpoint.
      </PlannedSection>
    </div>
  );
}
