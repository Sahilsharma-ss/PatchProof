import { ChevronRight, FolderTree, Network } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { Button } from "../../components/common/Button";
import { Notice } from "../../components/common/feedback";
import FolderStructure from "./FolderStructure";
import { SearchInput } from "../../components/common/SearchInput";
import GraphCanvas from "../../components/graph/GraphCanvas";
import { breadcrumbs, describeKinds, isCodeSymbol, KIND_LABELS, LEVEL_KINDS, neighbours } from "../../components/graph/graphModel";
import { useProject } from "../../components/layout/ProjectLayout";
import { QueryState } from "../../components/retrieval/QueryState";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";
import { useFileOutline, useGraph, useScope, useSymbolSearch } from "../../hooks/retrieval";

const LEVELS = [["folder", "Folders"], ["file", "Files"], ["symbol", "Functions"]];
const DIRECTIONS = [["both", "Both ways"], ["out", "Depends on"], ["in", "Used by"]];

/**
 * Dependency Graph page. Two views, switched at the top:
 *   dependencies  resolved dependencies at three levels (folders -> files -> functions); the default
 *   structure     the folder tree, expanded folder by folder, with the selected file's connections
 * All view state lives in the URL, so a view can be shared or reloaded.
 */
export default function DependencyGraph() {
  const { project } = useProject();
  const { ready } = useScope();
  const [params, setParams] = useSearchParams();
  const view = params.get("view") === "structure" ? "structure" : "dependencies";

  const setParam = (patch) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    Object.entries(patch).forEach(([k, v]) => (v === null || v === undefined || v === "" ? next.delete(k) : next.set(k, String(v))));
    return next;
  });

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Dependency Graph</h1>
          <p className="mt-1 max-w-2xl text-sm text-muted">
            How the code in {project.repo.name} depends on itself: imports, calls, inheritance and cross-language references the resolver could prove.
          </p>
        </div>
        <div role="tablist" aria-label="Graph view" className="inline-flex rounded-md border border-line-strong bg-surface p-0.5">
          <ViewTab active={view === "dependencies"} icon={Network} onClick={() => setParam({ view: null })}>Dependency graph</ViewTab>
          <ViewTab active={view === "structure"} icon={FolderTree} onClick={() => setParam({ view: "structure" })}>Folder structure</ViewTab>
        </div>
      </header>

      {!ready ? (
        <Notice tone="info" title="Nothing to draw yet">This repository has no finished index ({project.status?.state ?? "NOT_STARTED"}).</Notice>
      ) : view === "structure" ? (
        <FolderStructure rootLabel={project.repo.name} base={`/projects/${project.id}`}
          onOpenInGraph={(patch) => setParam({ view: null, level: null, focus: null, depth: null, dir: null, kinds: null, ...patch })} />
      ) : (
        <DependencyView params={params} setParam={setParam} base={`/projects/${project.id}`} />
      )}
    </div>
  );
}

function ViewTab({ active, icon: Icon, onClick, children }) {
  return (
    <button type="button" role="tab" aria-selected={active} onClick={onClick}
      className={`inline-flex h-8 items-center gap-1.5 rounded px-3 text-[13px] font-medium ${active ? "bg-fg text-bg" : "text-muted hover:text-fg"}`}>
      <Icon size={14} aria-hidden="true" />{children}
    </button>
  );
}

