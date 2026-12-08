import { Database, FileCode } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";

import { Card, Row, Rows } from "../../components/common/Card";
import { EmptyState, Notice } from "../../components/common/feedback";
import { useProject } from "../../components/layout/ProjectLayout";
import { ParseBadge } from "../../components/retrieval/Badges";
import { DirectoryNode } from "../../components/retrieval/FileTree";
import { Pager } from "../../components/retrieval/Pager";
import { QueryState } from "../../components/retrieval/QueryState";
import { EntityReferencesTab } from "../../components/retrieval/Entities";
import { ENTITY_LANGUAGES } from "../../utils/entities";
import { DependenciesPanel, StatusLegend } from "../../components/retrieval/Resolution";
import { RawCallsTable, RawImportsTable, RawNotice } from "../../components/retrieval/RefTables";
import { SourceViewer } from "../../components/retrieval/SourceViewer";
import { SymbolDetail } from "../../components/retrieval/SymbolDetail";
import { SymbolTree } from "../../components/retrieval/SymbolViews";
import { describeError } from "../../query/errors";
import { useFileCalls, useFileDetail, useFileImports, useFileSource, useFileSymbols, useScope } from "../../hooks/retrieval";
import { nf } from "../../utils/format";

const WINDOW = 300;
const TABS = [["source", "Source"], ["symbols", "Symbols"], ["calls", "Raw calls"], ["imports", "Imports"], ["dependencies", "Dependencies"], ["references", "Cross-language references"], ["info", "File info"]];

export default function KnowledgeBase() {
  const { project } = useProject();
  const { ready } = useScope();
  const [params, setParams] = useSearchParams();
  const path = params.get("path") || "";

  const update = (patch) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    Object.entries(patch).forEach(([k, v]) => (v === null || v === "" || v === undefined ? next.delete(k) : next.set(k, String(v))));
    return next;
  });

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Knowledge Base</h1>
        <p className="mt-1 max-w-2xl text-sm text-muted">
          Browse what PatchProof extracted from {project.repo.name}: files, symbols, imports and calls, how each reference was resolved, and source read from Git at the indexed commit.
        </p>
      </header>

      {!ready ? (
        <Notice tone="info" title="Nothing to browse yet">
          This repository has no finished index ({project.status?.state ?? "NOT_STARTED"}). The explorer becomes available when a scan completes.
        </Notice>
      ) : (
        <div className="grid gap-4 lg:grid-cols-[300px_minmax(0,1fr)]">
          <aside aria-label="Files" className="max-h-[70vh] overflow-auto rounded-lg border border-line bg-surface p-2 lg:sticky lg:top-4">
            <DirectoryNode path="" selected={path} onSelect={(p) => update({ path: p, tab: "source", symbol: null, line: null })} />
          </aside>
          <main className="min-w-0">
            {path
              ? <FilePanel key={path} path={path} params={params} update={update} base={`/projects/${project.id}`} />
              : <EmptyState icon={FileCode} title="Select a file">Choose a file from the tree to see its source, symbols, raw calls and imports.</EmptyState>}
          </main>
        </div>
      )}
    </div>
  );
}

