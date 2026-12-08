import { describe, expect, it } from "vitest";

import { connectionEdges, layoutTree, libraryPackages, nearestVisible, packageOf, summarizeFile, visibleEntries, withoutBranch } from "./structureModel";

const dir = (path, file_count = 1) => ({ name: path.split("/").pop(), path, file_count });
const file = (path, over = {}) => ({ name: path.split("/").pop(), path, language: "javascript", line_count: 10, ...over });
const listings = new Map([
  ["", { directories: [dir("backend", 2), dir("frontend", 3)], files: [file("README.md", { language: "markdown" })], has_more: false }],
  ["frontend", { directories: [dir("frontend/src", 2)], files: [file("frontend/index.html", { language: "html" })], has_more: false }],
  ["frontend/src", { directories: [], files: [file("frontend/src/App.jsx"), file("frontend/src/main.jsx")], has_more: true }],
]);
const entries = (expanded) => visibleEntries({ rootLabel: "PatchProof", rootFileCount: 6, listings, expanded: new Set(expanded) });
const ids = (list) => list.map((e) => e.id);
const edge = (source, target, over = {}) => ({ source, target, count: 1, kinds: { import: 1 }, resolution: { EXACT: 1 }, confidence: "EXACT", ...over });

describe("visibleEntries", () => {
  it("starts with the repository as a single node", () => {
    expect(entries([]).map((e) => [e.id, e.kind, e.label, e.path])).toEqual([["/", "root", "PatchProof", ""]]);
  });

  it("opens folder by folder, folders before files, and marks cut listings", () => {
    expect(ids(entries([""]))).toEqual(["/", "backend", "frontend", "README.md"]);
    expect(ids(entries(["", "frontend", "frontend/src"]))).toEqual([
      "/", "backend", "frontend", "frontend/src", "frontend/src/App.jsx", "frontend/src/main.jsx", "more:frontend/src",
      "frontend/index.html", "README.md"]);
    expect(entries(["", "frontend"]).find((e) => e.id === "frontend").expanded).toBe(true);
  });

  it("shows a loading placeholder for a folder whose listing has not arrived", () => {
    const out = entries(["", "backend"]);
    expect(out.find((e) => e.id === "loading:backend")).toMatchObject({ kind: "loading", parent: "backend" });
  });

  it("collapses a whole branch", () => {
    expect([...withoutBranch(new Set(["", "frontend", "frontend/src", "backend"]), "frontend")].sort()).toEqual(["", "backend"]);
    expect([...withoutBranch(new Set(["", "frontend"]), "")]).toEqual([]);
  });
});

describe("connections of the selected file", () => {
  const visible = new Map(entries(["", "frontend", "frontend/src"]).map((e) => [e.id, e]));

  it("finds the nearest visible node that contains a path", () => {
    expect(nearestVisible("frontend/src/App.jsx", visible)).toBe("frontend/src/App.jsx");
    expect(nearestVisible("backend/src/routes/a.js", visible)).toBe("backend");
    expect(nearestVisible("nowhere/x.js", visible)).toBe("/");
  });

  it("draws arrows in the dependency direction and rolls hidden files up to their folder", () => {
    const links = connectionEdges("frontend/src/main.jsx", [
      edge("frontend/src/main.jsx", "frontend/src/App.jsx", { count: 2, kinds: { import: 1, call: 1 } }),
      edge("frontend/index.html", "frontend/src/main.jsx", { confidence: "INFERRED", kinds: { reference: 1 } }),
      edge("frontend/src/main.jsx", "backend/a.js"),
      edge("frontend/src/main.jsx", "backend/b.js"),
      edge("other.js", "unrelated.js"),
    ], visible);
    const by = Object.fromEntries(links.map((l) => [`${l.source} -> ${l.target}`, l]));
    expect(Object.keys(by).sort()).toEqual([
      "frontend/index.html -> frontend/src/main.jsx", "frontend/src/main.jsx -> backend", "frontend/src/main.jsx -> frontend/src/App.jsx"]);
    expect(by["frontend/src/main.jsx -> frontend/src/App.jsx"].label).toBe("2");
    expect(by["frontend/src/main.jsx -> backend"].label).toBe("2 files");
    expect(by["frontend/index.html -> frontend/src/main.jsx"].style.strokeDasharray).toBe("6 4");
    expect(by["frontend/index.html -> frontend/src/main.jsx"].style.stroke).toBe("var(--c-warning)");
  });

  it("never points a file at a folder that contains it", () => {
    const shallow = new Map(entries([""]).map((e) => [e.id, e]));
    expect(connectionEdges("frontend/src/main.jsx", [edge("frontend/src/main.jsx", "frontend/src/App.jsx")], shallow)).toEqual([]);
    expect(connectionEdges(null, [edge("a", "b")], shallow)).toEqual([]);
  });
});