function DependencyView({ params, setParam, base }) {
  const level = LEVELS.some(([k]) => k === params.get("level")) ? params.get("level") : "folder";
  const focus = params.get("focus") || "";
  const depth = Number(params.get("depth")) || 1;
  const direction = DIRECTIONS.some(([k]) => k === params.get("dir")) ? params.get("dir") : "both";
  const allowed = LEVEL_KINDS[level];
  const kinds = (params.get("kinds") || "").split(",").filter((k) => allowed.includes(k));
  const activeKinds = kinds.length ? kinds : allowed;
  const showCounts = params.get("counts") === "1";
  const [selected, setSelected] = useState(null);

  const needsFocus = level === "symbol" && !focus;
  const request = useMemo(() => ({
    level, focus: focus || undefined,
    depth: level === "folder" ? undefined : depth,
    direction: level === "folder" ? undefined : direction,
    kinds: activeKinds.length === allowed.length ? undefined : activeKinds.join(","),
  }), [level, focus, depth, direction, activeKinds, allowed.length]);
  const graph = useGraph(request, !needsFocus);

  const go = (patch) => { setSelected(null); setParam(patch); };
  const toggleKind = (k) => {
    const next = activeKinds.includes(k) ? activeKinds.filter((x) => x !== k) : [...activeKinds, k];
    setParam({ kinds: next.length === allowed.length ? null : next.join(",") });
  };
  const open = (node) => {
    if (!node) return;
    if (node.kind === "folder") go({ level: "folder", focus: node.path });
    else if (node.kind === "file") go({ level: "file", focus: node.path });
    else if (node.kind === "symbol") go({ level: "symbol", focus: node.id });
  };

  return (
    <div className="space-y-3">
      <section aria-label="Graph controls" className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-lg border border-line bg-surface p-3 text-sm">
        <div role="radiogroup" aria-label="Level" className="inline-flex rounded-md border border-line-strong p-0.5">
          {LEVELS.map(([k, label]) => (
            <button key={k} type="button" role="radio" aria-checked={level === k}
              onClick={() => go({ level: k === "folder" ? null : k, focus: null, kinds: null })}
              className={`h-7 rounded px-3 text-[13px] ${level === k ? "bg-surface-2 font-medium text-fg" : "text-muted hover:text-fg"}`}>{label}</button>
          ))}
        </div>
        {level !== "folder" && (
          <>
            <label className="inline-flex items-center gap-2">
              <span className="text-muted">Depth</span>
              <select aria-label="Depth" value={depth} onChange={(e) => setParam({ depth: e.target.value === "1" ? null : e.target.value })}
                className="h-8 rounded-md border border-line-strong bg-surface px-2" disabled={!focus}>
                {[1, 2, 3].map((d) => <option key={d} value={d}>{d}</option>)}
              </select>
            </label>
            <label className="inline-flex items-center gap-2">
              <span className="text-muted">Direction</span>
              <select aria-label="Direction" value={direction} onChange={(e) => setParam({ dir: e.target.value === "both" ? null : e.target.value })}
                className="h-8 rounded-md border border-line-strong bg-surface px-2" disabled={!focus}>
                {DIRECTIONS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
              </select>
            </label>
          </>
        )}
        <fieldset className="inline-flex flex-wrap items-center gap-3">
          <legend className="sr-only">Relationships</legend>
          {allowed.map((k) => (
            <label key={k} className="inline-flex items-center gap-1.5">
              <input type="checkbox" checked={activeKinds.includes(k)} onChange={() => toggleKind(k)}
                disabled={activeKinds.length === 1 && activeKinds.includes(k)} />
              {KIND_LABELS[k]}
            </label>
          ))}
        </fieldset>
        <label className="inline-flex items-center gap-1.5" title="Show how many references go to libraries, and how many could not be linked">
          <input type="checkbox" checked={showCounts} onChange={() => setParam({ counts: showCounts ? null : "1" })} />
          External &amp; unresolved counts
        </label>
      </section>

      <Location level={level} focus={focus} graph={graph} go={go} />

      {needsFocus ? (
        <SymbolPicker onPick={(id) => go({ level: "symbol", focus: id })} />
      ) : (
        <QueryState query={graph} rows={6} isEmpty={(env) => env.data.nodes.length === 0} empty={{ title: "Nothing to show", children: "This view has no source files." }}>
          {(env) => (
            <>
              {env.data.truncated && (
                <Notice tone="warning" title={`Showing ${env.data.nodes.length} of ${env.data.total_nodes} nodes`}>
                  The nearest nodes are shown first. Pick a file or lower the depth to see the rest.
                </Notice>
              )}
              {env.data.edges.length === 0 && <NoLinks level={level} />}
              <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_320px]">
                <div className="min-w-0 space-y-2">
                  <GraphCanvas result={env.data} viewKey={JSON.stringify(request)} selected={selected} showCounts={showCounts}
                    onSelect={setSelected} onOpen={(id) => open(env.data.nodes.find((n) => n.id === id))} />
                  <Legend />
                </div>
                <Details result={env.data} id={selected} base={base} onSelect={setSelected} onOpen={open}
                  onFocusSymbol={(id) => go({ level: "symbol", focus: id })} />
              </div>
            </>
          )}
        </QueryState>
      )}
    </div>
  );
}

