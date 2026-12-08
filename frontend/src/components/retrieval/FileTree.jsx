import { ChevronDown, ChevronRight, FileCode, Folder, FolderOpen, TriangleAlert } from "lucide-react";
import { useState } from "react";

import { useDirectory } from "../../hooks/retrieval";
import { describeError } from "../../query/errors";
import { Button } from "../common/Button";
import { Skeleton } from "../common/feedback";

const pad = (depth) => ({ paddingLeft: `${depth * 14 + 8}px` });

/**
 * Lazy directory tree: a directory's entries are requested (page by page) only when it is opened. Directories sort
 * before files; the file's parse status shows as a warning icon when it is not fully parsed.
 */
export function DirectoryNode({ path = "", depth = 0, selected, onSelect, defaultOpen = false }) {
  const open = defaultOpen || path === "";
  const q = useDirectory(path, open);

  if (!open) return null;
  if (q.isPending) return <div className="space-y-1 p-2" aria-busy="true"><Skeleton className="h-5" /><Skeleton className="h-5" /></div>;
  if (q.isError) {
    const d = describeError(q.error);
    return (
      <p role="alert" className="px-2 py-1 text-xs text-danger" style={pad(depth)}>
        {d.title}. <button type="button" className="underline" onClick={() => q.refetch()}>Retry</button>
      </p>
    );
  }
  const pages = q.data.pages;
  const dirs = pages.flatMap((p) => p.data.directories);
  const files = pages.flatMap((p) => p.data.files);
  if (!dirs.length && !files.length) return <p className="px-2 py-1 text-xs text-subtle" style={pad(depth)}>Empty</p>;

  return (
    <ul role={path === "" ? "tree" : "group"} aria-label={path === "" ? "Repository files" : undefined}>
      {dirs.map((d) => <DirectoryRow key={d.path} dir={d} depth={depth} selected={selected} onSelect={onSelect} />)}
      {files.map((f) => (
        <li key={f.path} role="treeitem" aria-selected={selected === f.path}>
          <button type="button" onClick={() => onSelect(f.path)} style={pad(depth)}
            className={`flex w-full items-center gap-1.5 rounded py-1 pr-2 text-left text-[13px] hover:bg-surface-2 ${selected === f.path ? "bg-info-soft text-info" : ""}`}>
            <FileCode size={14} className="shrink-0 text-subtle" aria-hidden="true" />
            <span className="min-w-0 truncate">{f.name}</span>
            {f.parse.status !== "PARSED" && (
              <TriangleAlert size={13} className={`ml-auto shrink-0 ${f.parse.status === "FAILED" ? "text-danger" : "text-warning"}`}
                aria-label={`Parse status: ${f.parse.status}`} />
            )}
          </button>
        </li>
      ))}
      {q.hasNextPage && (
        <li style={pad(depth)} className="py-1">
          <Button size="sm" loading={q.isFetchingNextPage} onClick={() => q.fetchNextPage()}>Load more</Button>
        </li>
      )}
    </ul>
  );
}

function DirectoryRow({ dir, depth, selected, onSelect }) {
  const [open, setOpen] = useState(false);
  const Chevron = open ? ChevronDown : ChevronRight;
  const FolderIcon = open ? FolderOpen : Folder;
  return (
    <li role="treeitem" aria-expanded={open}>
      <button type="button" onClick={() => setOpen((o) => !o)} style={pad(depth)}
        className="flex w-full items-center gap-1.5 rounded py-1 pr-2 text-left text-[13px] hover:bg-surface-2">
        <Chevron size={13} className="shrink-0 text-subtle" aria-hidden="true" />
        <FolderIcon size={14} className="shrink-0 text-muted" aria-hidden="true" />
        <span className="min-w-0 truncate">{dir.name}</span>
        <span className="ml-auto shrink-0 text-[11px] text-subtle tabular-nums" title="files below this directory">{dir.file_count}</span>
      </button>
      {open && <DirectoryNode path={dir.path} depth={depth + 1} selected={selected} onSelect={onSelect} defaultOpen />}
    </li>
  );
}
