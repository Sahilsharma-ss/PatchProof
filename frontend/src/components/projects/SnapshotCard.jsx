import { GitBranch, GitCommit, Layers } from "lucide-react";

import { Card, Row, Rows, Unavailable } from "../common/Card";
import { IndexStatusBadge, StatusBadge } from "../common/StatusBadge";
import { SCAN_TONES } from "../../constants/scan";
import { useSnapshot, useSummary } from "../../hooks/retrieval";
import { fullDate, nf, timeAgo } from "../../utils/format";

/**
 * The repository's MAIN snapshot, from what the status endpoint returns. Fields the backend does
 * not return (snapshot id, creation time, reference counts) say so instead of showing a guess.
 */
export function SnapshotCard({ project }) {
  const { repo, status } = project;
  const scan = status?.last_scan;
  const tone = SCAN_TONES[scan?.status];
  const snap = useSnapshot().data?.data;
  const counts = useSummary().data?.data.counts;

  return (
    <Card id="main-snapshot" title="Current MAIN snapshot" icon={Layers} action={<IndexStatusBadge state={status?.state ?? "NOT_STARTED"} />}>
      <Rows>
        <Row label="Snapshot ID">{snap ? <span className="font-mono text-xs">{snap.snapshot_id}</span> : <Unavailable />}</Row>
        <Row label="Target branch">
          <span className="inline-flex items-center gap-1.5 font-mono">
            <GitBranch size={13} aria-hidden="true" />{repo.default_branch || "—"}
          </span>
        </Row>
        <Row label="Indexed commit">
          {status?.commit_sha ? (
            <span className="inline-flex items-center gap-1.5 font-mono text-[13px]">
              <GitCommit size={13} aria-hidden="true" />{status.commit_sha}
            </span>
          ) : <Unavailable why="Not indexed yet" />}
        </Row>
        <Row label="Created">{snap?.created_at ? <span title={fullDate(snap.created_at)}>{timeAgo(snap.created_at)}</span> : <Unavailable />}</Row>
        <Row label="Last updated">
          {status?.ready_at ? <span title={fullDate(status.ready_at)}>{timeAgo(status.ready_at)}</span> : <Unavailable why="Never" />}
        </Row>
        <Row label="Associated scan">
          {scan ? (
            <span className="inline-flex flex-wrap items-center justify-end gap-2">
              {scan.type} {tone && <StatusBadge tone={tone[0]}>{tone[1]}</StatusBadge>}
            </span>
          ) : <Unavailable why="None" />}
        </Row>
        <Row label="Files">{counts ? nf.format(counts.files_total) : status?.counts ? nf.format(status.counts.files) : <Unavailable why="—" />}</Row>
        <Row label="Symbols">{counts ? nf.format(counts.symbols_total) : status?.counts ? nf.format(status.counts.symbols) : <Unavailable why="—" />}</Row>
        <Row label="Raw references">{counts ? `${nf.format(counts.calls_total)} calls · ${nf.format(counts.imports_total)} imports` : <Unavailable />}</Row>
      </Rows>
      <p className="mt-3 text-xs text-subtle">
        The target branch shown is the repository&apos;s default branch. The MAIN snapshot should always reflect the
        trusted state of that branch; a finished review never changes it.
      </p>
    </Card>
  );
}
