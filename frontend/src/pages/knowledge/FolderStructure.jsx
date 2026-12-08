import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { Button } from "../../components/common/Button";
import { ErrorState } from "../../components/common/feedback";
import { describeKinds, isCodeSymbol } from "../../components/graph/graphModel";
import StructureCanvas from "../../components/graph/StructureCanvas";
import { connectionEdges, libraryPackages, ROOT_PATH, summarizeFile, visibleEntries, withoutBranch } from "../../components/graph/structureModel";
import { describeError } from "../../query/errors";
import { useDirectories, useFileDependencies, useFileDetail, useFileOutline, useGraph, useSummary } from "../../hooks/retrieval";

const ancestors = (path) => {
  const parts = path.split("/");
  return [ROOT_PATH, ...parts.slice(0, -1).map((_, i) => parts.slice(0, i + 1).join("/"))];
};

/**
 * Folder structure view: starts with the repository as one node; clicking expands it into its folders, folders into
 * their files. Selecting a file draws its connections and shows a summary built from the index.
 */
export default function FolderStructure({ rootLabel, base, onOpenInGraph }) {
  const [expanded, setExpanded] = useState(() => new Set());
  const [selected, setSelected] = useState(null);           // { id, kind, path }
  const summary = useSummary();

  const paths = useMemo(() => [...expanded].sort(), [expanded]);
  const levels = useDirectories(paths);
  const failed = levels.find((q) => q.isError);
  const listings = useMemo(() => {
    const m = new Map();
    paths.forEach((p, i) => {
      const env = levels[i]?.data;
      if (env) m.set(p, { directories: env.data.directories, files: env.data.files, has_more: !!env.page?.has_more });
    });
    return m;
  }, [paths, levels]);

  const entries = useMemo(() => visibleEntries({
    rootLabel, rootFileCount: summary.data?.data.counts?.files_total, listings, expanded,
  }), [rootLabel, summary.data, listings, expanded]);
  const visible = useMemo(() => new Map(entries.map((e) => [e.id, e])), [entries]);

  const fileSelected = selected?.kind === "file" ? selected.path : null;
  const graph = useGraph({ level: "file", focus: fileSelected || undefined, depth: 1 }, !!fileSelected);
  const graphEdges = graph.data?.data.edges;
  const links = useMemo(() => connectionEdges(fileSelected, graphEdges || [], visible), [fileSelected, graphEdges, visible]);

  const toggle = (path) => setExpanded((prev) => (prev.has(path) ? withoutBranch(prev, path) : new Set([...prev, path])));
  const reveal = (path) => {
    setExpanded((prev) => new Set([...prev, ...ancestors(path)]));
    setSelected({ id: path, kind: "file", path });
  };
  const onClickNode = (entry) => {
    if (entry.kind === "root" || entry.kind === "folder") {
      toggle(entry.path);
      setSelected({ id: entry.id, kind: entry.kind, path: entry.path });
    } else if (entry.kind === "file") {
      setSelected((cur) => (cur?.id === entry.id ? null : { id: entry.id, kind: "file", path: entry.path }));
    }
  };

  if (failed) {
    const d = describeError(failed.error);
    return <ErrorState title={d.title} message={d.message} onRetry={() => failed.refetch()} />;
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <p className="text-muted">
          {expanded.size === 0 ? `Click ${rootLabel} to open it. ` : ""}Click a folder to expand or collapse it; click a file to see its connections; double-click a file to open it in the dependency graph.
        </p>
        <div className="flex gap-2">
          <Button size="sm" variant="secondary" disabled={expanded.size === 0} onClick={() => { setExpanded(new Set()); setSelected(null); }}>Collapse all</Button>
        </div>
      </div>
      <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-2">
          <StructureCanvas entries={entries} rootOpen={expanded.has(ROOT_PATH)} selected={selected?.id ?? null} links={links}
            viewKey={entries.map((e) => e.id).join("|")} onClickNode={onClickNode}
            onOpenFile={(path) => onOpenInGraph({ level: "file", focus: path })} />
          <StructureLegend />
        </div>
        <StructureDetails selected={selected} rootLabel={rootLabel} entry={selected ? visible.get(selected.id) : null}
          totalFiles={summary.data?.data.counts?.files_total} graph={graph.data?.data} base={base}
          expanded={selected ? expanded.has(selected.path) : false} onToggle={toggle} onReveal={reveal} onOpenInGraph={onOpenInGraph} />
      </div>
    </div>
  );
}

function StructureLegend() {
  const line = (stroke, dash) => <svg width="28" height="6" aria-hidden="true"><line x1="0" y1="3" x2="28" y2="3" stroke={stroke} strokeWidth="2" strokeDasharray={dash} /></svg>;
  return (
    <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted">
      <span className="inline-flex items-center gap-1.5">{line("var(--c-line-strong)")}contains</span>
      <span className="inline-flex items-center gap-1.5">{line("var(--c-brand)")}selected file depends on</span>
      <span className="inline-flex items-center gap-1.5">{line("var(--c-warning)")}uses the selected file</span>
      <span className="inline-flex items-center gap-1.5">{line("var(--c-muted)", "6 4")}dashed: inferred</span>
      <span>An arrow to a closed folder stands for the files inside it.</span>
    </p>
  );
}

