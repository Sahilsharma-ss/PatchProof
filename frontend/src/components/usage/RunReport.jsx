import { useState } from "react";
import { AlertTriangle, FileSearch, ListTree, ShieldAlert } from "lucide-react";

import { StatusBadge } from "../common/StatusBadge";
import { nf } from "../../utils/format";
import { agentLabel, reasonText, runFindings } from "../../utils/usage";

/**
 * What one agent run produced, from its stored `result` and `tool_trace` (GET /reviews/{id}). Agents that do not use the
 * Logic Agent's result shape simply show fewer sections: every section checks that its data is there.
 * Repository text (quotes, titles written by the model) is rendered as plain text, never as HTML.
 */

const SEVERITY_TONE = { critical: "danger", high: "danger", medium: "warning", low: "neutral" };

const STATUS_LABEL = {
  SUSPECTED: "Suspected (not executed)",
  REJECTED_EVIDENCE: "Rejected: evidence",
  VERIFIED: "Verified",
};

const lines = (a, b) => (b && b !== a ? `${a}-${b}` : `${a}`);

function Evidence({ items }) {
  return (
    <ul className="mt-2 space-y-2">
      {items.map((e, i) => (
        <li key={i}>
          <div className="text-xs text-muted">
            <span className="font-mono">{e.path}:{lines(e.start_line, e.end_line)}</span>{" "}
            ({e.version === "pr" ? "pull request" : "base"})
            {e.valid === true && e.verified_lines && ` · confirmed at lines ${lines(e.verified_lines[0], e.verified_lines[1])}`}
            {e.valid === undefined && e.verified_lines ? " · quote checked" : ""}
            {e.valid === false && <span className="text-warning"> · not confirmed: {e.problem}</span>}
          </div>
          <pre className="mt-1 overflow-x-auto rounded-md bg-surface-2 p-2 font-mono text-xs">{e.quote}</pre>
        </li>
      ))}
    </ul>
  );
}

function FindingCard({ f, showAgent }) {
  const merged = (f.merged_titles || []).length > 1;
  return (
    <li className="rounded-lg border border-line p-4">
      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge tone={SEVERITY_TONE[f.severity] || "neutral"}>{f.severity}</StatusBadge>
        <StatusBadge tone={f.status === "SUSPECTED" ? "ai" : "warning"}>{STATUS_LABEL[f.status] || f.status}</StatusBadge>
        {showAgent && f.agent && <StatusBadge tone="neutral">{agentLabel(f.agent)}</StatusBadge>}
        <span className="text-xs text-muted">{(f.category || "").replace(/_/g, " ")}
          {f.pr_relation && ` · ${f.pr_relation === "introduced" ? "introduced by this PR" : "exposed by this PR"}`}
          {f.confidence && ` · ${f.confidence} confidence`}</span>
      </div>
      <h4 className="mt-2 font-medium">{f.title}</h4>
      <p className="font-mono text-xs text-subtle">
        {f.symbol ? `${f.symbol} · ` : ""}{f.path}:{lines(f.start_line, f.end_line)}{f.version === "base" ? " (base)" : ""}
      </p>
      {merged && (
        <p className="mt-1 text-xs text-muted">Merged from {f.merged_titles.length} reports: {f.merged_titles.join("; ")}</p>
      )}
      {(f.rejection_reasons || []).length > 0 && (
        <ul className="mt-2 list-disc pl-5 text-xs text-warning">
          {f.rejection_reasons.map((r, i) => <li key={i}>{r}</li>)}
        </ul>
      )}
      {f.explanation && <p className="mt-2 text-sm">{f.explanation}</p>}
      {f.trigger && <p className="mt-1 text-sm"><span className="text-muted">Trigger: </span>{f.trigger}</p>}
      {(f.affected_symbols || []).length > 0 && (
        <p className="mt-1 text-xs text-muted">Affected symbols:{" "}
          <span className="font-mono">{f.affected_symbols.map((s) => s.qualified_name).join(", ")}</span></p>
      )}
      <Evidence items={f.evidence || []} />
    </li>
  );
}

const keyOf = (f, i) => f.finding_id || f.local_id || f.id || i;

export function Findings({ findings, showAgent = false }) {
  if (!findings.length) {
    return <p className="text-sm text-muted">No suspected issue was reported for this pull request.</p>;
  }
  return <ol className="space-y-4">{findings.map((f, i) => <FindingCard key={keyOf(f, i)} f={f} showAgent={showAgent} />)}</ol>;
}

