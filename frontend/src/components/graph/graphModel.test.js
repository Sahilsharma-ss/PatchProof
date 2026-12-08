import { describe, expect, it } from "vitest";

import { breadcrumbs, describeKinds, edgeStyle, isCodeSymbol, layoutGraph, neighbours, NODE_WIDTH } from "./graphModel";

const node = (id, over = {}) => ({ id, kind: "file", label: id.split("/").pop(), path: id, focus: false, external_refs: 0, unresolved_refs: 0, ...over });
const edge = (source, target, over = {}) => ({ source, target, count: 1, kinds: { import: 1 }, resolution: { EXACT: 1 }, confidence: "EXACT", ...over });

const result = {
  nodes: [node("app.py"), node("lib/util.py"), node("lib/base.py")],
  edges: [edge("app.py", "lib/util.py", { count: 3, kinds: { import: 1, call: 2 } }),
    edge("lib/util.py", "lib/base.py", { confidence: "INFERRED", resolution: { INFERRED: 1 } })],
};

describe("layoutGraph", () => {
  it("places dependents left of what they depend on", () => {
    const { nodes } = layoutGraph(result);
    const x = Object.fromEntries(nodes.map((n) => [n.id, n.position.x]));
    expect(x["app.py"]).toBeLessThan(x["lib/util.py"]);
    expect(x["lib/util.py"]).toBeLessThan(x["lib/base.py"]);
    expect(x["lib/base.py"] - x["lib/util.py"]).toBeGreaterThanOrEqual(NODE_WIDTH);
    nodes.forEach((n) => expect(Number.isFinite(n.position.y)).toBe(true));
  });

  it("styles edges by confidence and labels only rolled-up counts", () => {
    const { edges } = layoutGraph(result);
    const [exact, inferred] = edges;
    expect(exact.label).toBe("3");
    expect(exact.style.strokeDasharray).toBeUndefined();
    expect(inferred.label).toBeUndefined();
    expect(inferred.style.strokeDasharray).toBe("6 4");
    expect(exact.data.title).toBe("1 import · 2 calls (EXACT)");
    expect(exact.markerEnd.type).toBe("arrowclosed");
  });

  it("highlights the selected node's edges and fades the rest", () => {
    const { nodes, edges } = layoutGraph(result, { selected: "app.py" });
    expect(edges[0].style.strokeWidth).toBeGreaterThan(edges[1].style.strokeWidth);
    expect(edges[1].style.opacity).toBeLessThan(1);
    expect(nodes.find((n) => n.id === "lib/base.py").data.faded).toBe(true);
    expect(nodes.find((n) => n.id === "lib/util.py").data.faded).toBe(false);
    expect(nodes.find((n) => n.id === "app.py").selected).toBe(true);
  });
});

describe("helpers", () => {
  it("lists neighbours on both sides", () => {
    const { dependsOn, usedBy } = neighbours(result, "lib/util.py");
    expect(dependsOn.map((x) => x.node.id)).toEqual(["lib/base.py"]);
    expect(usedBy.map((x) => x.node.id)).toEqual(["app.py"]);
  });

  it("describes kinds in words with plurals", () => {
    expect(describeKinds({ import: 1, call: 2, inherit: 1, reference: 0 })).toBe("1 import · 2 calls · 1 inheritance link");
  });

  it("builds folder breadcrumbs from the root", () => {
    expect(breadcrumbs("")).toEqual([{ label: "Repository", path: "" }]);
    expect(breadcrumbs("frontend/src").map((c) => c.path)).toEqual(["", "frontend", "frontend/src"]);
  });

  it("treats markup elements as non-code", () => {
    expect(isCodeSymbol("FUNCTION")).toBe(true);
    expect(isCodeSymbol("JSX_ELEMENT")).toBe(false);
    expect(isCodeSymbol("CSS_RULE")).toBe(false);
    expect(edgeStyle({ confidence: "EXACT" }).stroke).toBe("var(--c-brand)");
  });
});