function StructureDetails({ selected, rootLabel, entry, totalFiles, graph, base, expanded, onToggle, onReveal, onOpenInGraph }) {
  if (!selected) {
    return <aside aria-label="Details" className="rounded-lg border border-dashed border-line-strong p-4 text-sm text-muted">Select a folder or file to see what it contains and how it connects.</aside>;
  }
  if (selected.kind === "root" || selected.kind === "folder") {
    const isRoot = selected.kind === "root";
    return (
      <aside aria-label="Details" className="space-y-3 rounded-lg border border-line bg-surface p-4 text-sm">
        <div>
          <div className="text-xs uppercase tracking-wide text-subtle">{isRoot ? "repository" : "folder"}</div>
          <div className="break-all font-mono font-medium">{isRoot ? rootLabel : selected.path}</div>
        </div>
        <p className="text-muted">{(isRoot ? totalFiles : entry?.file_count) ?? "?"} files{isRoot ? " indexed" : " inside, at any depth"}.</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => onToggle(selected.path)}>{expanded ? "Collapse" : "Expand"}</Button>
          <Button size="sm" variant="ghost" onClick={() => onOpenInGraph({ level: null, focus: selected.path || null })}>Open in dependency graph</Button>
        </div>
      </aside>
    );
  }
  return <FileDetails path={selected.path} graph={graph} base={base} onReveal={onReveal} onOpenInGraph={onOpenInGraph} />;
}

function FileDetails({ path, graph, base, onReveal, onOpenInGraph }) {
  const detail = useFileDetail(path);
  const deps = useFileDependencies(path);
  const outline = useFileOutline(path);
  const edges = graph?.focus === path ? graph.edges : [];
  const dependsOn = edges.filter((e) => e.source === path);
  const usedBy = edges.filter((e) => e.target === path);
  const external = deps.data?.data.external || [];
  const packages = libraryPackages(external);
  const symbols = (outline.data?.data.symbols || []).filter((s) => isCodeSymbol(s.type));
  const text = summarizeFile({ detail: detail.data?.data, external, dependsOn: dependsOn.length, usedBy: usedBy.length,
    codeSymbols: outline.data ? symbols.length : null });
  const kb = `${base}/knowledge-base?${new URLSearchParams({ path })}`;

  return (
    <aside aria-label="Details" className="space-y-4 rounded-lg border border-line bg-surface p-4 text-sm">
      <div>
        <div className="text-xs uppercase tracking-wide text-subtle">file</div>
        <div className="break-all font-mono font-medium">{path}</div>
      </div>
      <section aria-label="Summary">
        <h3 className="text-xs font-medium uppercase tracking-wide text-subtle">Summary</h3>
        <p className="mt-1 text-fg/90">{text ?? "Loading…"}</p>
        <p className="mt-1 text-[11px] text-subtle">Built from the index (what the parser and resolver found), not written by AI.</p>
      </section>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => onOpenInGraph({ level: "file", focus: path })}>Open in dependency graph</Button>
        <Link className="inline-flex h-8 items-center text-[13px] text-brand hover:underline" to={kb}>Open source</Link>
      </div>
      <FileList title="Imports & uses (in this repository)" rows={dependsOn.map((e) => ({ path: e.target, edge: e }))} onReveal={onReveal} />
      <FileList title="Used by" rows={usedBy.map((e) => ({ path: e.source, edge: e }))} onReveal={onReveal} />
      <section aria-label="Libraries">
        <h3 className="text-xs font-medium uppercase tracking-wide text-subtle">Libraries ({packages.length})</h3>
        {packages.length === 0 ? <p className="mt-1 text-xs text-subtle">None.</p> : (
          <ul className="mt-1 flex flex-wrap gap-1">
            {packages.map((p) => (
              <li key={p} className="rounded bg-neutral-soft px-1.5 py-0.5 font-mono text-[11px] text-neutral"
                title={external.filter((x) => x.module === p || x.module.startsWith(p)).map((x) => x.module).join(", ")}>{p}</li>
            ))}
          </ul>
        )}
      </section>
      <section aria-label="Declares">
        <h3 className="text-xs font-medium uppercase tracking-wide text-subtle">Declares ({symbols.length})</h3>
        {symbols.length === 0 ? <p className="mt-1 text-xs text-subtle">{outline.isPending ? "Loading…" : "No functions or classes."}</p> : (
          <ul className="mt-1 max-h-40 space-y-0.5 overflow-auto">
            {symbols.map((s) => (
              <li key={s.symbol_id}>
                <button type="button" className="w-full truncate text-left font-mono text-xs hover:text-brand" title="Open its call graph"
                  onClick={() => onOpenInGraph({ level: "symbol", focus: s.symbol_id })}>{s.qualified_name}</button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </aside>
  );
}

function FileList({ title, rows, onReveal }) {
  return (
    <section aria-label={title}>
      <h3 className="text-xs font-medium uppercase tracking-wide text-subtle">{title} ({rows.length})</h3>
      {rows.length === 0 ? <p className="mt-1 text-xs text-subtle">None.</p> : (
        <ul className="mt-1 space-y-1">
          {rows.map(({ path, edge }) => (
            <li key={path}>
              <button type="button" onClick={() => onReveal(path)} className="w-full text-left hover:text-brand" title="Show it in the tree">
                <span className="block truncate font-mono text-xs">{path}</span>
                <span className="block text-[11px] text-subtle">{describeKinds(edge.kinds)}{edge.confidence === "INFERRED" ? " · inferred" : ""}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