/** Why an agent did not need to run (the Security Agent's gate): one verdict per changed file. */
function SkipDecision({ gate }) {
  if (!gate?.files?.length) return null;
  return (
    <div>
      <h4 className="mb-1 text-xs font-medium text-muted">Changed files ({gate.files.length})</h4>
      <ul className="space-y-0.5 text-xs">
        {gate.files.map((f) => <li key={f.path}><span className="font-mono">{f.path}</span>: {f.why}</li>)}
      </ul>
    </div>
  );
}

function RejectedFindings({ findings }) {
  const [open, setOpen] = useState(false);
  if (!findings.length) return null;
  return (
    <div>
      <button type="button" className="flex items-center gap-1 text-sm font-medium" aria-expanded={open} onClick={() => setOpen(!open)}>
        <AlertTriangle size={14} className="text-warning" aria-hidden="true" />
        {open ? "Hide" : "Show"} {findings.length} rejected finding{findings.length === 1 ? "" : "s"} (evidence not confirmed)
      </button>
      {open && <ol className="mt-2 space-y-4">{findings.map((f, i) => <FindingCard key={keyOf(f, i)} f={f} />)}</ol>}
    </div>
  );
}

export function Coverage({ coverage }) {
  if (!coverage || !coverage.available) return null;
  const missing = coverage.symbols_not_reviewed || [];
  return (
    <div className="text-sm">
      <h4 className="mb-1 text-xs font-medium text-muted">Coverage</h4>
      <p>
        {nf.format(coverage.reviewed)} of {nf.format(coverage.symbols_total)} changed{" "}
        {coverage.symbols_total === 1 ? "symbol" : "symbols"} had {coverage.symbols_total === 1 ? "its" : "their"} source in
        front of the agent
        {coverage.not_reviewed
          ? `; ${nf.format(coverage.not_reviewed)} ${coverage.not_reviewed === 1 ? "was" : "were"} not looked at`
          : ""}.
      </p>
      {coverage.not_looked_up > 0 && (
        <p className="text-xs text-muted">{nf.format(coverage.not_looked_up)} {coverage.not_looked_up_reason}.</p>
      )}
      {missing.length > 0 && (
        <ul className="mt-1 text-xs text-muted">
          {missing.slice(0, 20).map((s, i) => (
            <li key={i}><span className="font-mono">{s.qualified_name || s.path}</span> ({s.change}): {s.reason}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Investigation({ result }) {
  const inv = result.investigation || {};
  const byTool = Object.entries(inv.by_tool || {}).sort((a, b) => b[1] - a[1]);
  return (
    <div className="grid gap-4 text-sm sm:grid-cols-2">
      <div>
        <h4 className="mb-1 text-xs font-medium text-muted">Investigation</h4>
        <p>{nf.format(inv.turns || 0)} model turns, {nf.format(inv.executed || 0)} of {nf.format(inv.tool_calls || 0)} tool calls
          executed{inv.submissions > 1 ? `, ${inv.submissions} submissions` : ""}.</p>
        {byTool.length > 0 && (
          <ul className="mt-1 text-xs text-muted">
            {byTool.map(([t, n]) => <li key={t}><span className="font-mono">{t}</span> × {n}</li>)}
          </ul>
        )}
      </div>
      <div>
        <h4 className="mb-1 text-xs font-medium text-muted">Files examined ({(inv.files_examined || []).length})</h4>
        <ul className="font-mono text-xs">
          {(inv.files_examined || []).slice(0, 30).map((p) => <li key={p}>{p}</li>)}
        </ul>
      </div>
    </div>
  );
}

function Gaps({ result }) {
  const unavailable = Object.entries(result.unavailable_sources || {});
  const injections = result.injection_signals || [];
  const rejected = result.validation ? [] : result.rejected_findings || [];   // validated runs list them with reasons
  if (!unavailable.length && !injections.length && !rejected.length && !result.stopped_early) return null;
  return (
    <div className="space-y-2 text-sm">
      {result.stopped_early && (
        <p className="flex gap-2"><AlertTriangle size={15} className="mt-0.5 shrink-0 text-warning" aria-hidden="true" />
          <span>Stopped early ({result.stopped_early}): {reasonText(result.stopped_early) || "the agent was asked to submit early."}</span></p>
      )}
      {unavailable.length > 0 && (
        <p className="flex gap-2"><FileSearch size={15} className="mt-0.5 shrink-0 text-warning" aria-hidden="true" />
          <span>Source the agent could not read (treated as unknown): {unavailable.map(([k, v]) => `${k} (${v})`).join(", ")}</span></p>
      )}
      {rejected.length > 0 && (
        <p className="flex gap-2"><AlertTriangle size={15} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
          <span>{rejected.length} proposed finding{rejected.length === 1 ? " was" : "s were"} rejected because the evidence
            could not be checked: {rejected.map((r) => r.title).join("; ")}</span></p>
      )}
      {injections.length > 0 && (
        <p className="flex gap-2"><ShieldAlert size={15} className="mt-0.5 shrink-0 text-danger" aria-hidden="true" />
          <span>Repository content contained {injections.length} instruction-like passage{injections.length === 1 ? "" : "s"} (in{" "}
            {[...new Set(injections.map((i) => i.path || "context"))].join(", ")}); they were treated as data.</span></p>
      )}
    </div>
  );
}

const OUTCOME_TONE = { OK: "success", ERROR: "danger", INVALID: "warning", DUPLICATE: "neutral", REFUSED: "warning" };

export function ToolTrace({ rows }) {
  const [open, setOpen] = useState(false);
  if (rows === null || rows === undefined) {
    return <p className="text-xs text-subtle">The tool-call trace is not recorded on this database yet.</p>;
  }
  if (!rows.length) return <p className="text-xs text-subtle">No tool calls.</p>;
  return (
    <div>
      <button type="button" className="flex items-center gap-1 text-sm font-medium" aria-expanded={open} onClick={() => setOpen(!open)}>
        <ListTree size={14} aria-hidden="true" /> {open ? "Hide" : "Show"} tool-call trace ({rows.length})
      </button>
      {open && (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="text-left text-muted">
              <tr><th className="py-1 pr-3 font-medium">Turn</th><th className="py-1 pr-3 font-medium">Tool</th>
                <th className="py-1 pr-3 font-medium">Arguments</th><th className="py-1 pr-3 font-medium">Outcome</th>
                <th className="py-1 pr-3 font-medium">Result</th><th className="py-1 pr-3 font-medium">Time</th></tr>
            </thead>
            <tbody className="divide-y divide-line">
              {rows.map((t) => (
                <tr key={t.seq} className="align-top">
                  <td className="py-1 pr-3 tabular-nums">{t.turn}</td>
                  <td className="py-1 pr-3 font-mono">{t.tool}</td>
                  <td className="max-w-md break-all py-1 pr-3 font-mono text-subtle">{JSON.stringify(t.arguments)}</td>
                  <td className="py-1 pr-3"><StatusBadge tone={OUTCOME_TONE[t.outcome] || "neutral"}>{t.outcome}</StatusBadge>
                    {t.error_code && <div className="mt-0.5 font-mono text-subtle">{t.error_code}</div>}</td>
                  <td className="py-1 pr-3 tabular-nums">{t.result_chars ? `${nf.format(t.result_chars)} chars` : "—"}</td>
                  <td className="py-1 pr-3 tabular-nums">{t.latency_ms === null ? "—" : `${t.latency_ms} ms`}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** Everything a run produced. */
export function RunReport({ run }) {
  const r = run.result;
  const found = runFindings(run);
  return (
    <div className="space-y-4">
      {run.error && <p className="break-words font-mono text-xs text-subtle">{run.error}</p>}
      {r && r.summary && <p className="text-sm">{r.summary}</p>}
      {r?.skipped && <SkipDecision gate={r.gate} />}
      {found && (
        <div className="space-y-3">
          <h4 className="text-sm font-medium">
            Findings{run.status !== "COMPLETED" ? " so far (partial)" : ""}
          </h4>
          {found.validated && r?.validation?.status === "NOT_RUN" && (
            <p className="text-xs text-warning">The findings could not be re-checked at the pinned commit
              ({r.validation.reason}); none is reported as suspected.</p>
          )}
          <Findings findings={found.validated ? found.list.filter((f) => f.status !== "REJECTED_EVIDENCE") : found.list} />
          {found.validated && <RejectedFindings findings={found.list.filter((f) => f.status === "REJECTED_EVIDENCE")} />}
        </div>
      )}
      {r && <Coverage coverage={r.coverage} />}
      {r && <Gaps result={r} />}
      {r && r.investigation && <Investigation result={r} />}
      {!r && <p className="text-sm text-subtle">This run stored no result.</p>}
      <ToolTrace rows={run.tool_trace} />
    </div>
  );
}