describe("layoutTree", () => {
  it("lays the tree out left to right with grey containment lines and coloured links on top", () => {
    const list = entries(["", "frontend"]);
    const visible = new Map(list.map((e) => [e.id, e]));
    const links = connectionEdges("frontend/index.html", [edge("frontend/index.html", "backend/x.js")], visible);
    const { nodes, edges } = layoutTree(list, { selected: "frontend/index.html", links });
    const x = Object.fromEntries(nodes.map((n) => [n.id, n.position.x]));
    expect(x["/"]).toBeLessThan(x.frontend);
    expect(list[1].parent).toBe("/");
    expect(x.frontend).toBeLessThan(x["frontend/index.html"]);
    const tree = edges.filter((e) => e.id.startsWith("tree:"));
    expect(tree).toHaveLength(list.length - 1);
    expect(tree.every((e) => !e.markerEnd)).toBe(true);
    expect(edges.at(-1).markerEnd.type).toBe("arrowclosed");
    expect(nodes.find((n) => n.id === "backend").data.linked).toBe(true);
    expect(nodes.find((n) => n.id === "frontend/index.html").selected).toBe(true);
  });
});

describe("summarizeFile", () => {
  it("says what a file declares, uses and is used by", () => {
    const detail = { language: "javascript", line_count: 120, symbol_count: 9, exports: ["MapPage"], module_docstring: null };
    expect(summarizeFile({ detail, external: [{ module: "react" }, { module: "leaflet" }], dependsOn: 2, usedBy: 1, codeSymbols: 1 }))
      .toBe("Javascript file, 120 lines. Declares 1 function or class (exports MapPage). Uses 2 files in this repository and 2 libraries (react, leaflet). Used by 1 file.");
  });

  it("handles isolated files, assets and missing data", () => {
    expect(summarizeFile({ detail: { language: "python", line_count: 3, symbol_count: 0, exports: [] } }))
      .toBe("Python file, 3 lines. Declares 0 functions or classes. Uses nothing else in this repository. No file in this repository uses it.");
    expect(summarizeFile({ detail: { language: "asset", line_count: null, symbol_count: 0, exports: [] } })).toBe("File.");
    expect(summarizeFile({ detail: undefined })).toBeNull();
  });
});

describe("library packages", () => {
  it("reduces imported names to their package", () => {
    expect(packageOf("react.useState")).toBe("react");
    expect(packageOf("@mui/material/Button")).toBe("@mui/material");
    expect(packageOf("os.path")).toBe("os");
    expect(libraryPackages([{ module: "react.useState", import_count: 1 }, { module: "react.useEffect", import_count: 1 }, { module: "axios", import_count: 1 }]))
      .toEqual(["react", "axios"]);
  });

  it("summarises default exports and packages in plain words", () => {
    const detail = { language: "javascript", line_count: 30, symbol_count: 1, exports: ["default"] };
    expect(summarizeFile({ detail, external: [{ module: "react.useState" }, { module: "react.useEffect" }], dependsOn: 2, usedBy: 1, codeSymbols: 1 }))
      .toBe("Javascript file, 30 lines. Declares 1 function or class (exports a default export). Uses 2 files in this repository and 1 library (react). Used by 1 file.");
  });
});
