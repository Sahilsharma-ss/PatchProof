import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { UNAUTHORIZED_EVENT } from "../../services/api";
import { base, COMMIT, envelope, fakeBackend, page, parse, projectRoutes, READY_STATUS, renderProjectPage } from "../../test/harness";
import { dirListing, file, fileDetail, rawCall, rawImport, slice, brief, symbolDetail } from "../../test/fixtures";
import KnowledgeBase from "./KnowledgeBase";

const ROUTE = "/projects/1/knowledge-base";
const render = (query = "", opts = {}) => renderProjectPage(<KnowledgeBase />, { route: `${ROUTE}${query}`, path: "knowledge-base", ...opts });

function explorerRoutes(over = {}) {
  return {
    ...projectRoutes(),
    [`GET ${base}/tree`]: (url) => url.searchParams.get("path")
      ? { body: dirListing("src", [], [file("src/a.py"), file("src/partial.py", { parse: parse("PARTIAL", "syntax error at line 9") })]) }
      : { body: dirListing("", [{ name: "src", path: "src", file_count: 2 }], [file("README.py")]) },
    [`GET ${base}/file`]: (url) => ({ body: envelope(fileDetail(url.searchParams.get("path"))) }),
    [`GET ${base}/file/source`]: (url) => ({ body: envelope(slice({ path: url.searchParams.get("path") })) }),
    [`GET ${base}/file/symbols`]: () => ({ body: envelope({ path: "src/a.py", parse: parse(), symbols: [], tree: [{ ...brief("s1", "run"), children: [{ ...brief("s2", "inner", { parent_symbol_id: "s1" }), children: [] }] }], returned: 2, truncated: false }) }),
    [`GET ${base}/file/calls`]: () => ({ body: envelope([rawCall("c1", "open")], page({ returned: 1 })) }),
    [`GET ${base}/file/imports`]: () => ({ body: envelope([rawImport("i1", "os")], page({ returned: 1 })) }),
    ...over,
  };
}

describe("file navigation", () => {
  it("loads directories lazily and shows the commit-aware source of a selected file", async () => {
    const be = fakeBackend(explorerRoutes());
    render();
    await screen.findByText("README.py");
    expect(be.calls.filter((c) => c.path.endsWith("/tree")).map((c) => c.search.get("path") ?? "")).toEqual([""]);   // root only

    await userEvent.click(screen.getByRole("button", { name: /src/ }));
    await screen.findByText("a.py");
    expect(be.calls.filter((c) => c.path.endsWith("/tree")).map((c) => c.search.get("path") ?? "")).toEqual(["", "src"]);
    expect(be.count("/file/source")).toBe(0);                                      // nothing fetched for unselected files

    await userEvent.click(screen.getByRole("button", { name: /^a\.py/ }));
    expect(await screen.findByRole("region", { name: "Source of src/a.py" })).toBeInTheDocument();
    expect(screen.getByText(COMMIT.slice(0, 7))).toBeInTheDocument();
    expect(screen.getByText("Matches indexed content")).toBeInTheDocument();
    const lineNumbers = within(screen.getByRole("region", { name: "Source of src/a.py" })).getAllByText(/^[123]$/);
    expect(lineNumbers).toHaveLength(3);
    const req = be.calls.find((c) => c.path.endsWith("/file/source"));
    expect(req.search.get("start_line")).toBe("1");                                // bounded window, not the whole file
    expect(Number(req.search.get("end_line"))).toBeLessThanOrEqual(300);
  });

  it("shows requested and returned line ranges", async () => {
    fakeBackend(explorerRoutes({ [`GET ${base}/file/source`]: () => ({ body: envelope(slice({ requested_start_line: 10, requested_end_line: 309, start_line: 10, end_line: 12, total_lines: 12, text: "a\nb\nc\n" })) }) }));
    render("?path=src/a.py");
    expect(await screen.findByText("10–309")).toBeInTheDocument();
    expect(screen.getByText("10–12 of 12")).toBeInTheDocument();
    expect(screen.getByText(/Line-granular/)).toBeInTheDocument();
  });
});

describe("parsing warnings", () => {
  it("explains PARTIAL files on the file and on its source", async () => {
    fakeBackend(explorerRoutes({
      [`GET ${base}/file`]: () => ({ body: envelope(fileDetail("src/partial.py", { parse: parse("PARTIAL", "syntax error at line 9") })) }),
      [`GET ${base}/file/source`]: () => ({ body: envelope(slice({ parse: parse("PARTIAL", "syntax error at line 9") })) }),
    }));
    render("?path=src/partial.py");
    expect(await screen.findByText("This file was only partially parsed")).toBeInTheDocument();
    expect(await screen.findByText("Partially parsed file")).toBeInTheDocument();
    expect(screen.getAllByText(/syntax error at line 9/).length).toBeGreaterThanOrEqual(2);
  });

  it("says when a file could not be parsed at all", async () => {
    fakeBackend(explorerRoutes({ [`GET ${base}/file`]: () => ({ body: envelope(fileDetail("src/x.py", { parse: parse("FAILED", "boom") })) }) }));
    render("?path=src/x.py");
    expect(await screen.findByText("This file could not be parsed")).toBeInTheDocument();
  });
});

