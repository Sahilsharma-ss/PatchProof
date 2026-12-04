import { Fragment, useState } from "react";
import { Link } from "react-router-dom";

import { useEntity, useEntityReferenceEvidence, useEntityReferences, useEntityRelations } from "../../hooks/retrieval";
import { REF_ORDER, reasonText, sourceLink, symbolLink } from "../../utils/refs";
import { kindLabel } from "../../utils/entities";
import { nf } from "../../utils/format";
import { Button } from "../common/Button";
import { Card, Row, Rows } from "../common/Card";
import { ReferenceBadge, StatusPill } from "./Badges";
import { Pager } from "./Pager";
import { QueryState } from "./QueryState";

const th = "px-3 py-2 text-left text-xs font-medium text-muted";
const td = "px-3 py-2 align-top";

function Target({ target, base }) {
  if (!target) return <span className="text-subtle">—</span>;
  if (target.symbol) {
    return (
      <Link className="break-all font-mono text-xs text-brand hover:underline" to={symbolLink(base, target.symbol)}>
        {target.symbol.type.toLowerCase()} {target.symbol.qualified_name.split("/").slice(-2).join("/")} <span className="text-subtle">· {target.symbol.file_path}:{target.symbol.start_line}</span>
      </Link>
    );
  }
  return <Link className="break-all font-mono text-xs text-brand hover:underline" to={sourceLink(base, target.file_path)}>{target.file_path}</Link>;
}

export function EntityEvidencePanel({ referenceId, base }) {
  const q = useEntityReferenceEvidence(referenceId);
  return (
    <QueryState query={q} rows={2}>
      {(env) => {
        const e = env.data;
        const doc = e.evidence;
        return (
          <div className="space-y-2 text-sm" aria-label="Resolution evidence">
            <p className="text-xs text-muted">
              {e.method ? `method ${e.method} · ` : ""}{e.resolver_version != null ? `resolver v${e.resolver_version}` : "not resolved yet"}
              {e.reason_code && <> · {reasonText(e.reason_code)}</>}
            </p>
            {e.candidates.length > 0 && (
              <div><span className="text-xs font-medium">Candidates ({e.candidate_count ?? e.candidates.length})</span>
                <ul className="mt-1 space-y-0.5">{e.candidates.map((c, i) => <li key={i}><Target target={c} base={base} /></li>)}</ul></div>
            )}
            {doc?.caveats?.length > 0 && <p className="text-xs"><span className="font-medium">Assumes:</span> {doc.caveats.map((c) => c.replace(/_/g, " ")).join(" · ")}</p>}
            {doc?.steps?.length > 0 && (
              <ol className="list-decimal space-y-0.5 pl-5 text-xs text-muted">{doc.steps.map((s, i) => (
                <li key={i}><span className="font-medium text-fg">{s.k.replace(/_/g, " ")}</span> {Object.entries(s).filter(([k]) => k !== "k").map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join(" ")}</li>
              ))}</ol>
            )}
            {doc?.completeness && <p className="text-xs text-subtle">Read {doc.completeness.consulted_count} file(s){doc.completeness.incomplete?.length ? `; incomplete: ${doc.completeness.incomplete.join(", ")}` : ""}.</p>}
            {doc && <details className="text-xs"><summary className="cursor-pointer text-muted">Evidence document</summary><pre className="mt-1 max-h-48 overflow-auto rounded bg-surface-2 p-2">{JSON.stringify(doc, null, 2)}</pre></details>}
          </div>
        );
      }}
    </QueryState>
  );
}

