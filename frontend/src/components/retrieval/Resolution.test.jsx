import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { base, envelope, fakeBackend, page, projectRoutes, renderProjectPage } from "../../test/harness";
import { callers, counts, coverage, evidence, resolvedCall, symbolDetail, symRef } from "../../test/fixtures";
import ProjectOverview from "../../pages/projects/ProjectOverview";
import KnowledgeBase from "../../pages/knowledge/KnowledgeBase";
import Symbols from "../../pages/knowledge/Symbols";

const symbolRoutes = (over = {}) => ({
  ...projectRoutes(),
  [`GET ${base}/summary`]: () => ({ body: envelope({ repository: { github_repo_id: 1, full_name: "acme/demo", name: "demo" }, snapshot_state: "READY", counts: counts(), last_scan: null }) }),
  [`GET ${base}/symbols/s0`]: () => ({ body: envelope(symbolDetail("s0", "match_0")) }),
  [`GET ${base}/symbols/by-name`]: () => ({ body: envelope({ path: "src/a.py", qualified_name: "match_0", matches: [], ambiguous: false }) }),
  ...over,
});
const renderSymbol = () => renderProjectPage(<Symbols />, { route: "/projects/1/symbols?symbol=s0", path: "symbols" });
const open = async (name) => userEvent.click(await screen.findByRole("button", { name }));

describe("callers", () => {
  it("requests nothing until opened, then separates exact from inferred and shows the assumption", async () => {
    const be = fakeBackend(symbolRoutes({
      [`GET ${base}/symbols/s0/callers`]: () => ({ body: envelope(callers([resolvedCall("k1"), resolvedCall("k2", { resolution: "INFERRED", method: "typed_receiver", caveats: ["inferred_receiver_type"], line: 30 })]), page({ limit: 25, returned: 2 })) }),
    }));
    renderSymbol();
    await screen.findByText("Adds numbers.");
    expect(be.count("/callers")).toBe(0);
    await open("Show callers");
    const table = within((await screen.findByText("src/b.py:12")).closest("table"));
    expect(table.getByText("Resolved · exact")).toBeInTheDocument();
    expect(table.getByText("Resolved · inferred")).toBeInTheDocument();
    expect(table.queryByText("Ambiguous")).not.toBeInTheDocument();
    expect(screen.getByText(/Assumes: inferred receiver type/)).toBeInTheDocument();
    expect(be.count("/possible-callers")).toBe(0);                                   // ambiguous calls are not mixed in
  });

  it("explains that no verified callers does not mean none exist", async () => {
    fakeBackend(symbolRoutes({ [`GET ${base}/symbols/s0/callers`]: () => ({ body: envelope(callers([]), page({ limit: 25 })) }) }));
    renderSymbol();
    await open("Show callers");
    expect(await screen.findByText("No verified callers")).toBeInTheDocument();
    expect(screen.getByText(/does not mean nothing calls it/)).toBeInTheDocument();
  });

  it("loads the stored evidence of one call on request", async () => {
    const be = fakeBackend(symbolRoutes({
      [`GET ${base}/symbols/s0/callers`]: () => ({ body: envelope(callers([resolvedCall("k1")]), page({ limit: 25, returned: 1 })) }),
      [`GET ${base}/references/calls/k1/evidence`]: () => ({ body: envelope(evidence()) }),
    }));
    renderSymbol();
    await open("Show callers");
    await screen.findByText("main");
    expect(be.count("/evidence")).toBe(0);
    await userEvent.click(screen.getByRole("button", { name: /Show evidence for run at line 12/ }));
    expect(await screen.findByLabelText("Resolution evidence")).toBeInTheDocument();
    expect(screen.getByText(/resolver v4/)).toBeInTheDocument();
    expect(screen.getByText("Evidence document")).toBeInTheDocument();
    expect(be.count("/evidence")).toBe(1);
  });

  it("shows a retryable error when the endpoint fails", async () => {
    fakeBackend(symbolRoutes({ [`GET ${base}/symbols/s0/callers`]: () => ({ status: 500, body: { detail: "boom" } }) }));
    renderSymbol();
    await open("Show callers");
    expect(await screen.findByRole("button", { name: /Try again/ })).toBeInTheDocument();
  });
});

