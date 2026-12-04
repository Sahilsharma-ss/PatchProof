import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { base, envelope, fakeBackend, page, parse, projectRoutes, renderProjectPage } from "../../test/harness";
import { brief, counts, coverage, dirListing, fileDetail, file, symbolDetail } from "../../test/fixtures";
import KnowledgeBase from "../../pages/knowledge/KnowledgeBase";
import ProjectOverview from "../../pages/projects/ProjectOverview";
import Symbols from "../../pages/knowledge/Symbols";

const ref = (id, over = {}) => ({
  ref_id: id, kind: "HTML_SCRIPT_SRC", name: "js/app.js", qualifier: null, file_path: "web/index.html", line: 3, dynamic: false, source_symbol: null,
  resolution: "EXACT", resolved: true, reason_code: null, method: "relative_path", resolver_version: 1, candidate_count: null,
  target: { file_path: "web/js/app.js", symbol: null }, attributes: {}, parse: parse(), ...over,
});
const unresolved = (id, over = {}) => ref(id, { kind: "JS_DOM_ID", name: "gone", resolution: "UNRESOLVED", resolved: false, reason_code: "id_not_found", target: null, method: "not_found", ...over });

const kbRoutes = (over = {}) => ({
  ...projectRoutes(),
  [`GET ${base}/tree`]: () => ({ body: dirListing("", [], [file("web/index.html", { language: "html" })]) }),
  [`GET ${base}/file`]: (url) => ({ body: envelope(fileDetail(url.searchParams.get("path"), { language: "html" })) }),
  [`GET ${base}/file/source`]: () => ({ body: envelope({ path: "web/index.html", start_line: 1, end_line: 1, total_lines: 1, text: "x\n", requested_start_line: 1, requested_end_line: 300, commit_sha: "a".repeat(40), integrity: "VERIFIED", line_endings: "lf", truncated: false, binary: false }) }),
  ...over,
});
const renderKb = (query) => renderProjectPage(<KnowledgeBase />, { route: `/projects/1/knowledge-base${query}`, path: "knowledge-base" });

describe("entity references tab", () => {
  it("is offered for languages that carry cross-language references and only then", async () => {
    fakeBackend(kbRoutes({ [`GET ${base}/file`]: (url) => ({ body: envelope(fileDetail(url.searchParams.get("path"), { language: "go" })) }) }));
    renderKb("?path=web/main.go");
    await screen.findByRole("tab", { name: "Source" });
    expect(screen.queryByRole("tab", { name: "Cross-language references" })).not.toBeInTheDocument();
  });

  it("shows resolved links, and every non-link as what it is with its reason", async () => {
    const be = fakeBackend(kbRoutes({
      [`GET ${base}/entity-references`]: () => ({ body: envelope([
        ref("r1"),
        unresolved("r2"),
        ref("r3", { kind: "HTML_FRAGMENT", name: "dup", resolution: "AMBIGUOUS", resolved: false, reason_code: "duplicate_id", candidate_count: 2, target: null }),
        ref("r4", { kind: "HTML_ANCHOR_HREF", name: "https://cdn.example.com/x", resolution: "EXTERNAL", resolved: false, target: null }),
        ref("r5", { kind: "JS_DOM_ID", name: "row-", dynamic: true, resolution: "UNRESOLVED", resolved: false, reason_code: "dynamic_value", target: null }),
        ref("r6", { kind: "CSS_VAR_USE", name: "--x", resolution: "PENDING", resolved: false, target: null, method: null }),
        ref("r7", { kind: "SQL_COLUMN_REF", name: "email", resolution: "INFERRED", resolved: true, method: "schema_lookup", target: { file_path: null, symbol: { symbol_id: "c1", qualified_name: "/table@1:0/col-email@1:20", type: "SQL_COLUMN", file_path: "db/V1.sql", start_line: 1 } } }),
      ], page({ returned: 7 })) }),
    }));
    renderKb("?path=web/index.html&tab=references");
    const table = within((await screen.findByText("js/app.js")).closest("table"));
    expect(table.getByText("Resolved · exact")).toBeInTheDocument();
    expect(table.getByText("Resolved · inferred")).toBeInTheDocument();
    expect(table.getByText(/Ambiguous \(2 candidates\)/)).toBeInTheDocument();
    expect(table.getByText("External")).toBeInTheDocument();
    expect(table.getAllByText("Unresolved")).toHaveLength(2);
    expect(table.getByText("Pending")).toBeInTheDocument();
    expect(table.getByText(/No element with this id in the documents that could be meant/)).toBeInTheDocument();    // the reason, in words
    expect(table.getByText("dynamic")).toBeInTheDocument();
    expect(table.getByText(/The value is built by a template or at run time/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /sql_column/ })).toHaveAttribute("href", expect.stringContaining("symbol=c1"));
    expect(be.count("/evidence")).toBe(0);                                                     // nothing about evidence until asked
  });

  it("filters by status on the server and loads evidence on request", async () => {
    const be = fakeBackend(kbRoutes({
      [`GET ${base}/entity-references`]: (url) => ({ body: envelope(url.searchParams.get("status") === "UNRESOLVED" ? [unresolved("r2")] : [ref("r1"), unresolved("r2")], page({ returned: 2 })) }),
      [`GET ${base}/entity-references/r2/evidence`]: () => ({ body: envelope({
        ...unresolved("r2"), resolved_at: "2026-01-01T00:00:00Z", candidates: [{ file_path: "web/other.html", symbol: null }],
        evidence: { v: 1, method: "element_by_id", steps: [{ k: "lookup", id: "gone" }], caveats: ["elements_may_be_created_dynamically"], completeness: { consulted: ["web/index.html"], consulted_count: 1, incomplete: [] } } }) }),
    }));
    renderKb("?path=web/index.html&tab=references");
    await screen.findByText("js/app.js");
    await userEvent.click(screen.getByRole("button", { name: "Unresolved" }));
    await screen.findByText("gone");
    expect(screen.queryByText("js/app.js")).not.toBeInTheDocument();
    expect(be.calls.filter((c) => c.path.endsWith("/entity-references")).at(-1).search.get("status")).toBe("UNRESOLVED");
    await userEvent.click(screen.getByRole("button", { name: /Show evidence for gone at line 3/ }));
    expect(await screen.findByLabelText("Resolution evidence")).toBeInTheDocument();
    expect(screen.getByText(/elements may be created dynamically/)).toBeInTheDocument();
    expect(screen.getByText(/Candidates \(/)).toBeInTheDocument();
    expect(be.count("/evidence")).toBe(1);
  });

  it("says plainly when there is nothing to show", async () => {
    fakeBackend(kbRoutes({ [`GET ${base}/entity-references`]: () => ({ body: envelope([], page({ returned: 0 })) }) }));
    renderKb("?path=web/index.html&tab=references");
    expect(await screen.findByText("No entity references in this file")).toBeInTheDocument();
  });
});

