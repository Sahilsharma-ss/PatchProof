import { Link } from "react-router-dom";
import { useState } from "react";

import { useCallSites, useSymbol, useSymbolCalls, useSymbolSource, useSymbolsByName } from "../../hooks/retrieval";
import { describeError } from "../../query/errors";
import { Button } from "../common/Button";
import { Card, Row, Rows } from "../common/Card";
import { Notice } from "../common/feedback";
import { ParseBadge } from "./Badges";
import { Pager } from "./Pager";
import { QueryState } from "./QueryState";
import { isEntityType } from "../../utils/entities";
import { EntityPanel } from "./Entities";
import { CalleesPanel, CallersPanel, HierarchyPanel, OnDemandCard, PossibleCallersPanel, StatusLegend } from "./Resolution";
import { RawCallsTable, RawNotice } from "./RefTables";
import { SourceViewer } from "./SourceViewer";
import { TypeBadge } from "./SymbolViews";

const META_LABELS = [
  ["tags", "Tags"], ["modifiers", "Modifiers"], ["decorators", "Decorators"], ["base_classes", "Extends"],
  ["interfaces", "Implements"], ["type_parameters", "Type parameters"], ["raises", "Raises"],
  ["handled_exceptions", "Handles"], ["exported_as", "Exported as"], ["accessed_attributes", "Accessed attributes"],
];

/** Everything the backend knows about one symbol, plus on-demand source, raw calls and name-only call sites. */
export function SymbolDetail({ symbolId, projectBase, onSelectSymbol }) {
  const q = useSymbol(symbolId);
  return (
    <QueryState query={q} rows={5}>
      {(env) => <Loaded symbol={env.data} projectBase={projectBase} onSelectSymbol={onSelectSymbol} />}
    </QueryState>
  );
}

function fileLink(base, path, extra = {}) {
  const p = new URLSearchParams({ path, ...extra });
  return `${base}/knowledge-base?${p}`;
}

