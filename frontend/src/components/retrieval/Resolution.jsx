import { useState } from "react";
import { Link } from "react-router-dom";

import {
  useCallees, useCallers, useFileDependencies, useFileDependents, useHierarchy, usePossibleCallers, useReferenceEvidence,
} from "../../hooks/retrieval";
import { nf } from "../../utils/format";
import { REF_ORDER, REF_STATUS, reasonText, sourceLink, symbolLink } from "../../utils/refs";
import { Button } from "../common/Button";
import { Card, Row, Rows } from "../common/Card";
import { Notice } from "../common/feedback";
import { ParseBadge, StatusPill } from "./Badges";
import { Pager } from "./Pager";
import { QueryState } from "./QueryState";

const th = "px-3 py-2 text-left text-xs font-medium text-muted";
const td = "px-3 py-2 align-top";

export function SymbolLink({ sym, base }) {
  if (!sym) return <span className="text-subtle">module level</span>;
  return (
    <Link className="font-mono text-[13px] text-brand hover:underline" to={symbolLink(base, sym)} title={`${sym.file_path}:${sym.start_line}`}>
      {sym.qualified_name}
    </Link>
  );
}

/** What each of the six states means. Shown once per page that mixes states. */
export function StatusLegend() {
  return (
    <details className="rounded-md border border-line bg-surface-2 px-3 py-2 text-sm">
      <summary className="cursor-pointer text-muted">What do these states mean?</summary>
      <dl className="mt-2 space-y-2">
        {REF_ORDER.map((s) => (
          <div key={s} className="flex flex-wrap items-start gap-x-3 gap-y-1">
            <dt className="w-44 shrink-0"><StatusPill status={s} /></dt>
            <dd className="min-w-0 flex-1 text-xs text-muted">{REF_STATUS[s].meaning}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

function PartialNote({ parse }) {
  if (!parse || parse.complete) return null;
  return <span className="ml-1 align-middle" title={parse.message || ""}><ParseBadge status={parse.status} /></span>;
}

// --------------------------------------------------------------------------------------------- evidence
/** The stored proof for one reference, loaded when opened. The evidence document holds paths, names and lines only. */
export function EvidencePanel({ kind, referenceId, base }) {
  const q = useReferenceEvidence(kind, referenceId);
  return (
    <QueryState query={q} rows={2}>
      {(env) => {
        const e = env.data;
        const reason = reasonText(e.reason_code);
        return (
          <div className="space-y-2 text-sm" aria-label="Resolution evidence">
            <p className="flex flex-wrap items-center gap-2">
              <StatusPill status={e.resolution} />
              {e.method && <span className="text-xs text-muted">method <code>{e.method}</code></span>}
              {e.resolver_version != null && <span className="text-xs text-muted">resolver v{e.resolver_version}</span>}
              <PartialNote parse={e.parse} />
            </p>
            {e.resolution === "PENDING" && <p className="text-xs text-muted">{REF_STATUS.PENDING.meaning} There is no evidence to show.</p>}
            {reason && <p className="text-xs"><span className="text-muted">Why it was not linked:</span> {reason} <code className="text-subtle">({e.reason_code})</code></p>}
            {e.target?.symbol && <p className="text-xs"><span className="text-muted">Target:</span> <SymbolLink sym={e.target.symbol} base={base} /></p>}
            {e.target?.file_path && !e.target.symbol && <p className="text-xs"><span className="text-muted">Target file:</span> <code>{e.target.file_path}</code></p>}
            {e.candidates.length > 0 && (
              <div className="text-xs">
                <p className="text-muted">Candidates ({e.candidate_count ?? e.candidates.length}), none verified:</p>
                <ul className="ml-4 list-disc">
                  {e.candidates.map((c, i) => <li key={i}>{c.symbol ? <SymbolLink sym={c.symbol} base={base} /> : <code>{c.file_path}</code>}</li>)}
                </ul>
              </div>
            )}
            {e.evidence && (
              <details className="text-xs">
                <summary className="cursor-pointer text-muted">Evidence document</summary>
                <pre className="mt-1 max-h-60 overflow-auto rounded-md bg-surface-2 p-2">{JSON.stringify(e.evidence, null, 2)}</pre>
              </details>
            )}
          </div>
        );
      }}
    </QueryState>
  );
}

/** A "Why?" toggle that reveals the evidence under a table row. */
export function EvidenceToggle({ open, onToggle, label }) {
  return (
    <button type="button" className="text-xs text-brand underline" aria-expanded={open} aria-label={`${open ? "Hide" : "Show"} evidence for ${label}`} onClick={onToggle}>
      {open ? "Hide evidence" : "Evidence"}
    </button>
  );
}

// --------------------------------------------------------------------------------------------- callers
const CALLER_FILTERS = [["", "Exact and inferred"], ["EXACT", "Exact only"], ["INFERRED", "Inferred only"]];

/** Verified callers: only calls a resolver tied to this symbol with evidence. Never a name match. */
export function CallersPanel({ symbolId, base }) {
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState(null);
  const q = useCallers(symbolId, { status: status || undefined, offset, limit: 25 });
  return (
    <div className="space-y-3">
      <label className="block text-xs text-muted">Show{" "}
        <select aria-label="Caller filter" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); setOpen(null); }}
          className="rounded border border-line-strong bg-surface px-1.5 py-1 text-xs">
          {CALLER_FILTERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </label>
      <QueryState query={q} isEmpty={(e) => e.data.callers.length === 0 && (e.page?.offset ?? 0) === 0}
        empty={{ title: "No verified callers", children: "No call has been resolved to this symbol. That does not mean nothing calls it: see possible callers and the coverage on the overview." }}>
        {(env) => {
          const d = env.data;
          return (
            <>
              <p className="text-xs text-muted">
                {nf.format((d.totals.EXACT || 0) + (d.totals.INFERRED || 0))} verified in total:{" "}
                <StatusPill status="EXACT" count={d.totals.EXACT || 0} /> <StatusPill status="INFERRED" count={d.totals.INFERRED || 0} />
              </p>
              {(d.overrides.length > 0 || d.overridden_by.length > 0) && (
                <Notice tone="info" title="Inheritance can change who is reached">
                  {d.overrides.length > 0 && <p>This method overrides: {d.overrides.map((o) => <SymbolLink key={o.symbol_id} sym={o} base={base} />)}</p>}
                  {d.overridden_by.length > 0 && <p>Overridden in: {d.overridden_by.map((o) => <span key={o.symbol_id} className="mr-2"><SymbolLink sym={o} base={base} /></span>)}. A call through the base class may reach one of these instead.</p>}
                </Notice>
              )}
              <div className="overflow-x-auto rounded-md border border-line">
                <table className="w-full text-sm">
                  <thead className="bg-surface-2"><tr><th className={th}>Call site</th><th className={th}>Called as</th><th className={th}>Made in</th><th className={th}>Result</th><th className={th} /></tr></thead>
                  <tbody className="divide-y divide-line">
                    {d.callers.map((c) => (
                      <CallerRow key={c.call_id} c={c} base={base} open={open === c.call_id} onToggle={() => setOpen(open === c.call_id ? null : c.call_id)} />
                    ))}
                  </tbody>
                </table>
              </div>
              <Pager page={env.page} onOffset={(o) => { setOffset(o); setOpen(null); }} busy={q.isFetching} />
            </>
          );
        }}
      </QueryState>
    </div>
  );
}

function CallerRow({ c, base, open, onToggle }) {
  return (
    <>
      <tr>
        <td className={`${td} font-mono text-xs`}>
          <Link className="text-brand hover:underline" to={sourceLink(base, c.caller_file_path, c.line)}>{c.caller_file_path}:{c.line ?? "?"}</Link>
          {c.caller_is_test && <span className="ml-1.5 rounded bg-neutral-soft px-1.5 py-0.5 text-[11px] text-neutral">test</span>}
        </td>
        <td className={`${td} font-mono text-[13px]`}>{c.callee_expr}</td>
        <td className={td}><SymbolLink sym={c.caller} base={base} /><PartialNote parse={c.parse} /></td>
        <td className={td}>
          <StatusPill status={c.resolution} />
          {c.method && <span className="ml-1.5 text-xs text-muted">{c.method}</span>}
          {c.caveats.length > 0 && <p className="mt-1 text-xs text-warning">Assumes: {c.caveats.map((x) => x.replace(/_/g, " ")).join(", ")}</p>}
        </td>
        <td className={td}><EvidenceToggle open={open} onToggle={onToggle} label={`${c.callee_expr} at line ${c.line}`} /></td>
      </tr>
      {open && <tr><td colSpan={5} className="bg-surface-2 px-3 py-2"><EvidencePanel kind="call" referenceId={c.call_id} base={base} /></td></tr>}
    </>
  );
}

// ----------------------------------------------------------------------------------- possible callers
/** Ambiguous calls that list this symbol as one candidate. Not callers: shown apart, with the other candidates. */
export function PossibleCallersPanel({ symbolId, base }) {
  const [offset, setOffset] = useState(0);
  const q = usePossibleCallers(symbolId, offset, 25);
  return (
    <div className="space-y-3">
      <Notice tone="warning" title="Not verified callers">
        Each call below was proven to reach one of several symbols, this one among them. A resolver could not tell which, so none of
        them is counted as a caller.
      </Notice>
      <QueryState query={q} isEmpty={(e) => e.data.possible_callers.length === 0 && (e.page?.offset ?? 0) === 0} empty={{ title: "No ambiguous calls point at this symbol" }}>
        {(env) => (
          <>
            <ul className="space-y-2">
              {env.data.possible_callers.map((p) => (
                <li key={p.call_id} className="rounded-md border border-line p-3 text-sm">
                  <p className="flex flex-wrap items-center gap-2">
                    <StatusPill status="AMBIGUOUS" />
                    <Link className="font-mono text-xs text-brand hover:underline" to={sourceLink(base, p.caller_file_path, p.line)}>{p.caller_file_path}:{p.line ?? "?"}</Link>
                    <code className="text-[13px]">{p.callee_expr}</code>
                    <PartialNote parse={p.parse} />
                  </p>
                  <p className="mt-1 text-xs text-muted">
                    Made in <SymbolLink sym={p.caller} base={base} />{p.reason && <> · {reasonText(p.reason)}</>}
                  </p>
                  {p.candidates.length > 0 && (
                    <p className="mt-1 text-xs text-muted">All candidates ({p.candidate_count ?? p.candidates.length}):{" "}
                      {p.candidates.map((c) => <span key={c.symbol_id} className="mr-2"><SymbolLink sym={c} base={base} /></span>)}</p>
                  )}
                </li>
              ))}
            </ul>
            <Pager page={env.page} onOffset={setOffset} busy={q.isFetching} />
          </>
        )}
      </QueryState>
    </div>
  );
}

// ------------------------------------------------------------------------------------------- callees
function UnresolvedBreakdown({ byReason }) {
  const entries = Object.entries(byReason || {}).sort((a, b) => b[1] - a[1]);
  if (!entries.length) return null;
  return (
    <ul className="space-y-0.5 text-xs">
      {entries.map(([code, n]) => <li key={code}><span className="tabular-nums">{nf.format(n)}</span> · {reasonText(code)} <code className="text-subtle">({code})</code></li>)}
    </ul>
  );
}

/** What a symbol calls, kept in four separate groups so a count of "callees" never mixes verified and unverified. */
export function CalleesPanel({ symbolId, base }) {
  const q = useCallees(symbolId);
  return (
    <QueryState query={q} rows={4}>
      {(env) => {
        const d = env.data;
        const unresolvedTotal = Object.values(d.unresolved_by_reason).reduce((a, b) => a + b, 0);
        return (
          <div className="space-y-4">
            <p className="text-xs text-muted">{nf.format(d.total_calls)} calls are made directly inside this symbol (nested functions excluded).</p>
            <section aria-label="Resolved callees">
              <h3 className="flex items-center gap-2 text-sm font-medium"><StatusPill status="EXACT" /> <StatusPill status="INFERRED" /> Resolved to a symbol in this repository</h3>
              {d.resolved.length === 0 ? <p className="mt-1 text-sm text-subtle">No call inside this symbol was resolved to another symbol here.</p> : (
                <ul className="mt-1 divide-y divide-line text-sm">
                  {d.resolved.map((r) => (
                    <li key={r.symbol.symbol_id} className="flex flex-wrap items-baseline justify-between gap-2 py-1.5">
                      <SymbolLink sym={r.symbol} base={base} />
                      <span className="text-xs text-muted tabular-nums">
                        {r.call_count} call{r.call_count === 1 ? "" : "s"}{r.inferred_count > 0 && ` (${r.inferred_count} inferred)`} · line{r.lines.length === 1 ? "" : "s"} {r.lines.join(", ")}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              {d.resolved_truncated && <p className="mt-1 text-xs text-warning">Only the first callees are listed.</p>}
            </section>
            <section aria-label="External callees">
              <h3 className="flex items-center gap-2 text-sm font-medium"><StatusPill status="EXTERNAL" /> Outside this repository</h3>
              {d.external.length === 0 ? <p className="mt-1 text-sm text-subtle">None.</p> : (
                <ul className="mt-1 divide-y divide-line text-sm">
                  {d.external.map((x) => (
                    <li key={x.qualname} className="flex flex-wrap items-baseline justify-between gap-2 py-1.5">
                      <code className="text-[13px]">{x.qualname}</code>
                      <span className="text-xs text-muted">{x.origin ? x.origin.replace(/_/g, " ") : "external"} · {x.call_count}</span>
                    </li>
                  ))}
                </ul>
              )}
              {d.external_truncated && <p className="mt-1 text-xs text-warning">Only the first external callees are listed.</p>}
              <p className="mt-1 text-xs text-subtle">External calls were recognised as leaving the repository. They were not followed and are not verified.</p>
            </section>
            <section aria-label="Calls not linked">
              <h3 className="text-sm font-medium">Not linked to any symbol</h3>
              <ul className="mt-1 space-y-1 text-sm">
                <li className="flex items-center gap-2"><StatusPill status="AMBIGUOUS" count={d.ambiguous_count} /></li>
                <li className="flex items-center gap-2"><StatusPill status="UNRESOLVED" count={unresolvedTotal} /></li>
                <li className="flex items-center gap-2"><StatusPill status="PENDING" count={d.pending_count} /></li>
              </ul>
              {unresolvedTotal > 0 && <div className="mt-2"><p className="text-xs text-muted">Why calls stayed unresolved:</p><UnresolvedBreakdown byReason={d.unresolved_by_reason} /></div>}
            </section>
          </div>
        );
      }}
    </QueryState>
  );
}

// ----------------------------------------------------------------------------------------- hierarchy
export function HierarchyPanel({ symbolId, base }) {
  const q = useHierarchy(symbolId);
  return (
    <QueryState query={q} rows={3}>
      {(env) => {
        const d = env.data;
        const none = !d.bases.length && !d.subclasses.length && !d.overrides.length && !d.overridden_by.length;
        if (none) return <p className="text-sm text-muted">No base classes, subclasses or overrides are recorded for this symbol.</p>;
        return (
          <div className="space-y-4 text-sm">
            <section aria-label="Base classes">
              <h3 className="font-medium">Base classes</h3>
              {d.bases.length === 0 ? <p className="mt-1 text-subtle">None declared.</p> : (
                <ul className="mt-1 divide-y divide-line">
                  {d.bases.map((b, i) => (
                    <li key={`${b.text}-${i}`} className="flex flex-wrap items-center gap-2 py-1.5">
                      <StatusPill status={b.status} />
                      {b.symbol ? <SymbolLink sym={b.symbol} base={base} /> : <code className="text-[13px]">{b.text}</code>}
                      {b.symbol && b.symbol.qualified_name !== b.text && <span className="text-xs text-subtle">written as {b.text}</span>}
                      {b.line && <span className="text-xs text-subtle">L{b.line}</span>}
                    </li>
                  ))}
                </ul>
              )}
              {d.bases.some((b) => !REF_STATUS[b.status]?.resolved) && (
                <p className="mt-1 text-xs text-muted">Bases that are not resolved are shown as written. An unresolved or external base means inherited members cannot be fully known.</p>
              )}
            </section>
            <section aria-label="Subclasses">
              <h3 className="font-medium">Subclasses <span className="text-xs font-normal text-muted">(resolved only)</span></h3>
              {d.subclasses.length === 0 ? <p className="mt-1 text-subtle">None found in this repository.</p> : (
                <ul className="mt-1 space-y-0.5">{d.subclasses.map((s) => <li key={s.symbol_id}><SymbolLink sym={s} base={base} /></li>)}</ul>
              )}
              {d.subclasses_truncated && <p className="mt-1 text-xs text-warning">Only the first subclasses are listed.</p>}
            </section>
            {(d.overrides.length > 0 || d.overridden_by.length > 0) && (
              <section aria-label="Overrides">
                <h3 className="font-medium">Overrides</h3>
                {d.overrides.length > 0 && <p className="mt-1">Overrides: {d.overrides.map((o) => <span key={o.symbol_id} className="mr-2"><SymbolLink sym={o} base={base} /></span>)}</p>}
                {d.overridden_by.length > 0 && <p className="mt-1">Overridden by: {d.overridden_by.map((o) => <span key={o.symbol_id} className="mr-2"><SymbolLink sym={o} base={base} /></span>)}</p>}
                {d.overridden_by_truncated && <p className="mt-1 text-xs text-warning">Only the first overriding methods are listed.</p>}
              </section>
            )}
          </div>
        );
      }}
    </QueryState>
  );
}

// ------------------------------------------------------------------------------------- dependencies
function DependencyTable({ rows, base }) {
  return (
    <ul className="divide-y divide-line text-sm">
      {rows.map((r) => (
        <li key={r.file_path} className="flex flex-wrap items-baseline justify-between gap-2 py-1.5">
          <span>
            <Link className="font-mono text-xs text-brand hover:underline" to={`${base}/knowledge-base?${new URLSearchParams({ path: r.file_path, tab: "dependencies" })}`}>{r.file_path}</Link>
            <PartialNote parse={r.parse} />
          </span>
          <span className="text-xs text-muted tabular-nums">
            {r.import_count} import{r.import_count === 1 ? "" : "s"}
            {r.statuses?.INFERRED > 0 && ` (${r.statuses.INFERRED} inferred)`} · line{r.lines.length === 1 ? "" : "s"} {r.lines.join(", ")}
          </span>
        </li>
      ))}
    </ul>
  );
}

export function DependenciesPanel({ path, base }) {
  const deps = useFileDependencies(path);
  const dependents = useFileDependents(path);
  return (
    <div className="space-y-5">
      <QueryState query={deps} rows={4}>
        {(env) => {
          const d = env.data;
          const unresolved = Object.values(d.unresolved_by_reason).reduce((a, b) => a + b, 0);
          return (
            <>
              <p className="text-xs text-muted">{nf.format(d.total_imports)} imports are written in this file.</p>
              <section aria-label="Resolved dependencies">
                <h3 className="flex items-center gap-2 text-sm font-medium"><StatusPill status="EXACT" /> <StatusPill status="INFERRED" /> Imports resolved to files in this repository</h3>
                {d.dependencies.length === 0 ? <p className="mt-1 text-sm text-subtle">No import was resolved to another file in this repository.</p> : <DependencyTable rows={d.dependencies} base={base} />}
              </section>
              <section aria-label="External dependencies">
                <h3 className="flex items-center gap-2 text-sm font-medium"><StatusPill status="EXTERNAL" /> Outside this repository</h3>
                {d.external.length === 0 ? <p className="mt-1 text-sm text-subtle">None.</p> : (
                  <ul className="mt-1 divide-y divide-line text-sm">
                    {d.external.map((x) => (
                      <li key={x.module} className="flex flex-wrap items-baseline justify-between gap-2 py-1.5">
                        <code className="text-[13px]">{x.module}</code>
                        <span className="text-xs text-muted">{x.origin ? x.origin.replace(/_/g, " ") : "external"} · {x.import_count}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
              {d.ambiguous.length > 0 && (
                <section aria-label="Ambiguous imports">
                  <h3 className="flex items-center gap-2 text-sm font-medium"><StatusPill status="AMBIGUOUS" count={d.ambiguous.length} /> Could be several files</h3>
                  <ul className="mt-1 space-y-1 text-sm">
                    {d.ambiguous.map((a, i) => (
                      <li key={i}><code className="text-[13px]">{a.module}</code> <span className="text-xs text-muted">line {a.line ?? "?"}{a.reason && ` · ${reasonText(a.reason)}`}</span>
                        {a.candidate_paths.length > 0 && <span className="block text-xs text-muted">candidates: {a.candidate_paths.join(", ")}</span>}</li>
                    ))}
                  </ul>
                </section>
              )}
              <section aria-label="Imports not linked">
                <h3 className="text-sm font-medium">Not linked</h3>
                <p className="mt-1 flex flex-wrap items-center gap-2"><StatusPill status="UNRESOLVED" count={unresolved} /> <StatusPill status="PENDING" count={d.pending_count} /></p>
                {unresolved > 0 && <div className="mt-2"><UnresolvedBreakdown byReason={d.unresolved_by_reason} /></div>}
              </section>
            </>
          );
        }}
      </QueryState>
      <QueryState query={dependents} rows={2}>
        {(env) => {
          const d = env.data;
          return (
            <>
              <section aria-label="Dependents">
                <h3 className="flex items-center gap-2 text-sm font-medium"><StatusPill status="EXACT" /> <StatusPill status="INFERRED" /> Files that import this file</h3>
                {d.dependents.length === 0 ? <p className="mt-1 text-sm text-subtle">No file was resolved as importing this one.</p> : <DependencyTable rows={d.dependents} base={base} />}
              </section>
              {d.possible_dependents.length > 0 && (
                <section aria-label="Possible dependents">
                  <h3 className="flex items-center gap-2 text-sm font-medium"><StatusPill status="AMBIGUOUS" /> Files that may import this file</h3>
                  <p className="text-xs text-muted">Their import was ambiguous and lists this file as one candidate. Not verified.</p>
                  <DependencyTable rows={d.possible_dependents} base={base} />
                  {d.possible_truncated && <p className="mt-1 text-xs text-warning">Only the first files are listed.</p>}
                </section>
              )}
            </>
          );
        }}
      </QueryState>
    </div>
  );
}

// --------------------------------------------------------------------------------------------- coverage
function StatusCounts({ title, cov }) {
  const total = cov.total || 0;
  return (
    <div>
      <h3 className="text-sm font-medium">{title} <span className="font-normal text-muted tabular-nums">({nf.format(total)})</span></h3>
      <ul className="mt-2 space-y-1.5 text-sm">
        {REF_ORDER.map((s) => {
          const n = cov.by_status[s] || 0;
          return (
            <li key={s} className={`flex items-center gap-3 ${n === 0 ? "opacity-60" : ""}`}>
              <span className="w-40 shrink-0"><StatusPill status={s} /></span>
              <span className="h-1.5 flex-1 overflow-hidden rounded bg-surface-2" aria-hidden="true"><span className="block h-full bg-brand" style={{ width: `${total ? (100 * n) / total : 0}%` }} /></span>
              <span className="w-14 text-right tabular-nums text-muted">{nf.format(n)}</span>
            </li>
          );
        })}
      </ul>
      {cov.classified_fraction != null && (
        <p className="mt-2 text-xs text-muted" title="(exact + inferred + external) / references a resolver has attempted">
          {Math.round(cov.classified_fraction * 100)}% of attempted references were classified as resolved or external. The rest were left unresolved or ambiguous rather than guessed.
        </p>
      )}
      {Object.keys(cov.pending_by_language || {}).length > 0 && (
        <p className="mt-1 text-xs text-muted">
          Not attempted: {Object.entries(cov.pending_by_language).map(([l, n]) => `${nf.format(n)} in ${l}`).join(", ")}. These languages have no resolver yet, so they are pending, not unresolved.
        </p>
      )}
      {cov.affected_by_incomplete_files > 0 && (
        <p className="mt-1 text-xs text-warning">{nf.format(cov.affected_by_incomplete_files)} references are unresolved because a file was only partially parsed or failed to parse.</p>
      )}
      {Object.keys(cov.reasons).length > 0 && (
        <details className="mt-2 text-xs"><summary className="cursor-pointer text-muted">Why references were not linked</summary>
          <div className="mt-1"><UnresolvedBreakdown byReason={cov.reasons} /></div></details>
      )}
    </div>
  );
}

/** Resolution coverage of the indexed snapshot (summary.resolution). Measured on stored results only. */
export function ResolutionCoverageCard({ coverage }) {
  if (!coverage) return null;
  const edges = Object.entries(coverage.hierarchy.edges_by_type);
  const unlinkedBases = Object.entries(coverage.hierarchy.bases_not_linked_by_status);
  const versions = Object.entries(coverage.resolver_versions).map(([v, n]) => `v${v}: ${nf.format(n)}`).join(", ");
  return (
    <Card id="resolution-coverage" title="Reference resolution">
      <div className="space-y-4">
        <p className="text-sm text-muted">
          How many calls and imports a resolver linked to a definition, and what happened to the rest. Only exact and inferred results are
          relationships; ambiguous, external, unresolved and pending references are kept apart and never counted as links.
        </p>
        <StatusLegend />
        <div className="grid gap-6 lg:grid-cols-2">
          <StatusCounts title="Calls" cov={coverage.calls} />
          <StatusCounts title="Imports" cov={coverage.imports} />
        </div>
        <Rows>
          <Row label="Class hierarchy edges">{edges.length ? edges.map(([t, n]) => `${nf.format(n)} ${t.toLowerCase()}`).join(" · ") : "None"}</Row>
          <Row label="Base classes not linked">{unlinkedBases.length ? unlinkedBases.map(([s, n]) => `${nf.format(n)} ${s.toLowerCase()}`).join(" · ") : "None"}</Row>
          <Row label="Resolver version (references written)">{versions || "—"}</Row>
        </Rows>
      </div>
    </Card>
  );
}

/** A collapsible card used on the symbol page: opens on demand so nothing is requested until asked. */
export function OnDemandCard({ id, title, hint, children, openLabel = "Show" }) {
  const [open, setOpen] = useState(false);
  return (
    <Card id={id} title={title} action={<Button size="sm" onClick={() => setOpen((v) => !v)} aria-expanded={open}>{open ? "Hide" : openLabel}</Button>}>
      {open ? children : <p className="text-sm text-muted">{hint}</p>}
    </Card>
  );
}