describe("entity panel on the symbol page", () => {
  const detail = (over = {}) => ({
    ...brief("e1", "div#app.card", { type: "HTML_ELEMENT", file_path: "web/index.html", language: "html", qualified_name: "/html[1]/body[1]/div[1]" }),
    attributes: { tag: "div", id: "app", classes: ["card", "big"], data: { "data-role": "x" }, depth: 2 }, attributes_truncated: false, signature: '<div id="app" class="card big">',
    outgoing_by_status: { EXACT: 1 }, incoming_by_status: { EXACT: 2, UNRESOLVED: 1 }, children_count: 3, ...over,
  });
  const routes = (over = {}) => ({
    ...projectRoutes(),
    [`GET ${base}/summary`]: () => ({ body: envelope({ repository: { github_repo_id: 1, full_name: "acme/demo", name: "demo" }, snapshot_state: "READY", counts: counts(), last_scan: null }) }),
    [`GET ${base}/symbols/e1`]: () => ({ body: envelope(symbolDetail("e1", "div#app.card", { type: "HTML_ELEMENT", file_path: "web/index.html", language: "html" })) }),
    [`GET ${base}/symbols/by-name`]: () => ({ body: envelope({ path: "web/index.html", qualified_name: "x", matches: [], ambiguous: false }) }),
    [`GET ${base}/entities/e1`]: () => ({ body: envelope(detail()) }),
    ...over,
  });

  it("shows the element's facts and requests relations only on demand", async () => {
    const be = fakeBackend(routes({
      [`GET ${base}/entities/e1/relations`]: () => ({ body: envelope({
        outgoing: [], incoming: [ref("r9", { kind: "JS_DOM_ID", name: "app", file_path: "web/js/app.js", target: { symbol: { symbol_id: "e1", qualified_name: "x", type: "HTML_ELEMENT", file_path: "web/index.html", start_line: 4 }, file_path: null } })],
        edges_in: [{ relationship_type: "STYLES", source: { symbol_id: "s1", qualified_name: "/rule/sel0", type: "CSS_SELECTOR", file_path: "web/css/site.css", start_line: 2 }, target: { symbol_id: "e1", qualified_name: "x", type: "HTML_ELEMENT", file_path: "web/index.html", start_line: 4 },
          resolution: "INFERRED", method: "selector_match", line: 2, caveats: ["state_dependent"], detail: {} }],
        edges_out: [], outgoing_truncated: false, incoming_truncated: false }) }),
    }));
    renderProjectPage(<Symbols />, { route: "/projects/1/symbols?symbol=e1", path: "symbols" });
    const card = within((await screen.findByText("Entity facts")).closest("section") || document.body);
    expect(await screen.findByText("div")).toBeInTheDocument();
    expect(screen.getByText("card, big")).toBeInTheDocument();
    expect(screen.getByText(/data-role="x"/)).toBeInTheDocument();
    expect(be.count("/relations")).toBe(0);
    await userEvent.click(screen.getByRole("button", { name: "Show relations" }));
    expect(await screen.findByText("References that resolved to this entity")).toBeInTheDocument();
    expect(screen.getByText(/Selectors \/ rules that may style this entity/)).toBeInTheDocument();
    expect(screen.getByText(/assumes state dependent/)).toBeInTheDocument();
    expect(card).toBeTruthy();
  });

  it("describes SQL columns by their facts", async () => {
    fakeBackend(routes({
      [`GET ${base}/symbols/e1`]: () => ({ body: envelope(symbolDetail("e1", "email", { type: "SQL_COLUMN", file_path: "db/V1.sql", language: "sql" })) }),
      [`GET ${base}/entities/e1`]: () => ({ body: envelope(detail({ type: "SQL_COLUMN", name: "email", attributes: { type: "TEXT", nullable: false, default: "'x'", position: 2, via: "alter" }, signature: "TEXT" })) }),
    }));
    renderProjectPage(<Symbols />, { route: "/projects/1/symbols?symbol=e1", path: "symbols" });
    await screen.findByText("Entity facts");
    expect(await screen.findByText("TEXT", { selector: "span" })).toBeInTheDocument();
    expect(screen.getByText("Nullable")).toBeInTheDocument();
    expect(screen.getByText("'x'")).toBeInTheDocument();
    expect(screen.getByText("Added by ALTER")).toBeInTheDocument();
  });

  it("does not show the entity panel for an ordinary function", async () => {
    const be = fakeBackend(routes({ [`GET ${base}/symbols/e1`]: () => ({ body: envelope(symbolDetail("e1", "run")) }) }));
    renderProjectPage(<Symbols />, { route: "/projects/1/symbols?symbol=e1", path: "symbols" });
    await screen.findByText("Adds numbers.");
    expect(screen.queryByText("Entity facts")).not.toBeInTheDocument();
    expect(be.count("/entities/")).toBe(0);
  });
});

