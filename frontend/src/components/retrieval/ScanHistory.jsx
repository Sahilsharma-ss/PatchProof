import { ScanLine } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { SCAN_TONES, SCAN_TYPE_LABELS } from "../../constants/scan";
import { useScans } from "../../hooks/retrieval";
import { durationBetween, shortSha, timeAgo, fullDate } from "../../utils/format";
import { Card } from "../common/Card";
import { StatusBadge } from "../common/StatusBadge";
import { Pager } from "./Pager";
import { QueryState } from "./QueryState";

const th = "px-3 py-2 text-left text-xs font-medium text-muted";

export function ScanStatus({ status }) {
  const tone = SCAN_TONES[status];
  return <StatusBadge tone={tone?.[0] || "neutral"}>{tone?.[1] || status}</StatusBadge>;
}

/** Every scan recorded for the repository, newest first. Numbers are the counts each scan stored. */
export function ScanHistory() {
  const [offset, setOffset] = useState(0);
  const q = useScans({ limit: 20, offset });
  return (
    <Card id="scan-history" title="Scan history" icon={ScanLine}>
      <QueryState query={q} isEmpty={(e) => e.data.length === 0 && e.page?.offset === 0} empty={{ title: "No scans recorded" }}>
        {(env) => (
          <>
            <div className="overflow-x-auto rounded-md border border-line">
              <table className="w-full text-sm">
                <thead className="bg-surface-2"><tr>
                  <th className={th}>Started</th><th className={th}>Type</th><th className={th}>Status</th><th className={th}>Commit</th>
                  <th className={th}>Duration</th><th className={th}>Added</th><th className={th}>Updated</th><th className={th}>Unchanged</th>
                  <th className={th}>Deleted</th><th className={th}>Failed</th><th className={th}>Details</th>
                </tr></thead>
                <tbody className="divide-y divide-line">
                  {env.data.map((s) => (
                    <tr key={s.scan_id}>
                      <td className="px-3 py-2 whitespace-nowrap" title={fullDate(s.started_at)}>{timeAgo(s.started_at)}</td>
                      <td className="px-3 py-2">{SCAN_TYPE_LABELS[s.scan_type] || s.scan_type}</td>
                      <td className="px-3 py-2"><ScanStatus status={s.status} /></td>
                      <td className="px-3 py-2 font-mono text-xs" title={s.to_commit_sha || ""}>{shortSha(s.to_commit_sha) || "—"}</td>
                      <td className="px-3 py-2 tabular-nums">{s.duration_seconds != null ? durationBetween(s.started_at, s.completed_at) || "—" : "—"}</td>
                      <td className="px-3 py-2 tabular-nums">{s.files_added}</td><td className="px-3 py-2 tabular-nums">{s.files_updated}</td>
                      <td className="px-3 py-2 tabular-nums">{s.files_unchanged}</td><td className="px-3 py-2 tabular-nums">{s.files_deleted}</td>
                      <td className={`px-3 py-2 tabular-nums ${s.files_failed ? "text-warning" : ""}`}>{s.files_failed}</td>
                      <td className="px-3 py-2"><Link className="text-brand hover:underline" to={s.scan_id}>Open{s.error_message ? " (has errors)" : ""}</Link></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pager page={env.page} onOffset={setOffset} busy={q.isFetching} />
          </>
        )}
      </QueryState>
    </Card>
  );
}
