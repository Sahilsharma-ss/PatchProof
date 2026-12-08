import dagre from "@dagrejs/dagre";

/**
 * Pure helpers for the dependency graph: layout (dagre, left to right), edge styling and neighbour lists.
 * Nothing here touches React Flow or the DOM, so it is tested directly.
 *
 * Direction convention (same as the API): an edge source -> target means "source depends on target".
 * Laid out left to right, dependents sit on the left and what they depend on sits on the right.
 */

export const NODE_WIDTH = 220;
export const NODE_HEIGHT = 58;

export const KIND_LABELS = { import: "Imports", call: "Calls", inherit: "Inheritance", reference: "References" };
const KIND_WORDS = { import: ["import", "imports"], call: ["call", "calls"], inherit: ["inheritance link", "inheritance links"],
  reference: ["reference", "references"] };
export const LEVEL_KINDS = {
  folder: ["import", "call", "inherit", "reference"],
  file: ["import", "call", "inherit", "reference"],
  symbol: ["call", "inherit"],
};

/** "2 imports · 1 call" */
export function describeKinds(kinds) {
  return Object.entries(kinds || {})
    .filter(([, n]) => n > 0)
    .map(([k, n]) => `${n} ${(KIND_WORDS[k] || [k, k])[n === 1 ? 0 : 1]}`)
    .join(" · ");
}

export function edgeStyle(edge, { highlighted = false, faded = false } = {}) {
  const inferred = edge.confidence === "INFERRED";
  return {
    stroke: inferred ? "var(--c-muted)" : "var(--c-brand)",
    strokeWidth: highlighted ? 2.5 : 1.5,
    strokeDasharray: inferred ? "6 4" : undefined,
    opacity: faded ? 0.15 : 1,
  };
}

/** Positions every node with dagre. Returns React Flow shaped nodes and edges (type "dep" nodes). */
export function layoutGraph(result, { showCounts = false, selected = null } = {}) {
  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: "LR", nodesep: 22, ranksep: 80, marginx: 16, marginy: 16 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const n of result.nodes) g.setNode(n.id, { width: NODE_WIDTH, height: NODE_HEIGHT });
  for (const e of result.edges) g.setEdge(e.source, e.target);
  dagre.layout(g);

  const touching = selected ? new Set(result.edges.filter((e) => e.source === selected || e.target === selected)
    .flatMap((e) => [e.source, e.target])) : null;

  const nodes = result.nodes.map((n) => {
    const p = g.node(n.id);
    return {
      id: n.id,
      type: "dep",
      position: { x: p.x - NODE_WIDTH / 2, y: p.y - NODE_HEIGHT / 2 },
      width: NODE_WIDTH,             // fixed size: React Flow can show the node without measuring it first
      height: NODE_HEIGHT,
      selected: n.id === selected,
      data: { node: n, showCounts, faded: touching ? !touching.has(n.id) : false },
    };
  });
  const edges = result.edges.map((e) => {
    const highlighted = !!selected && (e.source === selected || e.target === selected);
    return {
      id: `${e.source}->${e.target}`,
      source: e.source,
      target: e.target,
      label: e.count > 1 ? String(e.count) : undefined,
      labelStyle: { fill: "var(--c-fg)", fontSize: 11, fontWeight: 600 },
      labelBgStyle: { fill: "var(--c-surface)", stroke: "var(--c-line-strong)" },
      labelBgPadding: [4, 2],
      labelBgBorderRadius: 4,
      markerEnd: { type: "arrowclosed", color: e.confidence === "INFERRED" ? "var(--c-muted)" : "var(--c-brand)" },
      style: edgeStyle(e, { highlighted, faded: !!selected && !highlighted }),
      data: { edge: e, title: `${describeKinds(e.kinds)} (${e.confidence})` },
    };
  });
  return { nodes, edges };
}

/** What the node depends on (outgoing) and what depends on it (incoming), within the current view. */
export function neighbours(result, id) {
  const byId = new Map(result.nodes.map((n) => [n.id, n]));
  const pick = (other, e) => ({ node: byId.get(other), edge: e });
  return {
    dependsOn: result.edges.filter((e) => e.source === id).map((e) => pick(e.target, e)).filter((x) => x.node),
    usedBy: result.edges.filter((e) => e.target === id).map((e) => pick(e.source, e)).filter((x) => x.node),
  };
}

/** "frontend/src" -> [{label: "Repository", path: ""}, {label: "frontend", path: "frontend"}, {label: "src", path: "frontend/src"}] */
export function breadcrumbs(path) {
  const parts = path ? path.split("/") : [];
  return [{ label: "Repository", path: "" }, ...parts.map((p, i) => ({ label: p, path: parts.slice(0, i + 1).join("/") }))];
}

const MARKUP = ["JSX_", "HTML_", "CSS_", "SQL_"];
export const isCodeSymbol = (type) => !!type && !MARKUP.some((p) => type.startsWith(p));