describe("coverage on the project overview", () => {
  const entityCoverage = {
    total: 30, by_status: { EXACT: 20, INFERRED: 3, AMBIGUOUS: 1, EXTERNAL: 2, UNRESOLVED: 4 }, classified_fraction: 0.83, affected_by_incomplete_files: 0, pending_by_language: {},
    reasons: { id_not_found: 3, object_not_found: 1 }, by_kind: { JS_DOM_ID: { EXACT: 4, UNRESOLVED: 3 }, SQL_TABLE_REF: { EXACT: 6, UNRESOLVED: 1 } }, edges_by_type: { STYLES: 5, STYLES_JSX: 2 },
  };

  it("lists references by kind and status and keeps non-links apart", async () => {
    fakeBackend({
      ...projectRoutes(),
      [`GET ${base}/summary`]: () => ({ body: envelope({ repository: { github_repo_id: 1, full_name: "acme/demo", name: "demo" }, snapshot_state: "READY", counts: counts(), last_scan: null,
        resolution: coverage({ entity_references: entityCoverage }) }) }),
    });
    renderProjectPage(<ProjectOverview />, { route: "/projects/1", path: "" });
    const table = within(await screen.findByRole("table", { name: "References by kind" }));
    expect(table.getByText("getElementById")).toBeInTheDocument();
    expect(table.getByText("Table")).toBeInTheDocument();
    expect(await screen.findByText(/83% classified/)).toBeInTheDocument();
    expect(screen.getByText(/5 styles · 2 styles_jsx/)).toBeInTheDocument();
    expect(screen.getByText(/id not found 3/)).toBeInTheDocument();
  });

  it("is absent for a repository without entity references", async () => {
    fakeBackend({
      ...projectRoutes(),
      [`GET ${base}/summary`]: () => ({ body: envelope({ repository: { github_repo_id: 1, full_name: "acme/demo", name: "demo" }, snapshot_state: "READY", counts: counts(), last_scan: null, resolution: coverage() }) }),
    });
    renderProjectPage(<ProjectOverview />, { route: "/projects/1", path: "" });
    await screen.findByText("Reference resolution");
    expect(screen.queryByText(/HTML, CSS, SQL and cross-language references/)).not.toBeInTheDocument();
  });
});
