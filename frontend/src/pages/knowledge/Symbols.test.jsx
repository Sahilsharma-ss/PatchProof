import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { base, envelope, fakeBackend, page, parse, projectRoutes, renderProjectPage } from "../../test/harness";
import { brief, counts, rawCall, slice, symbolDetail } from "../../test/fixtures";
import Symbols from "./Symbols";

const render = (query = "") => renderProjectPage(<Symbols />, { route: `/projects/1/symbols${query}`, path: "symbols" });
const searches = (be) => be.calls.filter((c) => c.path.endsWith("/symbols/search"));

function routes(over = {}) {
  return {
    ...projectRoutes(),
    [`GET ${base}/summary`]: () => ({ body: envelope({ repository: { github_repo_id: 1, full_name: "acme/demo", name: "demo" }, snapshot_state: "READY", counts: counts(), last_scan: null }) }),
    [`GET ${base}/symbols/search`]: (url) => {
      const offset = Number(url.searchParams.get("offset") || 0);
      return { body: envelope([brief(`s${offset}`, `match_${offset}`)], page({ limit: 25, offset, returned: 1, has_more: offset < 25 })) };
    },
    [`GET ${base}/symbols/s0`]: () => ({ body: envelope(symbolDetail("s0", "match_0")) }),
    [`GET ${base}/symbols/by-name`]: () => ({ body: envelope({ path: "src/a.py", qualified_name: "match_0", matches: [], ambiguous: false }) }),
    ...over,
  };
}

describe("symbol search", () => {
  it("debounces typing into a single request", async () => {
    const be = fakeBackend(routes());
    render();
    await userEvent.type(await screen.findByLabelText("Symbol name"), "match");
    await screen.findByText("match_0");
    expect(searches(be)).toHaveLength(1);
    expect(searches(be)[0].search.get("q")).toBe("match");
  });

  it("does not search for an empty query and invites the user to type", async () => {
    const be = fakeBackend(routes());
    render();
    expect(await screen.findByText(/Type a name to search 5 symbols/)).toBeInTheDocument();
    expect(searches(be)).toHaveLength(0);
  });

  it("paginates with offsets and keeps filters", async () => {
    const be = fakeBackend(routes());
    render();
    await userEvent.type(await screen.findByLabelText("Symbol name"), "m");
    await screen.findByText("match_0");
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    await screen.findByText("match_25");
    expect(searches(be).map((c) => c.search.get("offset") ?? "0")).toEqual(["0", "25"]);
    expect(screen.getByRole("button", { name: /Next/ })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: /Previous/ }));
    await screen.findByText("match_0");
  });

  it("sends kind, language, test and path filters, and returns to the first page when one changes", async () => {
    const be = fakeBackend(routes());
    render();
    await userEvent.type(await screen.findByLabelText("Symbol name"), "m");
    await screen.findByText("match_0");
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    await screen.findByText("match_25");
    await userEvent.selectOptions(screen.getByLabelText("Symbol kind"), "FUNCTION");
    await userEvent.selectOptions(screen.getByLabelText("Language"), "python");
    await userEvent.selectOptions(screen.getByLabelText("Test code"), "only");
    await userEvent.type(screen.getByLabelText("Path prefix"), "src/api");
    await waitFor(() => expect(searches(be).at(-1).search.get("path_prefix")).toBe("src/api"));
    const last = searches(be).at(-1).search;
    expect([last.get("type"), last.get("language"), last.get("is_test"), last.get("offset") ?? "0"]).toEqual(["FUNCTION", "python", "true", "0"]);
    await userEvent.selectOptions(screen.getByLabelText("Test code"), "exclude");
    await waitFor(() => expect(searches(be).at(-1).search.get("is_test")).toBe("false"));
  });

  it("offers filters built from the repository's own counts", async () => {
    fakeBackend(routes());
    render();
    const kinds = await screen.findByLabelText("Symbol kind");
    await waitFor(() => expect(within(kinds).getByRole("option", { name: "function (4)" })).toBeInTheDocument());
    expect(within(screen.getByLabelText("Language")).getByRole("option", { name: "javascript (1)" })).toBeInTheDocument();
  });

  it("waits for three characters before fuzzy search", async () => {
    const be = fakeBackend(routes());
    render();
    await userEvent.selectOptions(await screen.findByLabelText("Match mode"), "fuzzy");
    await userEvent.type(screen.getByLabelText("Symbol name"), "ab");
    expect(await screen.findByText(/at least 3 characters/)).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 450));
    expect(searches(be)).toHaveLength(0);
  });

  it("shows an empty result and an error with retry", async () => {
    let n = 0;
    fakeBackend(routes({ [`GET ${base}/symbols/search`]: () => (++n === 1 ? { body: envelope([], page({ limit: 25 })) } : { status: 500, body: { detail: "boom" } }) }));
    render();
    await userEvent.type(await screen.findByLabelText("Symbol name"), "zzz");
    expect(await screen.findByText("No symbols match")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Symbol name"), "z");
    expect(await screen.findByRole("alert")).toHaveTextContent("boom");
  });
});

