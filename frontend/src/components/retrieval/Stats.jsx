import { useState } from "react";

import { useSnapshot } from "../../hooks/retrieval";
import { describeError } from "../../query/errors";
import { Button } from "../common/Button";
import { Card, Row, Rows } from "../common/Card";
import { StatusBadge } from "../common/StatusBadge";
import { nf } from "../../utils/format";
import { RESOLVED, sumKeys } from "../../utils/refs";
import { ParseBadge, StatusPill } from "./Badges";

/** Breakdown of a { label: count } map, largest first. */
export function Breakdown({ title, data, render = (k) => k }) {
  const entries = Object.entries(data || {}).sort((a, b) => b[1] - a[1]);
  return (
    <div>
      <h3 className="text-sm font-medium">{title}</h3>
      {entries.length === 0 ? <p className="mt-1 text-sm text-subtle">None</p> : (
        <ul className="mt-1 divide-y divide-line text-sm">
          {entries.map(([k, n]) => <li key={k} className="flex items-center justify-between gap-3 py-1.5"><span>{render(k)}</span><span className="tabular-nums text-muted">{nf.format(n)}</span></li>)}
        </ul>
      )}
    </div>
  );
}

/** Parsing quality, languages, symbol kinds and reference resolution, from the repository summary counts. */
export function KnowledgeStats({ counts }) {
  const problems = (counts.files_by_parse_status.PARTIAL || 0) + (counts.files_by_parse_status.FAILED || 0);
  const resolvedCalls = sumKeys(counts.calls_by_resolution, RESOLVED);
  const resolvedImports = sumKeys(counts.imports_by_resolution, RESOLVED);
  return (
    <Card id="knowledge-stats" title="What was extracted">
      <div className="grid gap-6 sm:grid-cols-2 lg:grid-cols-4">
        <Breakdown title="Parsing quality" data={counts.files_by_parse_status} render={(k) => <ParseBadge status={k} />} />
        <Breakdown title="Languages (files)" data={counts.files_by_language} />
        <Breakdown title="Symbol kinds" data={counts.symbols_by_type} render={(k) => k.toLowerCase()} />
        <div className="space-y-4">
          <Breakdown title="Raw calls by resolution" data={counts.calls_by_resolution} render={(k) => <StatusPill status={k} />} />
          <Breakdown title="Imports by resolution" data={counts.imports_by_resolution} render={(k) => <StatusPill status={k} />} />
        </div>
      </div>
      <p className="mt-4 text-xs text-subtle">
        {problems > 0 ? `${problems} file${problems === 1 ? "" : "s"} could not be parsed completely. ` : ""}
        {resolvedCalls + resolvedImports === 0
          ? "No call or import is resolved to a symbol or file. Each is ambiguous, external, unresolved or still pending; see the resolution breakdown for why."
          : `${nf.format(resolvedCalls)} calls and ${nf.format(resolvedImports)} imports are resolved (exact or inferred). All other references are ambiguous, external, unresolved or pending, and are not links.`}
      </p>
    </Card>
  );
}

/** Whether Git can currently provide source. Checked only on request: it touches the server's clone. */
export function SourceAvailability() {
  const [checked, setChecked] = useState(false);
  const q = useSnapshot(true, checked);          // the probe touches the server's clone: only when asked
  if (!checked) return <Button size="sm" onClick={() => setChecked(true)}>Check source availability</Button>;
  if (q.isPending) return <span className="text-sm text-muted">Checking…</span>;
  if (q.isError) return <span className="text-sm text-danger">{describeError(q.error).title}</span>;
  const s = q.data.data.source;
  return s.available
    ? <StatusBadge tone="success">Source readable from Git</StatusBadge>
    : <StatusBadge tone="warning">Unavailable{s.reason ? ` (${s.reason.toLowerCase().replace(/_/g, " ")})` : ""}</StatusBadge>;
}

export function SnapshotRows({ info }) {
  return (
    <Rows>
      <Row label="Snapshot kind">{info.kind}</Row>
      <Row label="Status">{info.status}</Row>
      <Row label="Branch"><span className="font-mono">{info.branch_name || "—"}</span></Row>
      <Row label="Commit"><span className="font-mono text-[13px]">{info.commit_sha || "—"}</span></Row>
    </Rows>
  );
}
