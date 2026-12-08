import dagre from "@dagrejs/dagre";

import { describeKinds } from "./graphModel";

/**
 * Folder structure view: the repository as a tree that expands folder by folder, plus the connections of ONE selected
 * file. Two kinds of lines, never confused:
 *   containment  grey, no arrowhead: "this folder contains that"
 *   connection   coloured arrow, only for the selected file: "A depends on B" (dashed when inferred)
 * A connection to a file that is not on screen (its folder is collapsed) is drawn to the nearest visible folder
 * that contains it, labelled with how many links it stands for.
 */

export const TREE_WIDTH = 200;
export const TREE_HEIGHT = 46;
export const ROOT_PATH = "";        // the repository root as a folder path (API, expanded set)
export const ROOT_ID = "/";         // its node id: no repository path starts with "/", and an empty id breaks the layout

const parentOf = (path) => (path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : ROOT_PATH);
const nodeIdOf = (folderPath) => (folderPath === ROOT_PATH ? ROOT_ID : folderPath);

/** Visible tree entries, root first. `listings` maps a folder path to its loaded { directories, files, has_more }. */
export function visibleEntries({ rootLabel, rootFileCount, listings, expanded }) {
  const out = [{ id: ROOT_ID, kind: "root", label: rootLabel, path: ROOT_PATH, file_count: rootFileCount, parent: null }];
  const walk = (folder) => {
    if (!expanded.has(folder)) return;
    const listing = listings.get(folder);
    if (!listing) {
      out.push({ id: `loading:${folder}`, kind: "loading", label: "Loading…", path: folder, parent: nodeIdOf(folder) });
      return;
    }
    for (const d of listing.directories) {
      out.push({ id: d.path, kind: "folder", label: d.name, path: d.path, file_count: d.file_count, parent: nodeIdOf(folder), expanded: expanded.has(d.path) });
      walk(d.path);
    }
    for (const f of listing.files) {
      out.push({ id: f.path, kind: "file", label: f.name, path: f.path, language: f.language, line_count: f.line_count, parent: nodeIdOf(folder) });
    }
    if (listing.has_more) out.push({ id: `more:${folder}`, kind: "more", label: "More files not shown", path: folder, parent: nodeIdOf(folder) });
  };
  walk(ROOT_PATH);
  return out;
}

/** Id of the nearest visible node that is `path` or contains it (the root when nothing closer is open). */
export function nearestVisible(path, visible) {
  let p = path;
  while (p !== ROOT_PATH && !visible.has(p)) p = parentOf(p);
  return nodeIdOf(p);
}

/**
 * Connections of the selected file, rolled up to visible nodes.
 * `edges` are graph edges (from GET /graph?level=file&focus=<selected>&depth=1).
 */
export function connectionEdges(selected, edges, visible) {
  if (!selected) return [];
  const rolled = new Map();
  for (const e of edges) {
    const out = e.source === selected;
    if (!out && e.target !== selected) continue;
    const other = nearestVisible(out ? e.target : e.source, visible);
    if (other === selected || other === ROOT_ID || selected.startsWith(`${other}/`)) continue;   // folded into its own ancestor
    const key = `${out ? "out" : "in"}:${other}`;
    const r = rolled.get(key) || { other, out, count: 0, inferred: false, kinds: {}, files: 0 };
    r.count += e.count;
    r.files += 1;
    r.inferred ||= e.confidence === "INFERRED";
    for (const [k, n] of Object.entries(e.kinds)) r.kinds[k] = (r.kinds[k] || 0) + n;
    rolled.set(key, r);
  }
  return [...rolled.values()].map((r) => {
    const colour = r.out ? "var(--c-brand)" : "var(--c-warning)";
    const folded = r.files > 1 || !visible.get(r.other) || visible.get(r.other).kind !== "file";
    return {
      id: `link:${r.out ? "out" : "in"}:${r.other}`,
      source: r.out ? selected : r.other,
      target: r.out ? r.other : selected,
      type: "default",
      label: folded ? `${r.files} file${r.files === 1 ? "" : "s"}` : r.count > 1 ? String(r.count) : undefined,
      labelStyle: { fill: "var(--c-fg)", fontSize: 11, fontWeight: 600 },
      labelBgStyle: { fill: "var(--c-surface)", stroke: "var(--c-line-strong)" },
      labelBgPadding: [4, 2],
      labelBgBorderRadius: 4,
      markerEnd: { type: "arrowclosed", color: colour },
      style: { stroke: colour, strokeWidth: 2, strokeDasharray: r.inferred ? "6 4" : undefined },
      zIndex: 10,
      data: { title: `${r.out ? "depends on" : "used by"}: ${describeKinds(r.kinds)}` },
    };
  });
}