function Location({ level, focus, graph, go }) {
  if (level === "folder") {
    const crumbs = breadcrumbs(focus);
    return (
      <nav aria-label="Folder path" className="flex flex-wrap items-center gap-1 text-sm">
        {crumbs.map((c, i) => (
          <span key={c.path} className="inline-flex items-center gap-1">
            {i > 0 && <ChevronRight size={14} className="text-subtle" aria-hidden="true" />}
            {i === crumbs.length - 1 ? <span className="font-medium">{c.label}</span>
              : <button type="button" className="text-brand hover:underline" onClick={() => go({ focus: c.path || null })}>{c.label}</button>}
          </span>
        ))}
      </nav>
    );
  }
  const focusNode = graph.data?.data.nodes.find((n) => n.focus);
  return (
    <p className="text-sm text-muted">
      {focus ? <>Centred on <span className="font-mono text-fg">{focusNode?.qualified_name || focusNode?.path || focus}</span>{" "}
        <button type="button" className="ml-1 text-brand hover:underline" onClick={() => go({ focus: null })}>{level === "file" ? "Show all files" : "Pick another function"}</button></>
        : level === "file" ? "All source files. Double-click a file to centre the graph on it." : null}
    </p>
  );
}

function NoLinks({ level }) {
  return (
    <Notice tone="neutral" title="No resolved links between these nodes">
      {level === "folder"
        ? "Nothing in one of these folders imports, calls or references code in another. A frontend that talks to a backend over HTTP (fetch or axios to an API URL) is not linked yet."
        : "None of the selected relationship kinds connects these nodes. Try turning on more relationship kinds."}
    </Notice>
  );
}

function Legend() {
  return (
    <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted">
      <span><span className="font-mono">A → B</span> means A depends on B</span>
      <span className="inline-flex items-center gap-1.5"><svg width="28" height="6" aria-hidden="true"><line x1="0" y1="3" x2="28" y2="3" stroke="var(--c-brand)" strokeWidth="2" /></svg>exact</span>
      <span className="inline-flex items-center gap-1.5"><svg width="28" height="6" aria-hidden="true"><line x1="0" y1="3" x2="28" y2="3" stroke="var(--c-muted)" strokeWidth="2" strokeDasharray="6 4" /></svg>inferred (likely, not proven)</span>
      <span>Numbers on arrows count the references behind them. Click a node for details, double-click to open it.</span>
    </p>
  );
}

