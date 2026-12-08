import { Background, Controls, Handle, Position, ReactFlow } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { Braces, FileCode2, Folder, ScrollText } from "lucide-react";
import { useMemo } from "react";

import { layoutGraph, NODE_HEIGHT, NODE_WIDTH } from "./graphModel";

const ICONS = { folder: Folder, file: FileCode2, symbol: Braces, module: ScrollText };

function subtitle(n) {
  if (n.kind === "folder") return `${n.file_count} file${n.file_count === 1 ? "" : "s"} · ${n.code_symbols} symbols`;
  if (n.kind === "file") return [n.language, `${n.code_symbols ?? 0} symbols`].filter(Boolean).join(" · ");
  if (n.kind === "module") return "code outside any function";
  return [n.symbol_type?.toLowerCase(), n.path.split("/").pop() + (n.start_line ? `:${n.start_line}` : "")].filter(Boolean).join(" · ");
}

function DepNode({ data, selected }) {
  const n = data.node;
  const Icon = ICONS[n.kind] || FileCode2;
  const ring = n.focus ? "border-brand ring-2 ring-brand/30" : selected ? "border-brand" : "border-line-strong";
  return (
    <div
      className={`rounded-md border bg-surface px-3 py-2 text-left shadow-sm transition-opacity ${ring} ${data.faded ? "opacity-30" : ""}`}
      style={{ width: NODE_WIDTH, height: NODE_HEIGHT }}
      title={n.qualified_name || n.path || "Repository root"}
    >
      <Handle type="target" position={Position.Left} isConnectable={false} style={{ opacity: 0 }} />
      <div className="flex items-center gap-1.5 text-sm font-medium text-fg">
        <Icon size={14} aria-hidden="true" className={n.kind === "folder" ? "text-warning" : "text-brand"} />
        <span className="truncate">{n.label}</span>
      </div>
      <div className="mt-0.5 flex items-center gap-1.5 text-xs text-muted">
        <span className="truncate">{subtitle(n)}</span>
        {data.showCounts && n.external_refs > 0 && <span className="rounded bg-neutral-soft px-1 text-neutral" title="References to libraries outside the repository">ext {n.external_refs}</span>}
        {data.showCounts && n.unresolved_refs > 0 && <span className="rounded bg-warning-soft px-1 text-warning" title="References the resolver could not link">? {n.unresolved_refs}</span>}
      </div>
      <Handle type="source" position={Position.Right} isConnectable={false} style={{ opacity: 0 }} />
    </div>
  );
}

const nodeTypes = { dep: DepNode };

/**
 * Draws one graph response. `viewKey` changes when the request changes, so the view re-fits to the new graph.
 * Click selects a node (details panel); double click opens it (folder: go inside; file/symbol: centre on it).
 */
export default function GraphCanvas({ result, viewKey, selected, showCounts, onSelect, onOpen }) {
  const { nodes, edges } = useMemo(() => layoutGraph(result, { showCounts, selected }), [result, showCounts, selected]);
  return (
    <div className="h-[600px] overflow-hidden rounded-lg border border-line bg-bg" data-testid="graph-canvas">
      <ReactFlow
        key={viewKey}
        nodes={nodes}
        edges={edges.map((e) => ({ ...e, ariaLabel: e.data.title }))}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={{ padding: 0.15, maxZoom: 1 }}
        minZoom={0.2}
        maxZoom={2}
        nodesDraggable={false}
        nodesConnectable={false}
        onNodeClick={(_, n) => onSelect(n.id)}
        onNodeDoubleClick={(_, n) => onOpen(n.id)}
        onPaneClick={() => onSelect(null)}
      >
        <Background gap={20} size={1} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