/** React Flow nodes and edges, laid out as a left-to-right tree (containment edges only drive the layout). */
export function layoutTree(entries, { selected = null, links = [] } = {}) {
  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: "LR", nodesep: 10, ranksep: 60, marginx: 16, marginy: 16 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const e of entries) g.setNode(e.id, { width: TREE_WIDTH, height: TREE_HEIGHT });
  for (const e of entries) if (e.parent !== null) g.setEdge(e.parent, e.id);
  dagre.layout(g);

  const linked = new Set(links.flatMap((l) => [l.source, l.target]));
  const nodes = entries.map((e) => {
    const p = g.node(e.id);
    return {
      id: e.id,
      type: "tree",
      position: { x: p.x - TREE_WIDTH / 2, y: p.y - TREE_HEIGHT / 2 },
      width: TREE_WIDTH,             // fixed size: React Flow can show the node without measuring it first
      height: TREE_HEIGHT,
      selected: e.id === selected,
      data: { entry: e, linked: linked.has(e.id) && e.id !== selected },
    };
  });
  const containment = entries.filter((e) => e.parent !== null).map((e) => ({
    id: `tree:${e.parent}->${e.id}`,
    source: e.parent,
    target: e.id,
    type: "smoothstep",
    style: { stroke: "var(--c-line-strong)", strokeWidth: 1 },
    selectable: false,
    focusable: false,
  }));
  return { nodes, edges: [...containment, ...links] };
}

/** Every expanded folder under `path` (to collapse a whole branch). */
export function withoutBranch(expanded, path) {
  const next = new Set(expanded);
  for (const p of expanded) if (p === path || path === ROOT_PATH || p.startsWith(`${path}/`)) next.delete(p);
  return next;
}

/** The package a library reference belongs to: "react.useState" -> "react", "@mui/material/Button" -> "@mui/material", "os.path" -> "os". */
export function packageOf(name) {
  if (!name) return name;
  if (name.startsWith("@")) return name.split("/").slice(0, 2).join("/");
  return name.split(/[./:]/)[0] || name;
}

/** Distinct packages of a file's external references, most used first. */
export function libraryPackages(external) {
  const counts = new Map();
  for (const x of external) {
    const p = packageOf(x.module);
    counts.set(p, (counts.get(p) || 0) + (x.import_count || 1));
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1]).map(([p]) => p);      // stable: ties keep the server order
}

/**
 * A short factual summary of a file, from the index only (no AI): what it declares, what it uses, what uses it.
 * detail: GET /file; deps: GET /file/dependencies (external libraries); usedBy / dependsOn: counts from the graph.
 */
export function summarizeFile({ detail, external = [], dependsOn = 0, usedBy = 0, codeSymbols = null }) {
  if (!detail) return null;
  const parts = [];
  const lang = detail.language && detail.language !== "asset" ? detail.language : null;
  parts.push(`${lang ? lang[0].toUpperCase() + lang.slice(1) + " file" : "File"}${detail.line_count ? `, ${detail.line_count} lines` : ""}.`);
  if (lang) {
    const n = codeSymbols ?? detail.symbol_count;
    const all = (detail.exports || []).map((x) => (x === "default" ? "a default export" : x));
    const exported = all.slice(0, 4);
    parts.push(`Declares ${n} function${n === 1 ? "" : "s"} or class${n === 1 ? "" : "es"}${exported.length ? ` (exports ${exported.join(", ")}${all.length > 4 ? ", …" : ""})` : ""}.`);
    const packages = libraryPackages(external);
    const libs = packages.slice(0, 4);
    const uses = [dependsOn ? `${dependsOn} file${dependsOn === 1 ? "" : "s"} in this repository` : null,
      packages.length ? `${packages.length} librar${packages.length === 1 ? "y" : "ies"} (${libs.join(", ")}${packages.length > 4 ? ", …" : ""})` : null].filter(Boolean);
    parts.push(uses.length ? `Uses ${uses.join(" and ")}.` : "Uses nothing else in this repository.");
    parts.push(usedBy ? `Used by ${usedBy} file${usedBy === 1 ? "" : "s"}.` : "No file in this repository uses it.");
  }
  if (detail.module_docstring) parts.push(`Docstring: “${detail.module_docstring.split("\n")[0].slice(0, 160)}”`);
  return parts.join(" ");
}
