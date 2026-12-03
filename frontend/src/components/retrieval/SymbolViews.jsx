import { ChevronDown, ChevronRight } from "lucide-react";
import { useState } from "react";

import { StatusBadge } from "../common/StatusBadge";

export function TypeBadge({ type }) {
  return <StatusBadge tone="neutral" icon={() => null} className="font-mono !px-2">{type.toLowerCase()}</StatusBadge>;
}

/** Nested outline of a file (`SymbolNode[]`). Selecting a symbol calls onSelect(symbol). */
export function SymbolTree({ nodes, selectedId, onSelect, depth = 0 }) {
  return (
    <ul role={depth === 0 ? "tree" : "group"} aria-label={depth === 0 ? "Symbol outline" : undefined}>
      {nodes.map((n) => <SymbolTreeItem key={n.symbol_id} node={n} depth={depth} selectedId={selectedId} onSelect={onSelect} />)}
    </ul>
  );
}

function SymbolTreeItem({ node, depth, selectedId, onSelect }) {
  const [open, setOpen] = useState(depth < 1);
  const has = node.children?.length > 0;
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <li role="treeitem" aria-expanded={has ? open : undefined}>
      <div className={`flex items-center gap-1 rounded pr-2 hover:bg-surface-2 ${selectedId === node.symbol_id ? "bg-info-soft" : ""}`} style={{ paddingLeft: `${depth * 16 + 4}px` }}>
        {has
          ? <button type="button" aria-label={open ? `Collapse ${node.name}` : `Expand ${node.name}`} onClick={() => setOpen((o) => !o)} className="p-1 text-subtle"><Chevron size={13} aria-hidden="true" /></button>
          : <span className="w-[21px]" />}
        <button type="button" onClick={() => onSelect(node)} className="flex min-w-0 flex-1 items-center gap-2 py-1 text-left text-[13px]">
          <span className="w-16 shrink-0 text-[11px] text-subtle">{node.type.toLowerCase()}</span>
          <span className="min-w-0 truncate font-mono">{node.name}</span>
          <span className="ml-auto shrink-0 text-[11px] text-subtle tabular-nums">{node.start_line ? `L${node.start_line}` : ""}</span>
        </button>
      </div>
      {has && open && <SymbolTree nodes={node.children} selectedId={selectedId} onSelect={onSelect} depth={depth + 1} />}
    </li>
  );
}
