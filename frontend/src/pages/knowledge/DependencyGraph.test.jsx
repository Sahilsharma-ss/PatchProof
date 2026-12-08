import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { base, envelope, fakeBackend, parse, projectRoutes, READY_STATUS, renderProjectPage } from "../../test/harness";
import DependencyGraph from "./DependencyGraph";

// React Flow needs real layout (ResizeObserver, sizes) that jsdom does not have; the canvas is replaced by a plain list
// that exposes the same callbacks. The layout logic itself is tested in graphModel.test.js.
vi.mock("../../components/graph/GraphCanvas", () => ({
  default: ({ result, onSelect, onOpen }) => (
    <ul aria-label="graph nodes">
      {result.nodes.map((n) => (
        <li key={n.id}>
          <button type="button" onClick={() => onSelect(n.id)} onDoubleClick={() => onOpen(n.id)}>{n.label}</button>
        </li>
      ))}
      {result.edges.map((e) => <li key={`${e.source}->${e.target}`}>{`${e.source} -> ${e.target}`}</li>)}
    </ul>
  ),
}));

const node = (id, over = {}) => ({
  id, kind: "file", label: id.split("/").pop() || "root", path: id, language: "python", symbol_type: null, qualified_name: null,
  start_line: null, file_count: null, code_symbols: 2, has_children: false, distance: null, focus: false, external_refs: 1,
  unresolved_refs: 0, outside_in: 0, outside_out: 0, ...over,
});
const edge = (source, target, over = {}) => ({ source, target, count: 1, kinds: { import: 1 }, resolution: { EXACT: 1 }, confidence: "EXACT", ...over });
const graph = (level, nodes, edges, over = {}) => envelope({
  level, focus: null, depth: null, direction: "both", kinds: ["import", "call", "inherit", "reference"], nodes, edges,
  truncated: false, total_nodes: nodes.length, max_nodes: 150, basis: "RESOLVED", ...over,
});

function graphRoute(url) {
  const level = url.searchParams.get("level");
  const focus = url.searchParams.get("focus");
  if (level === "folder" && !focus) {
    return { body: graph("folder", [node("app", { kind: "folder", file_count: 2, has_children: true, language: null }), node("lib", { kind: "folder", file_count: 1, has_children: true, language: null })],
      [edge("app", "lib", { count: 3, kinds: { import: 2, call: 1 } })]) };
  }
  if (level === "folder" && focus === "app") {
    return { body: graph("folder", [node("app/main.py", { outside_out: 3 }), node("app/cli.py")], [edge("app/cli.py", "app/main.py")], { focus: "app" }) };
  }
  if (level === "file") {
    return { body: graph("file", [node("app/main.py", { focus: focus === "app/main.py", distance: 0 }), node("lib/util.py", { distance: 1 })],
      [edge("app/main.py", "lib/util.py", { confidence: "INFERRED", resolution: { INFERRED: 1 } })], { focus, depth: 1 }) };
  }
  if (level === "symbol") {
    return { body: graph("symbol", [node("s1", { kind: "symbol", label: "run", qualified_name: "run", symbol_type: "FUNCTION", path: "app/main.py", focus: true })], [],
      { focus, kinds: ["call", "inherit"] }) };
  }
  return { status: 404, body: { detail: "?" } };
}

function routes(over = {}) {
  return {
    ...projectRoutes(),
    [`GET ${base}/graph`]: graphRoute,
    [`GET ${base}/file/symbols`]: () => ({ body: envelope({ path: "app/main.py", parse: parse(), returned: 2, truncated: false, tree: null,
      symbols: [{ symbol_id: "s1", name: "run", qualified_name: "run", type: "FUNCTION", file_path: "app/main.py", start_line: 3, parse: parse() },
        { symbol_id: "j1", name: "div", qualified_name: "div", type: "JSX_ELEMENT", file_path: "app/main.py", start_line: 9, parse: parse() }] }) }),
    ...over,
  };
}

const render = (query = "") => renderProjectPage(<DependencyGraph />, { route: `/projects/1/dependencies${query}`, path: "dependencies" });
const graphCalls = (be) => be.calls.filter((c) => c.path.endsWith("/graph"));