describe("symbol details", () => {
  const detail = (over = {}) => routes({ [`GET ${base}/symbols/s0`]: () => ({ body: envelope(symbolDetail("s0", "match_0", over)) }) });

  it("shows signature, parameters, return type, language metadata and parse warnings", async () => {
    fakeBackend(detail({ parse: parse("PARTIAL", "bad line 3"), parent: brief("p", "Owner", { type: "CLASS" }), children: [brief("k", "inner")] }));
    render("?symbol=s0");
    expect(await screen.findByText("def match_0(x, y=1)")).toBeInTheDocument();
    expect(screen.getAllByText("int").length).toBeGreaterThanOrEqual(2);       // return type and parameter type
    expect(screen.getByText("y")).toBeInTheDocument();
    expect(screen.getByText("ValueError")).toBeInTheDocument();
    expect(screen.getByText("functools.cache")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "mod.Owner" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "inner" })).toBeInTheDocument();
    expect(screen.getByText("Extracted from a file that was not fully parsed")).toBeInTheDocument();
  });

  it("makes ambiguity explicit and lets the user pick a definition", async () => {
    fakeBackend(routes({
      [`GET ${base}/symbols/s0`]: () => ({ body: envelope(symbolDetail("s0", "match_0")) }),
      [`GET ${base}/symbols/s1`]: () => ({ body: envelope(symbolDetail("s1", "match_0", { definition_index: 1, start_line: 20 })) }),
      [`GET ${base}/symbols/by-name`]: () => ({ body: envelope({ path: "src/a.py", qualified_name: "match_0", ambiguous: true,
        matches: [{ ...brief("s0", "match_0"), definition_index: 0 }, { ...brief("s1", "match_0", { start_line: 20, end_line: 24 }), definition_index: 1 }] }) }),
    }));
    render("?symbol=s0");
    expect(await screen.findByText("2 definitions share this name in this file")).toBeInTheDocument();
    expect(screen.getByText(/#0 lines 3–6 \(shown\)/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /#1 lines 20–24/ }));
    await waitFor(() => expect(screen.getByText(/#1 lines 20–24 \(shown\)/)).toBeInTheDocument());
  });

  it("loads symbol source only on request, with the chosen context", async () => {
    const symbolSource = () => ({ body: envelope({
      ...slice({ text: "def match_0(x):\n    pass\n", start_line: 3, end_line: 4, total_lines: 20 }), symbol_id: "s0", qualified_name: "mod.match_0",
      symbol_type: "FUNCTION", symbol_start_line: 3, symbol_end_line: 4, context_before: 0, context_after: 0 }) });
    const be = fakeBackend({ ...detail(), [`GET ${base}/symbols/s0/source`]: symbolSource });
    render("?symbol=s0");
    await screen.findByText("Adds numbers.");
    expect(be.count("/source")).toBe(0);
    await userEvent.click(screen.getByRole("button", { name: "Show source" }));
    expect(await screen.findByText(/occupies lines 3–4/)).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Context lines"), "3");
    await waitFor(() => expect(be.calls.filter((c) => c.path.endsWith("/source")).at(-1).search.get("context_lines")).toBe("3"));
  });

  it("shows source-unavailable inside the symbol without hiding the symbol", async () => {
    fakeBackend({ ...detail(), [`GET ${base}/symbols/s0/source`]: () => ({ status: 409, body: { detail: "x", code: "SOURCE_UNAVAILABLE", reason: "OBJECT_MISSING" } }) });
    render("?symbol=s0");
    await userEvent.click(await screen.findByRole("button", { name: "Show source" }));
    expect(await screen.findByText("Source is unavailable")).toBeInTheDocument();
    expect(screen.getByText(/no longer in the server's clone/)).toBeInTheDocument();
    expect(screen.getByText("Adds numbers.")).toBeInTheDocument();
  });

  it("labels name-only call sites as unverified and never as callers", async () => {
    fakeBackend({ ...detail(), [`GET ${base}/references/call-sites`]: () => ({ body: envelope({ name: "match_0", match_basis: "NAME_ONLY", warning: "w", sites: [rawCall("c9", "match_0", { file_path: "src/b.py", line: 8 })] }, page({ limit: 20, returned: 1 })) }) });
    render("?symbol=s0");
    await screen.findByText("Adds numbers.");
    expect(screen.getByText("Name match only")).toBeInTheDocument();                // warning is visible before searching
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText("src/b.py")).toBeInTheDocument();
    expect(within(screen.getByText("src/b.py").closest("tr")).getByText("Pending")).toBeInTheDocument();
    expect(screen.queryByText(/callers of/i, { selector: "h2" })).not.toBeInTheDocument();
    expect(screen.getByText("not")).toBeInTheDocument();                           // "They are not verified callers"
  });

  it("lists raw calls made inside a symbol with pagination", async () => {
    const be = fakeBackend({ ...detail(), [`GET ${base}/symbols/s0/calls`]: (url) => { const off = Number(url.searchParams.get("offset") || 0); return { body: envelope([rawCall(`c${off}`, "open")], page({ limit: 25, offset: off, returned: 1, has_more: off === 0 })) }; } });
    render("?symbol=s0");
    await userEvent.click(await screen.findByRole("button", { name: /Show \(2\)/ }));
    await screen.findByText("open");
    await userEvent.click(screen.getByRole("button", { name: /Next/ }));
    await waitFor(() => expect(be.calls.filter((c) => c.path.endsWith("/s0/calls")).map((c) => c.search.get("offset") ?? "0")).toEqual(["0", "25"]));
  });
});