function SymbolPicker({ onPick }) {
  const [text, setText] = useState("");
  const q = useDebouncedValue(text.trim(), 300);
  const results = useSymbolSearch({ q, mode: "auto", limit: 20 }, q.length > 0);
  const rows = (results.data?.data || []).filter((s) => isCodeSymbol(s.type));
  return (
    <section aria-label="Choose a function" className="rounded-lg border border-line bg-surface p-4">
      <p className="mb-2 text-sm text-muted">The function graph is centred on one function, method or class. Search for one, or pick it from a file&apos;s details in the Files view.</p>
      <SearchInput value={text} onChange={setText} label="Function name" placeholder="Search functions and classes…" />
      {q && (
        <ul className="mt-2 divide-y divide-line" aria-label="Matching functions">
          {rows.length === 0 && !results.isPending && <li className="py-2 text-sm text-subtle">No function or class matches.</li>}
          {rows.map((s) => (
            <li key={s.symbol_id}>
              <button type="button" className="flex w-full items-baseline justify-between gap-3 py-2 text-left text-sm hover:text-brand" onClick={() => onPick(s.symbol_id)}>
                <span className="font-mono">{s.qualified_name}</span>
                <span className="truncate text-xs text-subtle">{s.type.toLowerCase()} · {s.file_path}:{s.start_line}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// ------------------------------------------------------------------------------------------ details panel

function Details({ result, id, base, onSelect, onOpen, onFocusSymbol }) {
  const node = result.nodes.find((n) => n.id === id);
  if (!node) {
    return (
      <aside aria-label="Details" className="rounded-lg border border-dashed border-line-strong p-4 text-sm text-muted">
        Click a node to see what it depends on and what uses it.
      </aside>
    );
  }
  const { dependsOn, usedBy } = neighbours(result, node.id);
  const kb = (path, tab) => `${base}/knowledge-base?${new URLSearchParams({ path, ...(tab ? { tab } : {}) })}`;
  return (
    <aside aria-label="Details" className="space-y-4 rounded-lg border border-line bg-surface p-4 text-sm">
      <div>
        <div className="text-xs uppercase tracking-wide text-subtle">{node.kind === "symbol" ? node.symbol_type?.toLowerCase() : node.kind}</div>
        <div className="break-all font-mono font-medium">{node.qualified_name || node.path || "Repository"}</div>
        {node.kind === "symbol" && <div className="break-all text-xs text-muted">{node.path}{node.start_line ? `:${node.start_line}` : ""}</div>}
      </div>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
        {node.language && <><dt className="text-muted">Language</dt><dd>{node.language}</dd></>}
        {node.file_count != null && <><dt className="text-muted">Files</dt><dd>{node.file_count}</dd></>}
        {node.code_symbols != null && <><dt className="text-muted">Functions &amp; classes</dt><dd>{node.code_symbols}</dd></>}
        <dt className="text-muted">Library references</dt><dd>{node.external_refs}</dd>
        <dt className="text-muted">Unresolved references</dt><dd>{node.unresolved_refs}</dd>
        {(node.outside_in > 0 || node.outside_out > 0) && <><dt className="text-muted">Links from / to outside</dt><dd>{node.outside_in} / {node.outside_out}</dd></>}
      </dl>

      <div className="flex flex-wrap gap-2">
        {node.kind === "folder" && <Button size="sm" onClick={() => onOpen(node)}>Open folder</Button>}
        {node.kind === "file" && !node.focus && <Button size="sm" onClick={() => onOpen(node)}>Centre on this file</Button>}
        {node.kind === "symbol" && !node.focus && <Button size="sm" onClick={() => onOpen(node)}>Centre on this</Button>}
        {(node.kind === "file" || node.kind === "module") && <Link className="inline-flex h-8 items-center text-[13px] text-brand hover:underline" to={kb(node.path)}>Open source</Link>}
        {node.kind === "symbol" && <Link className="inline-flex h-8 items-center text-[13px] text-brand hover:underline" to={`${base}/symbols?symbol=${encodeURIComponent(node.id)}`}>Open in Symbols</Link>}
      </div>

      <Neighbours title="Depends on" rows={dependsOn} onSelect={onSelect} />
      <Neighbours title="Used by" rows={usedBy} onSelect={onSelect} />
      {node.kind === "file" && <FileFunctions path={node.path} onFocusSymbol={onFocusSymbol} />}
    </aside>
  );
}

function Neighbours({ title, rows, onSelect }) {
  return (
    <section aria-label={title}>
      <h3 className="text-xs font-medium uppercase tracking-wide text-subtle">{title} ({rows.length})</h3>
      {rows.length === 0 ? <p className="mt-1 text-xs text-subtle">Nothing in this view.</p> : (
        <ul className="mt-1 space-y-1">
          {rows.map(({ node, edge }) => (
            <li key={node.id}>
              <button type="button" onClick={() => onSelect(node.id)} className="w-full text-left hover:text-brand">
                <span className="block truncate font-mono text-xs">{node.label}</span>
                <span className="block text-[11px] text-subtle">{describeKinds(edge.kinds)}{edge.confidence === "INFERRED" ? " · inferred" : ""}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function FileFunctions({ path, onFocusSymbol }) {
  const outline = useFileOutline(path);
  const symbols = (outline.data?.data.symbols || []).filter((s) => isCodeSymbol(s.type));
  return (
    <section aria-label="Functions in this file">
      <h3 className="text-xs font-medium uppercase tracking-wide text-subtle">Functions &amp; classes</h3>
      {outline.isPending ? <p className="mt-1 text-xs text-subtle">Loading…</p>
        : symbols.length === 0 ? <p className="mt-1 text-xs text-subtle">None declared.</p> : (
          <ul className="mt-1 max-h-48 space-y-0.5 overflow-auto">
            {symbols.map((s) => (
              <li key={s.symbol_id}>
                <button type="button" className="w-full truncate text-left font-mono text-xs hover:text-brand" title="Show its call graph"
                  onClick={() => onFocusSymbol(s.symbol_id)}>{s.qualified_name}</button>
              </li>
            ))}
          </ul>
        )}
    </section>
  );
}