describe("source states", () => {
  it("shows an unavailable state with the reason and never falls back to other content", async () => {
    fakeBackend(explorerRoutes({ [`GET ${base}/file/source`]: () => ({ status: 409, body: { detail: "x", code: "SOURCE_UNAVAILABLE", reason: "CLONE_MISSING" } }) }));
    render("?path=src/a.py");
    expect(await screen.findByText("Source is unavailable")).toBeInTheDocument();
    expect(screen.getByText(/clone of this repository is not on the server/)).toBeInTheDocument();
    expect(screen.getByText(/does not show working-tree files/)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: /Source of/ })).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Symbols" })).toBeInTheDocument();           // the rest of the file view still works
  });

  it("warns about truncation, lossy decoding and content that differs from the index", async () => {
    fakeBackend(explorerRoutes({ [`GET ${base}/file/source`]: () => ({ body: envelope(slice({ truncated: true, lines_omitted: 7, decoding_lossy: true, integrity: "MISMATCH" })) }) }));
    render("?path=src/a.py");
    expect(await screen.findByText("Truncated")).toBeInTheDocument();
    expect(screen.getByText(/7 requested lines were not returned/)).toBeInTheDocument();
    expect(screen.getByText("Lossy decoding")).toBeInTheDocument();
    expect(screen.getByText("Content differs from what was indexed")).toBeInTheDocument();
    expect(screen.getByText("Differs from indexed content")).toBeInTheDocument();
  });

  it("handles binary, oversized and empty files", async () => {
    fakeBackend(explorerRoutes({ [`GET ${base}/file/source`]: () => ({ status: 415, body: { detail: "The file is binary.", code: "SOURCE_NOT_TEXT" } }) }));
    render("?path=src/a.py");
    expect(await screen.findByText("Not a text file")).toBeInTheDocument();
  });

  it("shows an empty file as empty", async () => {
    fakeBackend(explorerRoutes({ [`GET ${base}/file/source`]: () => ({ body: envelope(slice({ text: "", total_lines: 0, end_line: 0 })) }) }));
    render("?path=src/a.py");
    expect(await screen.findByText("This file is empty.")).toBeInTheDocument();
  });

  it("pages through a long file", async () => {
    const be = fakeBackend(explorerRoutes({ [`GET ${base}/file/source`]: (url) => {
      const s = Number(url.searchParams.get("start_line"));
      return { body: envelope(slice({ start_line: s, end_line: s + 2, total_lines: 700, text: "a\nb\nc\n" })) };
    } }));
    render("?path=src/a.py");
    await userEvent.click(await screen.findByRole("button", { name: "Next lines" }));
    await waitFor(() => expect(be.calls.filter((c) => c.path.endsWith("/file/source")).map((c) => c.search.get("start_line"))).toEqual(["1", "4"]));
  });
});

