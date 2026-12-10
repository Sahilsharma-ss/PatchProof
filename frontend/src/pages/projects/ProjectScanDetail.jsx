import { ArrowLeft } from "lucide-react";
import { Link, useParams } from "react-router-dom";

import { Card, Row, Rows } from "../../components/common/Card";
import { Notice } from "../../components/common/feedback";
import { LinkButton } from "../../components/common/Button";
import { useProject } from "../../components/layout/ProjectLayout";
import { ParseBadge } from "../../components/retrieval/Badges";
import { QueryState } from "../../components/retrieval/QueryState";
import { ScanStatus } from "../../components/retrieval/ScanHistory";
import { SCAN_TYPE_LABELS } from "../../constants/scan";
import { useScan } from "../../hooks/retrieval";
import { durationBetween, fullDate } from "../../utils/format";

export default function ProjectScanDetail() {
  const { scanId } = useParams();
  const { project } = useProject();
  const q = useScan(scanId);
  return (
    <div className="space-y-6">
      <LinkButton to=".." relative="path" variant="secondary" size="sm"><ArrowLeft size={14} aria-hidden="true" /> All scans</LinkButton>
      <QueryState query={q} rows={5}>
        {(env) => {
          const { scan: s, current_problem_counts: counts, current_problem_files: files } = env.data;
          return (
            <>
              <h1 className="text-2xl font-semibold tracking-tight">{SCAN_TYPE_LABELS[s.scan_type] || s.scan_type}</h1>
              <Card id="scan" title="Scan">
                <Rows>
                  <Row label="Status"><ScanStatus status={s.status} /></Row>
                  <Row label="Snapshot">{s.snapshot_kind}{s.pr_number ? ` (PR #${s.pr_number})` : ""}</Row>
                  <Row label="Commit"><span className="font-mono text-xs">{s.to_commit_sha || "—"}</span></Row>
                  {s.from_commit_sha && <Row label="Previous commit"><span className="font-mono text-xs">{s.from_commit_sha}</span></Row>}
                  <Row label="Started">{fullDate(s.started_at)}</Row>
                  <Row label="Finished">{s.completed_at ? fullDate(s.completed_at) : "Still running"}</Row>
                  <Row label="Duration">{durationBetween(s.started_at, s.completed_at) || "—"}</Row>
                  <Row label="Files added / updated / unchanged / deleted">{s.files_added} / {s.files_updated} / {s.files_unchanged} / {s.files_deleted}</Row>
                  <Row label="Files that failed to parse">{s.files_failed}</Row>
                  {s.resolution_failed && <Row label="Reference resolution"><span className="text-danger">Failed: references were left pending and are retried on the next scan</span></Row>}
                </Rows>
                {s.error_message && <div className="mt-4"><Notice tone="warning" title="Errors reported by this scan"><span className="break-words font-mono text-xs">{s.error_message}</span></Notice></div>}
              </Card>
              <Card id="problems" title="Parsing problems in the current snapshot">
                <Notice tone="neutral" title="Not per-scan results">
                  PatchProof does not store which files each scan failed on. These are the problems in the snapshot as it is now, which may have come from this scan or another.
                </Notice>
                {Object.keys(counts).length === 0 ? <p className="mt-3 text-sm text-muted">No files with parsing problems.</p> : (
                  <>
                    <p className="mt-3 text-sm text-muted">{Object.entries(counts).map(([k, n]) => `${n} ${k.toLowerCase()}`).join(" · ")}</p>
                    <ul className="mt-2 divide-y divide-line">
                      {files.map((f) => (
                        <li key={f.file_path} className="py-2 text-sm">
                          <div className="flex flex-wrap items-center gap-2"><ParseBadge status={f.parse_status} />
                            <Link className="break-all font-mono text-xs text-brand hover:underline" to={`/projects/${project.id}/knowledge-base?path=${encodeURIComponent(f.file_path)}`}>{f.file_path}</Link></div>
                          {f.quality.message && <p className="mt-1 break-words text-xs text-muted">{f.quality.message}</p>}
                        </li>
                      ))}
                    </ul>
                    {env.data.current_problem_files_truncated && <p className="mt-2 text-xs text-warning">Only the first files are listed.</p>}
                  </>
                )}
              </Card>
            </>
          );
        }}
      </QueryState>
    </div>
  );
}