describe("dependency graph page", () => {
  it("opens on the folder-level dependency graph", async () => {
    const be = fakeBackend(routes());
    render();
    expect(await screen.findByRole("button", { name: "app" })).toBeInTheDocument();
    expect(screen.getByText("app -> lib")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Dependency graph/ })).toHaveAttribute("aria-selected", "true");
    expect(graphCalls(be)[0].search.get("level")).toBe("folder");
    expect(graphCalls(be)[0].search.get("kinds")).toBeNull();          // all kinds: the server default
  });

  it("switches to the folder structure view and back", async () => {
    fakeBackend(routes());
    render();
    await screen.findByRole("button", { name: "app" });
    await userEvent.click(screen.getByRole("tab", { name: /Folder structure/ }));
    expect(await screen.findByText(/Folder structure view is coming next/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: /Dependency graph/ }));
    expect(await screen.findByRole("button", { name: "app" })).toBeInTheDocument();
  });

  it("opens a folder on double click and returns through the breadcrumb", async () => {
    const be = fakeBackend(routes());
    render();
    await userEvent.dblClick(await screen.findByRole("button", { name: "app" }));
    expect(await screen.findByRole("button", { name: "main.py" })).toBeInTheDocument();
    expect(graphCalls(be).at(-1).search.get("focus")).toBe("app");
    const crumbs = screen.getByRole("navigation", { name: "Folder path" });
    await userEvent.click(within(crumbs).getByRole("button", { name: "Repository" }));
    expect(await screen.findByRole("button", { name: "lib" })).toBeInTheDocument();
  });

  it("shows details for a selected file: neighbours, counts and its functions without markup", async () => {
    fakeBackend(routes());
    render("?level=file");
    await userEvent.click(await screen.findByRole("button", { name: "main.py" }));
    const panel = screen.getByRole("complementary", { name: "Details" });
    expect(within(panel).getByText("app/main.py")).toBeInTheDocument();
    const dependsOn = within(panel).getByRole("region", { name: "Depends on" });
    expect(within(dependsOn).getByText("util.py")).toBeInTheDocument();
    expect(within(dependsOn).getByText("1 import · inferred")).toBeInTheDocument();
    const fns = within(panel).getByRole("region", { name: "Functions in this file" });
    expect(await within(fns).findByRole("button", { name: "run" })).toBeInTheDocument();
    expect(within(fns).queryByText("div")).not.toBeInTheDocument();
  });

  it("goes from a file's function to the function graph", async () => {
    const be = fakeBackend(routes());
    render("?level=file");
    await userEvent.click(await screen.findByRole("button", { name: "main.py" }));
    const fns = screen.getByRole("region", { name: "Functions in this file" });
    await userEvent.click(await within(fns).findByRole("button", { name: "run" }));
    await waitFor(() => expect(graphCalls(be).at(-1).search.get("level")).toBe("symbol"));
    expect(graphCalls(be).at(-1).search.get("focus")).toBe("s1");
    expect(await screen.findByText(/Centred on/)).toBeInTheDocument();
  });

  it("sends depth, direction and relationship filters", async () => {
    const be = fakeBackend(routes());
    render("?level=file&focus=app/main.py");
    await screen.findByRole("button", { name: "main.py" });
    await userEvent.selectOptions(screen.getByLabelText("Depth"), "2");
    await userEvent.selectOptions(screen.getByLabelText("Direction"), "in");
    await userEvent.click(screen.getByRole("checkbox", { name: "Calls" }));
    await waitFor(() => expect(graphCalls(be).at(-1).search.get("kinds")).toBe("import,inherit,reference"));
    const last = graphCalls(be).at(-1).search;
    expect([last.get("depth"), last.get("direction"), last.get("focus")]).toEqual(["2", "in", "app/main.py"]);
  });

  it("asks for a function before drawing the function graph", async () => {
    const be = fakeBackend(routes());
    render("?level=symbol");
    expect(await screen.findByLabelText("Function name")).toBeInTheDocument();
    expect(graphCalls(be)).toHaveLength(0);
  });

  it("says when nodes were left out", async () => {
    fakeBackend(routes({
      [`GET ${base}/graph`]: () => ({ body: graph("file", [node("a.py")], [], { truncated: true, total_nodes: 400 }) }),
    }));
    render("?level=file");
    expect(await screen.findByText("Showing 1 of 400 nodes")).toBeInTheDocument();
    expect(screen.getByText("No resolved links between these nodes")).toBeInTheDocument();
  });

  it("explains that there is nothing to draw before the first index", async () => {
    const be = fakeBackend({ ...routes(), [`GET ${base}/status`]: () => ({ body: { ...READY_STATUS, state: "SCANNING" } }) });
    render();
    expect(await screen.findByText("Nothing to draw yet")).toBeInTheDocument();
    expect(graphCalls(be)).toHaveLength(0);
  });
});