/** References of entities as stored, each with the badge for what a resolver proved (never inferred from names). */
export function EntityRefsTable({ refs, base, showFile = false }) {
  const [open, setOpen] = useState(null);
  const cols = 5 + (showFile ? 1 : 0);
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full text-sm">
        <thead className="bg-surface-2"><tr>
          {showFile && <th className={th}>File</th>}
          <th className={th}>Line</th><th className={th}>Kind</th><th className={th}>As written</th><th className={th}>Reference</th><th className={th}>Points at</th><th className={th} />
        </tr></thead>
        <tbody className="divide-y divide-line">
          {refs.map((r) => (
            <Fragment key={r.ref_id}>
              <tr>
                {showFile && <td className={`${td} break-all font-mono text-xs`}><Link className="text-brand hover:underline" to={sourceLink(base, r.file_path, r.line)}>{r.file_path}</Link></td>}
                <td className={`${td} tabular-nums`}>{r.line ?? "—"}</td>
                <td className={`${td} text-xs`}>{kindLabel(r.kind)}{r.qualifier && <span className="text-subtle"> · {r.qualifier}</span>}</td>
                <td className={`${td} break-all font-mono text-[13px]`}>
                  {r.name || <span className="text-subtle">(empty)</span>}
                  {r.dynamic && <span className="ml-1.5 rounded bg-warning-soft px-1.5 py-0.5 text-[11px] text-warning" title="The value is built at run time and is never resolved">dynamic</span>}
                </td>
                <td className={td}><ReferenceBadge item={r} />{!r.resolved && r.reason_code && <p className="mt-1 max-w-xs text-xs text-subtle">{reasonText(r.reason_code)}</p>}</td>
                <td className={td}><Target target={r.target} base={base} /></td>
                <td className={td}>
                  <Button size="sm" aria-expanded={open === r.ref_id} aria-label={`${open === r.ref_id ? "Hide" : "Show"} evidence for ${r.name || r.kind} at line ${r.line}`}
                    onClick={() => setOpen(open === r.ref_id ? null : r.ref_id)}>{open === r.ref_id ? "Hide" : "Evidence"}</Button>
                </td>
              </tr>
              {open === r.ref_id && <tr><td colSpan={cols + 1} className="bg-surface-2 px-3 py-2"><EntityEvidencePanel referenceId={r.ref_id} base={base} /></td></tr>}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const STATUS_FILTERS = ["ALL", ...REF_ORDER];

/** The "References" tab of a file: filter by status, with the reason for every non-link. */
export function EntityReferencesTab({ path, base }) {
  const [status, setStatus] = useState("ALL");
  const [offset, setOffset] = useState(0);
  const q = useEntityReferences({ path, status: status === "ALL" ? undefined : status, limit: 50, offset });
  return (
    <div className="space-y-3">
      <p className="text-xs text-subtle">
        References between this file&apos;s entities and other files, languages and the database schema: stylesheets, scripts, element ids, CSS variables, SQL tables and columns, DOM
        lookups, embedded queries. Only <span className="font-medium">Resolved</span> entries are links. <span className="font-medium">Ambiguous</span>, <span className="font-medium">External</span>,
        <span className="font-medium"> Unresolved</span> (with its reason) and <span className="font-medium">Pending</span> are shown as they are; a dynamic value is never guessed.
      </p>
      <div role="group" aria-label="Filter by status" className="flex flex-wrap gap-1">
        {STATUS_FILTERS.map((s) => (
          <button key={s} type="button" aria-pressed={status === s} onClick={() => { setStatus(s); setOffset(0); }}
            className={`rounded-full border px-2.5 py-1 text-xs ${status === s ? "border-brand bg-info-soft font-medium" : "border-line-strong text-muted hover:text-fg"}`}>
            {s === "ALL" ? "All" : s.charAt(0) + s.slice(1).toLowerCase()}
          </button>
        ))}
      </div>
      <QueryState query={q} isEmpty={(e) => e.data.length === 0 && e.page?.offset === 0} empty={{ title: status === "ALL" ? "No entity references in this file" : "No references with this status" }}>
        {(env) => <><EntityRefsTable refs={env.data} base={base} /><Pager page={env.page} onOffset={setOffset} busy={q.isFetching} /></>}
      </QueryState>
    </div>
  );
}

// --------------------------------------------------------------------------------------------- attributes

const clipText = (v, n = 160) => { const t = typeof v === "string" ? v : JSON.stringify(v); return t.length > n ? `${t.slice(0, n - 1)}…` : t; };

function pairs(entity) {
  const a = entity.attributes || {};
  const t = entity.type;
  const out = [];
  const add = (label, value) => { if (value !== undefined && value !== null && value !== "" && !(Array.isArray(value) && !value.length)) out.push([label, Array.isArray(value) ? value.join(", ") : typeof value === "boolean" ? (value ? "yes" : "no") : String(value)]); };
  if (t.startsWith("HTML_") || t === "JSX_ELEMENT") {
    add("Tag", a.tag); add("Id", a.id); add("Classes", a.classes); add("Role", a.role); add("Control", a.control); add("Type", a.type);
    add("Action", a.action); add("Method", a.method); add("Source", a.src); add("Script type", a.script_type); add("Language", a.language); add("For", a.for);
    add("Semantic element", a.semantic); add("Custom element", a.custom_element); add("Dynamic class expression", a.dynamic_class); add("Depth", a.depth);
    if (a.data) add("Data attributes", Object.entries(a.data).map(([k, v]) => `${k}="${clipText(v, 40)}"`));
    if (a.attrs) add("Attributes", Object.entries(a.attrs).filter(([k]) => !k.startsWith("data-") && k !== "id" && k !== "class").map(([k, v]) => `${k}="${clipText(v, 40)}"`));
    if (a.handlers) add("Inline handlers", a.handlers.map((h) => `on${h.event}`));
  } else if (t === "CSS_SELECTOR") {
    add("Selector", a.text); add("Specificity (id, class, type)", a.specificity?.join(", ")); add("Pseudo-elements", a.pseudo_elements); add("Nested", a.nesting);
    if (a.parts) Object.entries(a.parts).forEach(([k, v]) => add(k.replace(/_/g, " "), v));
    if (a.invalid) add("Not understood", a.invalid);
  } else if (t === "CSS_RULE") {
    add("Selectors", a.selectors); add("Declarations", a.declaration_count); add("Cascade layer", a.layer); add("Source order", a.order); add("Nested", a.nested);
    if (a.conditions) add("Conditions", a.conditions.map((c) => `@${c.type} ${c.text}`));
    if (a.declarations) add("Properties", a.declarations.map((d) => `${d.p}: ${clipText(d.v, 40)}${d.i ? " !important" : ""}`));
  } else if (t.startsWith("CSS_")) {
    Object.entries(a).filter(([k]) => !["column", "end_column"].includes(k)).forEach(([k, v]) => add(k.replace(/_/g, " "), typeof v === "object" && !Array.isArray(v) ? clipText(v) : v));
  } else if (t === "SQL_COLUMN") {
    add("Type", a.type); add("Nullable", a.nullable === undefined ? "not stated" : a.nullable); add("Default", a.default); add("Primary key", a.primary_key); add("Unique", a.unique);
    add("Auto increment", a.auto_increment); add("Identity", a.identity); add("Serial", a.serial); add("Generated", a.generated); add("Values", a.enum_values); add("Position", a.position);
    add("Added by ALTER", a.via === "alter");
  } else if (t === "SQL_CONSTRAINT") {
    add("Kind", a.constraint_type); add("Name", a.constraint_name); add("Columns", a.columns); add("Expression", a.expression);
    if (a.ref_table) add("References", `${a.ref_schema ? `${a.ref_schema}.` : ""}${a.ref_table}${a.ref_columns ? ` (${a.ref_columns.join(", ")})` : ""}`);
    add("On delete", a.on_delete); add("On update", a.on_update); add("Declared inline", a.inline);
  } else if (t === "SQL_INDEX") {
    add("Table", a.table); add("Columns", a.columns); add("Expressions", a.expressions); add("Unique", a.unique); add("Method", a.method); add("Partial", a.where); add("Full text", a.fulltext);
  } else if (t === "SQL_TABLE" || t === "SQL_VIEW" || t === "SQL_MATERIALIZED_VIEW") {
    add("Schema", a.schema); add("Columns", a.column_names || a.output_columns || a.columns); add("Columns fully known", a.columns_known === false ? "no" : undefined); add("Engine", a.engine);
    add("Temporary", a.temporary); add("Depends on", a.depends_on); add("Materialized", a.materialized); add("Partitioned by", a.partition_by); add("Dialect", a.dialect);
  } else if (t === "SQL_FUNCTION" || t === "SQL_PROCEDURE" || t === "SQL_TRIGGER") {
    add("Language", a.language); add("Returns", a.returns); add("Security", a.security); add("Volatility", a.volatility); add("Timing", a.timing); add("For each", a.for_each);
    add("Table", a.table); add("Statements in body", a.body_statements); add("Body statements not understood", a.body_unparsed); add("Dynamic SQL in body", a.dynamic_sql);
    if (a.events) add("Events", a.events.map((e) => e.event)); if (a.params) add("Parameters", a.params.map((p) => `${p.name || ""} ${p.type || ""}`.trim()));
  } else if (t === "SQL_POLICY") {
    add("Table", a.table); add("Command", a.command); add("Permissive", a.permissive); add("Roles", a.roles); add("USING", a.using); add("WITH CHECK", a.with_check);
  } else if (t === "SQL_EMBEDDED_QUERY") {
    add("Called through", a.caller); add("Found because", a.context); add("Dialect", a.dialect); add("Dynamic", a.dynamic); add("Position", a.position);
    if (a.tables) add("Tables", a.tables.map((x) => `${x.name} (${x.role})`));
  } else if (t === "SQL_STATEMENT") {
    add("Kind", a.kind); add("Dialect", a.dialect); add("Transaction", a.tx_id != null ? `#${a.tx_id} ${a.tx_outcome}` : undefined); add("Reason", a.reason);
    if (a.tables) add("Tables", a.tables.map((x) => `${x.name} (${x.role})`)); if (a.actions) add("Actions", a.actions.map((x) => x.action));
  } else {
    Object.entries(a).filter(([, v]) => typeof v !== "object").forEach(([k, v]) => add(k.replace(/_/g, " "), v));
  }
  return out;
}

export function EntityAttributes({ entity }) {
  const rows = pairs(entity);
  return (
    <>
      {entity.signature && <p className="mt-2 break-all rounded bg-surface-2 p-2 font-mono text-xs text-muted">{entity.signature}</p>}
      {rows.length > 0
        ? <Rows>{rows.map(([label, value]) => <Row key={label} label={label}><span className="break-words font-mono text-xs">{clipText(value, 300)}</span></Row>)}</Rows>
        : <p className="mt-2 text-sm text-muted">No further facts were recorded for this entity.</p>}
      {entity.attributes_truncated && <p className="mt-2 text-xs text-warning">Only part of this entity&apos;s facts is shown.</p>}
    </>
  );
}

function EdgeList({ title, edges, base, other }) {
  if (!edges.length) return null;
  return (
    <div>
      <h4 className="text-xs font-medium text-muted">{title}</h4>
      <ul className="mt-1 space-y-1">
        {edges.map((e, i) => {
          const end = e[other];
          return (
            <li key={i} className="flex flex-wrap items-center gap-2 text-sm">
              <StatusPill status={e.resolution} />
              <Link className="break-all font-mono text-xs text-brand hover:underline" to={symbolLink(base, end)}>{end.type.toLowerCase()} {end.qualified_name.split("/").slice(-2).join("/")} · {end.file_path}:{end.start_line}</Link>
              {e.caveats.length > 0 && <span className="text-xs text-subtle">assumes {e.caveats.map((c) => c.replace(/_/g, " ")).join(", ")}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** Attributes, references made and received, and selector/element edges of one entity. */
export function EntityPanel({ symbolId, base }) {
  const detail = useEntity(symbolId);
  const [showRel, setShowRel] = useState(false);
  const rel = useEntityRelations(symbolId, showRel);
  return (
    <QueryState query={detail} rows={3}>
      {(env) => {
        const e = env.data;
        const out = Object.entries(e.outgoing_by_status), inc = Object.entries(e.incoming_by_status);
        return (
          <Card id={`entity-${e.symbol_id}`} title="Entity facts" action={<Button size="sm" onClick={() => setShowRel((v) => !v)} aria-expanded={showRel}>{showRel ? "Hide relations" : "Show relations"}</Button>}>
            <EntityAttributes entity={e} />
            <p className="mt-3 flex flex-wrap items-center gap-2 text-xs text-muted">
              <span>References made: {out.length ? out.map(([s, n]) => <StatusPill key={s} status={s} count={n} />) : "none"}</span>
              <span>Resolved to this entity: {inc.length ? inc.map(([s, n]) => <StatusPill key={s} status={s} count={n} />) : "none"}</span>
            </p>
            {showRel && (
              <div className="mt-3 space-y-3">
                <QueryState query={rel} rows={3}>
                  {(r) => (
                    <>
                      {r.data.outgoing.length > 0 && <div><h4 className="text-xs font-medium text-muted">References made by this entity</h4><EntityRefsTable refs={r.data.outgoing} base={base} /></div>}
                      {r.data.incoming.length > 0 && <div><h4 className="text-xs font-medium text-muted">References that resolved to this entity</h4><EntityRefsTable refs={r.data.incoming} base={base} showFile /></div>}
                      <EdgeList title="Selectors / rules that may style this entity" edges={r.data.edges_in} base={base} other="source" />
                      <EdgeList title="Elements this selector may style" edges={r.data.edges_out} base={base} other="target" />
                      {(r.data.outgoing_truncated || r.data.incoming_truncated) && <p className="text-xs text-warning">Only the first {nf.format(100)} are listed.</p>}
                      {!r.data.outgoing.length && !r.data.incoming.length && !r.data.edges_in.length && !r.data.edges_out.length && <p className="text-sm text-muted">No references or edges.</p>}
                    </>
                  )}
                </QueryState>
              </div>
            )}
          </Card>
        );
      }}
    </QueryState>
  );
}

// --------------------------------------------------------------------------------------------- coverage

/** Coverage of entity references by kind and status (summary.resolution.entity_references). */
export function EntityCoverageCard({ coverage }) {
  if (!coverage) return null;
  const kinds = Object.entries(coverage.by_kind).sort((a, b) => a[0].localeCompare(b[0]));
  const edges = Object.entries(coverage.edges_by_type);
  return (
    <Card id="entity-coverage" title="HTML, CSS, SQL and cross-language references">
      <div className="space-y-3">
        <p className="text-sm text-muted">
          References of markup, stylesheets, SQL and the code that points into them. Only exact and inferred results are links; ambiguous, external, unresolved and pending references are counted apart.
        </p>
        <p className="flex flex-wrap items-center gap-2 text-sm">
          {REF_ORDER.filter((s) => coverage.by_status[s]).map((s) => <StatusPill key={s} status={s} count={nf.format(coverage.by_status[s])} />)}
          {coverage.classified_fraction != null && <span className="text-xs text-muted">{Math.round(coverage.classified_fraction * 100)}% classified (resolved + external)</span>}
        </p>
        <div className="overflow-x-auto rounded-md border border-line">
          <table className="w-full text-sm" aria-label="References by kind">
            <thead className="bg-surface-2"><tr><th className={th}>Kind</th>{REF_ORDER.map((s) => <th key={s} className={`${th} text-right`}>{s.charAt(0) + s.slice(1).toLowerCase()}</th>)}</tr></thead>
            <tbody className="divide-y divide-line">
              {kinds.map(([k, by]) => (
                <tr key={k}><td className={`${td} text-xs`}>{kindLabel(k)}</td>{REF_ORDER.map((s) => <td key={s} className={`${td} text-right tabular-nums`}>{by[s] ? nf.format(by[s]) : "·"}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
        <Rows>
          <Row label="Selector → element edges">{edges.length ? edges.map(([t, n]) => `${nf.format(n)} ${t.toLowerCase()}`).join(" · ") : "None"}</Row>
          <Row label="Why references are not links">{Object.keys(coverage.reasons).length
            ? Object.entries(coverage.reasons).sort((a, b) => b[1] - a[1]).slice(0, 8).map(([r, n]) => `${r.replace(/_/g, " ")} ${nf.format(n)}`).join(" · ") : "—"}</Row>
        </Rows>
      </div>
    </Card>
  );
}