function FilePanel({ path, params, update, base }) {
  const detail = useFileDetail(path);
  const hasRefs = ENTITY_LANGUAGES.includes(detail.data?.data.language);
  const tabs = TABS.filter(([k]) => k !== "references" || hasRefs);
  const tab = tabs.some(([k]) => k === params.get("tab")) ? params.get("tab") : "source";
  const symbolId = params.get("symbol") || "";
  const line = Number(params.get("line")) || null;

  return (
    <QueryState query={detail} rows={4}>
      {(env) => {
        const f = env.data;
        return (
          <div className="space-y-4">
            <div>
              <h2 className="break-all font-mono text-base font-medium">{f.path}</h2>
              <p className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted">
                <span>{f.language || "unknown language"}</span><ParseBadge status={f.parse.status} />
                <span>{f.line_count ?? "?"} lines</span><span>{nf.format(f.symbol_count)} symbols</span>
                <span>{nf.format(f.call_count)} raw calls</span><span>{nf.format(f.import_count)} imports</span>
              </p>
            </div>
            {!f.parse.complete && (
              <Notice tone="warning" title={f.parse.status === "PARTIAL" ? "This file was only partially parsed" : f.parse.status === "FAILED" ? "This file could not be parsed" : "This file has no extracted data"}>
                {f.parse.message || "No message was recorded."}{" "}
                {f.parse.status === "PARTIAL" && "Symbols and references that were recovered are shown, but the list may be incomplete."}
              </Notice>
            )}
            <div role="tablist" aria-label="File views" className="flex flex-wrap gap-1 border-b border-line">
              {tabs.map(([k, label]) => (
                <button key={k} role="tab" type="button" aria-selected={tab === k} onClick={() => update({ tab: k })}
                  className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === k ? "border-brand font-medium text-fg" : "border-transparent text-muted hover:text-fg"}`}>{label}</button>
              ))}
            </div>
            {tab === "source" && <SourceTab path={path} line={line} />}
            {tab === "symbols" && <SymbolsTab path={path} symbolId={symbolId} update={update} base={base} />}
            {tab === "calls" && <CallsTab path={path} base={base} />}
            {tab === "imports" && <ImportsTab path={path} base={base} />}
            {tab === "dependencies" && <DependenciesTab path={path} base={base} />}
            {tab === "references" && <EntityReferencesTab path={path} base={base} />}
            {tab === "info" && <InfoTab file={f} />}
          </div>
        );
      }}
    </QueryState>
  );
}

function SourceTab({ path, line }) {
  const [start, setStart] = useState(line ? Math.max(1, line - 5) : 1);
  const q = useFileSource(path, start, start + WINDOW - 1);
  if (q.isError) {
    const d = describeError(q.error);
    return <Notice tone="warning" title={d.title}>{d.message}</Notice>;
  }
  return (
    <QueryState query={q} rows={8}>
      {(env) => {
        const s = env.data;
        return (
          <div className="space-y-3">
            <SourceViewer slice={s} highlight={line ? [line, line] : undefined} />
            {s.total_lines > WINDOW && (
              <nav className="flex items-center justify-between text-sm" aria-label="Source pages">
                <button type="button" className="rounded border border-line-strong px-3 py-1.5 disabled:opacity-50" disabled={start <= 1} onClick={() => setStart(Math.max(1, start - WINDOW))}>Previous lines</button>
                <span className="text-muted tabular-nums">Lines {s.start_line}–{s.end_line} of {s.total_lines}</span>
                <button type="button" className="rounded border border-line-strong px-3 py-1.5 disabled:opacity-50" disabled={s.end_line >= s.total_lines} onClick={() => setStart(s.end_line + 1)}>Next lines</button>
              </nav>
            )}
          </div>
        );
      }}
    </QueryState>
  );
}

function SymbolsTab({ path, symbolId, update, base }) {
  const q = useFileSymbols(path);
  return (
    <div className="space-y-4">
      <QueryState query={q} isEmpty={(e) => e.data.returned === 0} empty={{ title: "No symbols were extracted from this file" }}>
        {(env) => (
          <>
            {env.data.truncated && <Notice tone="warning" title="Outline truncated">This file has more symbols than the outline limit.</Notice>}
            <div className="max-h-80 overflow-auto rounded-md border border-line bg-surface p-1">
              <SymbolTree nodes={env.data.tree || []} selectedId={symbolId} onSelect={(n) => update({ symbol: n.symbol_id })} />
            </div>
          </>
        )}
      </QueryState>
      {symbolId && <SymbolDetail symbolId={symbolId} projectBase={base} onSelectSymbol={(id) => update({ symbol: id })} />}
    </div>
  );
}

function CallsTab({ path, base }) {
  const [offset, setOffset] = useState(0);
  const q = useFileCalls(path, offset, 50);
  return (
    <div className="space-y-3"><RawNotice />
      <QueryState query={q} isEmpty={(e) => e.data.length === 0 && e.page?.offset === 0} empty={{ title: "No calls were extracted from this file" }}>
        {(env) => <><RawCallsTable calls={env.data} base={base} /><Pager page={env.page} onOffset={setOffset} busy={q.isFetching} /></>}
      </QueryState>
    </div>
  );
}

function ImportsTab({ path, base }) {
  const [offset, setOffset] = useState(0);
  const q = useFileImports(path, offset, 50);
  return (
    <div className="space-y-3"><RawNotice />
      <QueryState query={q} isEmpty={(e) => e.data.length === 0 && e.page?.offset === 0} empty={{ title: "No imports were extracted from this file" }}>
        {(env) => <><RawImportsTable imports={env.data} base={base} /><Pager page={env.page} onOffset={setOffset} busy={q.isFetching} /></>}
      </QueryState>
    </div>
  );
}

function DependenciesTab({ path, base }) {
  return (
    <div className="space-y-3">
      <p className="text-xs text-subtle">
        File-level dependencies come from imports that a resolver tied to a file in this repository. Imports of external packages,
        ambiguous and unresolved imports are listed apart and are not dependencies.
      </p>
      <StatusLegend />
      <DependenciesPanel path={path} base={base} />
    </div>
  );
}

function InfoTab({ file: f }) {
  return (
    <Card id="file-info" title="File information" icon={Database}>
      <Rows>
        <Row label="Path"><span className="font-mono text-xs">{f.path}</span></Row>
        <Row label="Language">{f.language || "—"}</Row>
        <Row label="Parse status"><ParseBadge status={f.parse.status} /></Row>
        <Row label="Size">{f.size_bytes != null ? `${nf.format(f.size_bytes)} bytes` : "—"}</Row>
        <Row label="Lines">{f.line_count ?? "—"}</Row>
        <Row label="Test file">{f.is_test ? "Yes" : "No"}</Row>
        <Row label="Module">{f.module_name || "—"}</Row>
        {f.package_name && <Row label="Package">{f.package_name}</Row>}
        <Row label="Encoding">{f.encoding || "—"}</Row>
        <Row label="Git blob"><span className="font-mono text-xs">{f.blob_sha || "—"}</span></Row>
        {f.exports.length > 0 && <Row label="Exports"><span className="font-mono text-xs">{f.exports.join(", ")}</span></Row>}
        {f.directives.length > 0 && <Row label="Directives"><span className="font-mono text-xs">{f.directives.join(", ")}</span></Row>}
        {f.module_docstring && <Row label="Module docstring"><span className="whitespace-pre-wrap text-xs">{f.module_docstring}</span></Row>}
        <Row label="Stored symbols / calls / imports">{f.symbol_count} / {f.call_count} / {f.import_count}</Row>
      </Rows>
    </Card>
  );
}