function Loaded({ symbol: s, projectBase, onSelectSymbol }) {
  const [showSource, setShowSource] = useState(false);
  const [ctx, setCtx] = useState(0);
  const [showCalls, setShowCalls] = useState(false);
  const [callsOffset, setCallsOffset] = useState(0);
  const [showSites, setShowSites] = useState(false);
  const [sitesOffset, setSitesOffset] = useState(0);

  const byName = useSymbolsByName(s.file_path, s.qualified_name);
  const source = useSymbolSource(s.symbol_id, ctx, showSource);
  const calls = useSymbolCalls(s.symbol_id, callsOffset, 25, showCalls);
  const sites = useCallSites(s.name, sitesOffset, 20, showSites);
  const ambiguous = byName.data?.data.ambiguous ? byName.data.data.matches : null;
  const meta = Object.fromEntries(META_LABELS.map(([k]) => [k, s.metadata[k] || []]));
  const srcErr = source.isError ? describeError(source.error) : null;

  return (
    <div className="space-y-4">
      <Card id={`sym-${s.symbol_id}`} title={s.name} action={<TypeBadge type={s.type} />}>
        <p className="break-all font-mono text-xs text-muted">{s.qualified_name}</p>
        {s.parse.status !== "PARSED" && (
          <div className="mt-3"><Notice tone="warning" title="Extracted from a file that was not fully parsed">
            <ParseBadge status={s.parse.status} /> {s.parse.message} This symbol&apos;s details may be incomplete or wrong.
          </Notice></div>
        )}
        <Rows>
          <Row label="Location">
            <Link className="font-mono text-brand hover:underline" to={fileLink(projectBase, s.file_path, { tab: "source", line: s.start_line ?? "" })}>
              {s.file_path}{s.start_line ? `:${s.decorated_start_line || s.start_line}–${s.end_line}` : ""}
            </Link>
          </Row>
          <Row label="Language">{s.language || "—"}</Row>
          <Row label="Visibility">{s.visibility || "—"}{s.is_test && " · test code"}</Row>
          {s.signature && <Row label="Signature"><code className="break-all text-[13px]">{s.signature}</code></Row>}
          <Row label="Return type">{s.return_type || "—"}</Row>
          <Row label="Complexity">{s.complexity ?? "—"}</Row>
          <Row label="Raw calls made inside">{s.raw_call_count}</Row>
        </Rows>
        {s.docstring && <pre className="mt-3 max-h-40 overflow-auto whitespace-pre-wrap rounded-md bg-surface-2 p-3 text-xs text-muted">{s.docstring}</pre>}
      </Card>

      {isEntityType(s.type) && <EntityPanel symbolId={s.symbol_id} base={projectBase} />}

      {ambiguous && (
        <Notice tone="warning" title={`${ambiguous.length} definitions share this name in this file`}>
          <ul className="mt-1 space-y-0.5">
            {ambiguous.map((m) => (
              <li key={m.symbol_id}>
                {m.symbol_id === s.symbol_id
                  ? <span className="font-medium">#{m.definition_index} lines {m.start_line}–{m.end_line} (shown)</span>
                  : <button type="button" className="text-brand underline" onClick={() => onSelectSymbol(m.symbol_id)}>#{m.definition_index} lines {m.start_line}–{m.end_line}</button>}
                {m.signature && <span className="ml-2 font-mono text-xs text-muted">{m.signature}</span>}
              </li>
            ))}
          </ul>
        </Notice>
      )}

      {s.parameters.length > 0 && (
        <Card id={`params-${s.symbol_id}`} title="Parameters">
          <div className="overflow-x-auto"><table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th className="py-1 pr-3">#</th><th className="pr-3">Name</th><th className="pr-3">Type</th><th className="pr-3">Default</th><th>Kind</th></tr></thead>
            <tbody className="divide-y divide-line">{s.parameters.map((p) => (
              <tr key={p.position}><td className="py-1.5 pr-3 tabular-nums">{p.position}</td><td className="pr-3 font-mono">{p.name}</td><td className="pr-3 font-mono text-xs">{p.type || "—"}</td><td className="pr-3 font-mono text-xs">{p.default ?? "—"}</td><td className="text-xs">{p.kind || "—"}{p.is_optional && " · optional"}</td></tr>
            ))}</tbody></table></div>
        </Card>
      )}

      {(s.parent || s.children?.length > 0) && (
        <Card id={`rel-${s.symbol_id}`} title="Parent and children">
          {s.parent && <p className="text-sm">Parent: <button type="button" className="font-mono text-brand hover:underline" onClick={() => onSelectSymbol(s.parent.symbol_id)}>{s.parent.qualified_name}</button> <span className="text-xs text-subtle">({s.parent.type.toLowerCase()})</span></p>}
          {s.children?.length > 0 && (
            <ul className="mt-2 space-y-0.5 text-sm">
              {s.children.map((c) => (
                <li key={c.symbol_id}><button type="button" className="font-mono text-brand hover:underline" onClick={() => onSelectSymbol(c.symbol_id)}>{c.name}</button> <span className="text-xs text-subtle">{c.type.toLowerCase()} · L{c.start_line}</span></li>
              ))}
            </ul>
          )}
          {s.children_truncated && <p className="mt-2 text-xs text-warning">Only the first children are listed.</p>}
        </Card>
      )}

      {META_LABELS.some(([k]) => meta[k].length) && (
        <Card id={`meta-${s.symbol_id}`} title="Language-specific details">
          <Rows>{META_LABELS.filter(([k]) => meta[k].length).map(([k, label]) => (
            <Row key={k} label={label}><span className="font-mono text-xs">{meta[k].join(", ")}</span></Row>
          ))}</Rows>
        </Card>
      )}

      <Card id={`src-${s.symbol_id}`} title="Source" action={
        <span className="flex items-center gap-2">
          {showSource && (
            <label className="text-xs text-muted">Context lines{" "}
              <select aria-label="Context lines" value={ctx} onChange={(e) => setCtx(Number(e.target.value))} className="rounded border border-line-strong bg-surface px-1.5 py-1 text-xs">
                {[0, 3, 10, 25].map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </label>
          )}
          <Button size="sm" onClick={() => setShowSource((v) => !v)}>{showSource ? "Hide source" : "Show source"}</Button>
        </span>}>
        {!showSource && <p className="text-sm text-muted">Read from Git at the indexed commit when requested.</p>}
        {showSource && source.isPending && <p className="text-sm text-muted" aria-busy="true">Loading source…</p>}
        {srcErr && <Notice tone="warning" title={srcErr.title}>{srcErr.message}</Notice>}
        {source.data && <SourceViewer slice={source.data.data} highlight={[source.data.data.symbol_start_line, source.data.data.symbol_end_line]} />}
      </Card>

      <StatusLegend />

      <OnDemandCard id={`callers-${s.symbol_id}`} title="Callers (verified)" openLabel="Show callers"
        hint="Calls that a resolver tied to this exact symbol, with stored evidence. Name matches are not included.">
        <CallersPanel symbolId={s.symbol_id} base={projectBase} />
      </OnDemandCard>

      <OnDemandCard id={`possible-${s.symbol_id}`} title="Possible callers (ambiguous, not verified)" openLabel="Show possible callers"
        hint="Calls that could reach this symbol among several candidates. They are not counted as callers.">
        <PossibleCallersPanel symbolId={s.symbol_id} base={projectBase} />
      </OnDemandCard>

      <OnDemandCard id={`callees-${s.symbol_id}`} title="Callees" openLabel="Show callees"
        hint="What this symbol calls: resolved, external, ambiguous, unresolved and pending calls, kept apart.">
        <CalleesPanel symbolId={s.symbol_id} base={projectBase} />
      </OnDemandCard>

      <OnDemandCard id={`hierarchy-${s.symbol_id}`} title="Class hierarchy and overrides" openLabel="Show hierarchy"
        hint="Base classes, subclasses and method overrides found by the resolver.">
        <HierarchyPanel symbolId={s.symbol_id} base={projectBase} />
      </OnDemandCard>

      <Card id={`calls-${s.symbol_id}`} title="Raw calls made inside this symbol" action={<Button size="sm" onClick={() => setShowCalls((v) => !v)}>{showCalls ? "Hide" : `Show (${s.raw_call_count})`}</Button>}>
        {showCalls ? (
          <div className="space-y-3"><RawNotice />
            <QueryState query={calls} isEmpty={(e) => e.data.length === 0} empty={{ title: "No calls inside this symbol" }}>
              {(env) => <><RawCallsTable calls={env.data} base={projectBase} /><Pager page={env.page} onOffset={setCallsOffset} busy={calls.isFetching} /></>}
            </QueryState></div>
        ) : <p className="text-sm text-muted">Calls as written in the source. Not resolved to other symbols.</p>}
      </Card>

      <Card id={`sites-${s.symbol_id}`} title={`Call sites that use the name “${s.name}”`} action={<Button size="sm" onClick={() => setShowSites((v) => !v)}>{showSites ? "Hide" : "Search"}</Button>}>
        <Notice tone="warning" title="Name match only">
          These are places where a call uses the same text. They are <strong>not</strong> verified callers of this symbol: other functions
          can share the name. Verified callers are listed under &quot;Callers&quot; above, and only for calls a resolver proved.
        </Notice>
        {showSites && (
          <div className="mt-3 space-y-3">
            <QueryState query={sites} isEmpty={(e) => e.data.sites.length === 0} empty={{ title: "No call sites use this name" }}>
              {(env) => <><RawCallsTable calls={env.data.sites} showFile base={projectBase} fileLink={(path, line) => fileLink(projectBase, path, { tab: "source", line: line ?? "" })} />
                <Pager page={env.page} onOffset={setSitesOffset} busy={sites.isFetching} /></>}
            </QueryState>
          </div>
        )}
      </Card>
    </div>
  );
}