describe("possible callers", () => {
  it("labels ambiguous calls as not verified and lists every candidate", async () => {
    fakeBackend(symbolRoutes({
      [`GET ${base}/symbols/s0/possible-callers`]: () => ({ body: envelope({
        symbol: symRef("s0", "mod.match_0"), basis: "AMBIGUOUS_CANDIDATE", note: "n",
        possible_callers: [{ reference_kind: "POSSIBLE_CALL", call_id: "p1", line: 7, callee_expr: "x.run", caller: symRef("m", "main"), caller_file_path: "src/b.py", reason: "union_type", candidate_count: 2,
          candidates: [symRef("s0", "mod.match_0"), symRef("s9", "other.match_0")], parse: { status: "PARSED", complete: true, message: null } }],
      }, page({ limit: 25, returned: 1 })) }),
    }));
    renderSymbol();
    await open("Show possible callers");
    expect(await screen.findByText("Not verified callers")).toBeInTheDocument();
    expect(screen.getAllByText("Ambiguous").length).toBeGreaterThan(0);
    expect(screen.getByText(/The receiver may have several types/)).toBeInTheDocument();
    expect(screen.getByText("other.match_0")).toBeInTheDocument();
    const item = within(screen.getByText("src/b.py:7").closest("li"));
    expect(item.getByText("Ambiguous")).toBeInTheDocument();
    expect(item.queryByText(/^Resolved ·/)).not.toBeInTheDocument();
  });
});

describe("callees", () => {
  it("keeps resolved, external, ambiguous, unresolved and pending apart, with reasons", async () => {
    fakeBackend(symbolRoutes({
      [`GET ${base}/symbols/s0/callees`]: () => ({ body: envelope({
        symbol: symRef("s0", "mod.match_0"), basis: "RESOLVED", total_calls: 20,
        resolved: [{ symbol: symRef("t1", "mod.helper"), call_count: 2, exact_count: 1, inferred_count: 1, lines: [4, 9] }], resolved_truncated: false,
        external: [{ qualname: "os.path.join", origin: "stdlib", call_count: 3 }], external_truncated: false,
        ambiguous_count: 1, unresolved_by_reason: { untyped_receiver: 6, mro_incomplete: 2 }, pending_count: 4,
      }) }),
    }));
    renderSymbol();
    await open("Show callees");
    const resolved = within(await screen.findByRole("region", { name: "Resolved callees" }));
    expect(resolved.getByText("mod.helper")).toBeInTheDocument();
    expect(resolved.getByText(/2 calls \(1 inferred\)/)).toBeInTheDocument();
    const external = within(screen.getByRole("region", { name: "External callees" }));
    expect(external.getByText("os.path.join")).toBeInTheDocument();
    expect(external.getByText(/not followed and are not verified/)).toBeInTheDocument();
    const unlinked = within(screen.getByRole("region", { name: "Calls not linked" }));
    expect(unlinked.getByText("Ambiguous · 1")).toBeInTheDocument();
    expect(unlinked.getByText("Unresolved · 8")).toBeInTheDocument();
    expect(unlinked.getByText("Pending · 4")).toBeInTheDocument();
    expect(unlinked.getByText(/type of the object the method is called on is not known/)).toBeInTheDocument();
    expect(resolved.queryByText("os.path.join")).not.toBeInTheDocument();
  });
});

describe("hierarchy", () => {
  it("links resolved bases and shows unresolved or external bases as written", async () => {
    fakeBackend(symbolRoutes({
      [`GET ${base}/symbols/s0/hierarchy`]: () => ({ body: envelope({
        symbol: symRef("s0", "mod.match_0", { type: "CLASS" }), basis: "RESOLVED",
        bases: [{ index: 0, text: "Base", status: "EXACT", symbol: symRef("b1", "mod.Base", { type: "CLASS" }), method: "import_from", line: 3 },
          { index: 1, text: "db.Model", status: "UNRESOLVED", symbol: null, method: null, line: 3 },
          { index: 2, text: "abc.ABC", status: "EXTERNAL", symbol: null, method: null, line: 3 }],
        subclasses: [symRef("d1", "mod.Child", { type: "CLASS" })], subclasses_truncated: false, overrides: [], overridden_by: [], overridden_by_truncated: false,
      }) }),
    }));
    renderSymbol();
    await open("Show hierarchy");
    const bases = within(await screen.findByRole("region", { name: "Base classes" }));
    expect(bases.getByRole("link", { name: "mod.Base" })).toHaveAttribute("href", expect.stringContaining("symbol=b1"));
    expect(bases.getByText("db.Model").closest("a")).toBeNull();                      // unresolved: text only, no link
    expect(bases.getByText("Unresolved")).toBeInTheDocument();
    expect(bases.getByText("External")).toBeInTheDocument();
    expect(bases.getByText(/inherited members cannot be fully known/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "mod.Child" })).toBeInTheDocument();
  });
});

