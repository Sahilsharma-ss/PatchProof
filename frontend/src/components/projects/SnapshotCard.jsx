import { GitBranch, GitCommit, Layers } from "lucide-react";

import { Card, Row, Rows, Unavailable } from "../common/Card";
import { IndexStatusBadge, StatusBadge } from "../common/StatusBadge";
import { SCAN_TONES } from "../../constants/scan";
import { fullDate, nf, timeAgo } from "../../utils/format";

/**
 * The repository's MAIN snapshot, from what the status endpoint returns. Fields the backend does
 * not return (snapshot id, creation time, reference counts) say so instead of showing a guess.
 */
export function SnapshotCard({ project }) {
  const { repo, status } = project;
  const scan = status?.last_scan;
  const tone = SCAN_TONES[scan?.status];

  return (
    <Card id="main-snapshot" title="Current MAIN snapshot" icon={Layers} action={<IndexStatusBadge state={status?.state ?? "NOT_STARTED"} />}>
      <Rows>
        <Row label="Snapshot ID"><Unavailable /></Row>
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
        <Row label="Created"><Unavailable /></Row>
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
        <Row label="Files">{status?.counts ? nf.format(status.counts.files) : <Unavailable why="—" />}</Row>
        <Row label="Symbols">{status?.counts ? nf.format(status.counts.symbols) : <Unavailable why="—" />}</Row>
        <Row label="References"><Unavailable /></Row>
      </Rows>
      <p className="mt-3 text-xs text-subtle">
        The target branch shown is the repository&apos;s default branch. The MAIN snapshot should always reflect the
        trusted state of that branch; a finished review never changes it.
      </p>
    </Card>
  );
}