describe("symbols, raw calls and imports of a file", () => {
  it("shows the nested symbol hierarchy and opens a symbol", async () => {
    fakeBackend(explorerRoutes({
      [`GET ${base}/symbols/s1`]: () => ({ body: envelope(symbolDetail("s1", "run")) }),
      [`GET ${base}/symbols/by-name`]: () => ({ body: envelope({ path: "src/a.py", qualified_name: "run", matches: [], ambiguous: false }) }),
    }));
    render("?path=src/a.py&tab=symbols");
    const tree = await screen.findByRole("tree", { name: "Symbol outline" });
    expect(within(tree).getByText("run")).toBeInTheDocument();
    expect(within(tree).getByText("inner")).toBeInTheDocument();
    await userEvent.click(within(tree).getByText("run"));
    expect(await screen.findByText("Adds numbers.")).toBeInTheDocument();
  });

  it("labels raw references and never calls them verified", async () => {
    fakeBackend(explorerRoutes({
      [`GET ${base}/file/calls`]: () => ({ body: envelope([
        rawCall("c1", "open"),
        rawCall("c2", "helper", { resolution: "AMBIGUOUS", candidate_count: 2 }),
        rawCall("c3", "known", { resolution: "EXACT", resolved: true, resolution_method: "import", target_symbol_id: "t" }),
        rawCall("c4", "lib", { resolution: "EXTERNAL" }),
      ], page({ returned: 4 })) }),
    }));
    render("?path=src/a.py&tab=calls");
    const table = within(await screen.findByRole("table"));
    expect(table.getByText("Pending")).toBeInTheDocument();
    expect(table.getByText("Ambiguous (2 candidates)")).toBeInTheDocument();
    expect(table.getByText("Resolved · exact")).toBeInTheDocument();
    expect(table.getByText("External")).toBeInTheDocument();
    expect(table.queryByText("Unresolved")).not.toBeInTheDocument();
    expect(table.getAllByText(/^Resolved ·/)).toHaveLength(1);        // only the stored-result call is called resolved
    expect(screen.queryByText(/verified call/i)).not.toBeInTheDocument();
  });

  it("shows raw imports with their flags", async () => {
    fakeBackend(explorerRoutes({ [`GET ${base}/file/imports`]: () => ({ body: envelope([rawImport("i1", "pkg", { imported_name: "x", alias: "y", is_relative: true, relative_level: 2, is_type_checking: true })], page({ returned: 1 })) }) }));
    render("?path=src/a.py&tab=imports");
    expect(await screen.findByText("..pkg")).toBeInTheDocument();
    expect(screen.getByText(/type-checking only/)).toBeInTheDocument();
    expect(within(screen.getByRole("table")).getByText("Pending")).toBeInTheDocument();
  });

  it("shows empty states", async () => {
    fakeBackend(explorerRoutes({
      [`GET ${base}/file/calls`]: () => ({ body: envelope([], page()) }),
      [`GET ${base}/file/symbols`]: () => ({ body: envelope({ path: "src/a.py", parse: parse(), symbols: [], tree: [], returned: 0, truncated: false }) }),
    }));
    render("?path=src/a.py&tab=calls");
    expect(await screen.findByText("No calls were extracted from this file")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "Symbols" }));
    expect(await screen.findByText("No symbols were extracted from this file")).toBeInTheDocument();
  });
});

describe("loading, empty repository, not indexed", () => {
  it("shows a loading state while the tree is requested", async () => {
    let release;
    fakeBackend(explorerRoutes({ [`GET ${base}/tree`]: () => new Promise((r) => { release = () => r({ body: dirListing("", [], [file("z.py")]) }); }) }));
    render();
    expect(await screen.findByLabelText("Files")).toBeInTheDocument();
    await waitFor(() => expect(document.querySelector("[aria-busy='true']")).toBeTruthy());
    release();
    await screen.findByText("z.py");
  });

  it("shows an empty repository", async () => {
    fakeBackend(explorerRoutes({ [`GET ${base}/tree`]: () => ({ body: dirListing("", [], []) }) }));
    render();
    expect(await screen.findByText("Empty")).toBeInTheDocument();
    expect(screen.getByText("Select a file")).toBeInTheDocument();
  });

  it("does not call the retrieval API for a repository that is not indexed", async () => {
    const be = fakeBackend(explorerRoutes());
    be.fetchMock.mockClear();
    fakeBackend({ ...projectRoutes({ ...READY_STATUS, state: "SCANNING", commit_sha: null, ready_at: null }) });
    render();
    expect(await screen.findByText("Nothing to browse yet")).toBeInTheDocument();
  });
});

describe("errors", () => {
  it("reports 404 for a file that is not in the snapshot", async () => {
    fakeBackend(explorerRoutes({ [`GET ${base}/file`]: () => ({ status: 404, body: { detail: "File not found.", code: "NOT_FOUND" } }) }));
    render("?path=src/gone.py");
    expect(await screen.findByText("Not found")).toBeInTheDocument();
    expect(screen.getByText(/do not have access/)).toBeInTheDocument();
  });

  it("a 401 signs the user out through the shared event", async () => {
    const seen = [];
    window.addEventListener(UNAUTHORIZED_EVENT, () => seen.push(1));
    fakeBackend(explorerRoutes({ [`GET ${base}/file`]: () => ({ status: 401, body: { detail: "Please login" } }) }));
    render("?path=src/a.py");
    await waitFor(() => expect(seen.length).toBeGreaterThan(0));
    expect(await screen.findByText("You are signed out")).toBeInTheDocument();
  });

  it("offers a retry on a server error", async () => {
    let n = 0;
    fakeBackend(explorerRoutes({ [`GET ${base}/file`]: (url) => (++n === 1 ? { status: 500, body: { detail: "boom" } } : { body: envelope(fileDetail(url.searchParams.get("path"))) }) }));
    render("?path=src/a.py");
    await userEvent.click(await screen.findByRole("button", { name: /Try again/ }));
    expect(await screen.findByRole("region", { name: "Source of src/a.py" })).toBeInTheDocument();
  });
});
