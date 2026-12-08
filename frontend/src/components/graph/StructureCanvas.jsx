import { Background, Controls, Handle, Position, ReactFlow, useReactFlow } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { ChevronRight, FileCode2, FileImage, Folder, FolderGit2, FolderOpen, Loader2, MoreHorizontal } from "lucide-react";
import { useEffect, useMemo } from "react";

import { layoutTree, ROOT_ID, TREE_HEIGHT, TREE_WIDTH } from "./structureModel";

function NodeIcon({ entry: e }) {
  const tone = `shrink-0 ${e.kind === "folder" || e.kind === "root" ? "text-warning" : "text-brand"}`;
  const props = { size: 15, "aria-hidden": "true", className: tone };
  if (e.kind === "root") return <FolderGit2 {...props} />;
  if (e.kind === "folder") return e.expanded ? <FolderOpen {...props} /> : <Folder {...props} />;
  if (e.kind === "loading") return <Loader2 {...props} className={`${tone} animate-spin`} />;
  if (e.kind === "more") return <MoreHorizontal {...props} />;
  return e.language === "asset" ? <FileImage {...props} /> : <FileCode2 {...props} />;
}

function subtitle(e) {
  if (e.kind === "root" || e.kind === "folder") return `${e.file_count ?? 0} file${e.file_count === 1 ? "" : "s"}`;
  if (e.kind === "file") return [e.language, e.line_count ? `${e.line_count} lines` : null].filter(Boolean).join(" · ");
  return "";
}

function TreeNode({ data, selected }) {
  const e = data.entry;
  const expandable = e.kind === "root" || e.kind === "folder";
  const open = e.kind === "root" ? data.rootOpen : e.expanded;
  const border = selected ? "border-brand ring-2 ring-brand/30" : data.linked ? "border-warning" : "border-line-strong";
  const muted = e.kind === "loading" || e.kind === "more" || e.language === "asset";
  return (
    <div className={`flex items-center gap-2 rounded-md border bg-surface px-2.5 text-left shadow-sm ${border} ${muted ? "opacity-60" : ""}`}
      style={{ width: TREE_WIDTH, height: TREE_HEIGHT }} title={e.path || e.label}>
      <Handle type="target" position={Position.Left} isConnectable={false} style={{ opacity: 0 }} />
      <NodeIcon entry={e} />
      <div className="min-w-0 flex-1">
        <div className={`truncate text-sm ${e.kind === "root" ? "font-semibold" : "font-medium"}`}>{e.label}</div>
        {subtitle(e) && <div className="truncate text-[11px] text-muted">{subtitle(e)}</div>}
      </div>
      {expandable && <ChevronRight size={14} aria-hidden="true" className={`shrink-0 text-subtle transition-transform ${open ? "rotate-90" : ""}`} />}
      <Handle type="source" position={Position.Right} isConnectable={false} style={{ opacity: 0 }} />
    </div>
  );
}

const nodeTypes = { tree: TreeNode };
const FIT = { padding: 0.15, maxZoom: 1 };

/** Re-fits the view when the visible tree changes, without remounting the canvas (a remount re-measures every node). */
function FitOnChange({ viewKey }) {
  const { fitView } = useReactFlow();
  useEffect(() => {
    const id = requestAnimationFrame(() => fitView({ ...FIT, duration: 200 }));
    return () => cancelAnimationFrame(id);
  }, [viewKey, fitView]);
  return null;
}

/**
 * Draws the folder tree. Click: folders expand or collapse, files are selected (their connections appear).
 * Double click on a file opens it in the dependency graph.
 */
export default function StructureCanvas({ entries, rootOpen, selected, links, viewKey, onClickNode, onOpenFile }) {
  const { nodes, edges } = useMemo(() => {
    const laid = layoutTree(entries, { selected, links });
    return { nodes: laid.nodes.map((n) => (n.id === ROOT_ID ? { ...n, data: { ...n.data, rootOpen } } : n)), edges: laid.edges };
  }, [entries, selected, links, rootOpen]);
  return (
    <div className="h-[600px] overflow-hidden rounded-lg border border-line bg-bg" data-testid="structure-canvas">
      <ReactFlow
        nodes={nodes}
        edges={edges.map((e) => ({ ...e, ariaLabel: e.data?.title }))}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={FIT}
        minZoom={0.15}
        maxZoom={2}
        nodesDraggable={false}
        nodesConnectable={false}
        onNodeClick={(_, n) => onClickNode(n.data.entry)}
        onNodeDoubleClick={(_, n) => n.data.entry.kind === "file" && onOpenFile(n.data.entry.path)}
      >
        <Background gap={20} size={1} />
        <Controls showInteractive={false} />
        <FitOnChange viewKey={viewKey} />
      </ReactFlow>
    </div>
  );
}