describe("file dependencies", () => {
  it("separates internal, external, ambiguous, unresolved and pending imports", async () => {
    fakeBackend({
      ...projectRoutes(),
      [`GET ${base}/tree`]: () => ({ body: envelope({ path: "", directories: [], files: [] }, page()) }),
      [`GET ${base}/file`]: () => ({ body: envelope({ path: "src/a.py", name: "a.py", extension: "py", language: "python", size_bytes: 1, line_count: 3, is_test: false, module_name: null, package_name: null, blob_sha: "b", parse: { status: "PARSED", complete: true, message: null }, exports: [], export_targets: {}, directives: [], encoding: "utf-8", module_docstring: null, has_main: false, symbol_count: 0, import_count: 5, call_count: 0 }) }),
      [`GET ${base}/file/dependencies`]: () => ({ body: envelope({
        path: "src/a.py", basis: "RESOLVED", total_imports: 6,
        dependencies: [{ file_path: "src/util.py", language: "python", import_count: 2, lines: [1, 2], statuses: { EXACT: 1, INFERRED: 1 }, parse: { status: "PARSED", complete: true, message: null } }],
        external: [{ module: "flask.Flask", origin: "third_party", import_count: 1 }],
        ambiguous: [{ line: 5, module: "shared", reason: "multiple_roots", candidate_paths: ["a/shared.py", "b/shared.py"] }],
        unresolved_by_reason: { member_not_found: 1 }, pending_count: 1,
      }) }),
      [`GET ${base}/file/dependents`]: () => ({ body: envelope({ path: "src/a.py", basis: "RESOLVED", dependents: [{ file_path: "src/main.py", language: "python", import_count: 1, lines: [3], statuses: { EXACT: 1 }, parse: { status: "PARSED", complete: true, message: null } }], possible_dependents: [], possible_truncated: false }) }),
    });
    renderProjectPage(<KnowledgeBase />, { route: "/projects/1/knowledge-base?path=src/a.py&tab=dependencies", path: "knowledge-base" });
    const internal = within(await screen.findByRole("region", { name: "Resolved dependencies" }));
    expect(internal.getByText("src/util.py")).toBeInTheDocument();
    expect(internal.getByText(/\(1 inferred\)/)).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "External dependencies" })).getByText("flask.Flask")).toBeInTheDocument();
    const amb = within(screen.getByRole("region", { name: "Ambiguous imports" }));
    expect(amb.getByText(/a\/shared\.py, b\/shared\.py/)).toBeInTheDocument();
    const notLinked = within(screen.getByRole("region", { name: "Imports not linked" }));
    expect(notLinked.getByText("Unresolved · 1")).toBeInTheDocument();
    expect(notLinked.getByText("Pending · 1")).toBeInTheDocument();
    expect(within(await screen.findByRole("region", { name: "Dependents" })).getByText("src/main.py")).toBeInTheDocument();
    expect(internal.queryByText("flask.Flask")).not.toBeInTheDocument();             // external never listed as a dependency
  });
});

describe("resolution coverage on the overview", () => {
  const summary = (resolution) => ({ body: envelope({ repository: { github_repo_id: 1, full_name: "acme/demo", name: "demo" }, snapshot_state: "READY", counts: counts(), last_scan: null, resolution }) });

  it("shows all six states, why references were not linked, and that other languages are pending", async () => {
    fakeBackend({ ...projectRoutes(), [`GET ${base}/summary`]: () => summary(coverage()) });
    renderProjectPage(<ProjectOverview />);
    const card = within(await screen.findByRole("region", { name: "Reference resolution" }));
    for (const label of ["Resolved · exact", "Resolved · inferred", "Ambiguous", "External", "Unresolved", "Pending"]) {
      expect(card.getAllByText(label).length).toBeGreaterThanOrEqual(2);              // calls and imports both list every state
    }
    expect(card.getByText(/13 in javascript\. These languages have no resolver yet, so they are pending, not unresolved/)).toBeInTheDocument();
    expect(card.getByText(/63% of attempted references were classified as resolved or external/)).toBeInTheDocument();
    expect(card.getByText(/3 inherits/)).toBeInTheDocument();
    expect(card.getByText(/2 unresolved/)).toBeInTheDocument();
  });

  it("warns when partially parsed files cause unresolved references and omits the card without data", async () => {
    fakeBackend({ ...projectRoutes(), [`GET ${base}/summary`]: () => summary(coverage({ calls: { ...coverage().calls, affected_by_incomplete_files: 7 } })) });
    const first = renderProjectPage(<ProjectOverview />);
    expect(await screen.findByText(/7 references are unresolved because a file was only partially parsed/)).toBeInTheDocument();
    first.unmount();
    fakeBackend({ ...projectRoutes(), [`GET ${base}/summary`]: () => summary(undefined) });
    renderProjectPage(<ProjectOverview />);
    await screen.findByText("Extracted references");
    expect(screen.queryByRole("region", { name: "Reference resolution" })).not.toBeInTheDocument();
  });
});
