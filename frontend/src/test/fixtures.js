import { COMMIT, envelope, page, parse } from "./harness";

export const file = (path, over = {}) => ({
  path, name: path.split("/").pop(), extension: "py", language: "python", size_bytes: 120, line_count: 12, is_test: false,
  module_name: null, package_name: null, blob_sha: "b".repeat(40), parse: parse(), ...over,
});

export const fileDetail = (path, over = {}) => ({
  ...file(path), exports: [], export_targets: {}, directives: [], encoding: "utf-8", module_docstring: null, has_main: false,
  symbol_count: 2, import_count: 1, call_count: 3, ...over,
});

export const brief = (id, name, over = {}) => ({
  symbol_id: id, name, qualified_name: `mod.${name}`, type: "FUNCTION", file_path: "src/a.py", language: "python", start_line: 3, end_line: 6,
  visibility: "public", is_test: false, parent_symbol_id: null, parse: parse(), ...over,
});

export const symbolDetail = (id, name, over = {}) => ({
  ...brief(id, name), signature: `def ${name}(x, y=1)`, return_type: "int", docstring: "Adds numbers.", decorated_start_line: null,
  definition_index: 0, complexity: 2, body_hash: "h", is_public: true,
  parameters: [{ position: 0, name: "x", type: "int", default: null, kind: "POSITIONAL", is_optional: false },
    { position: 1, name: "y", type: null, default: "1", kind: "POSITIONAL", is_optional: true }],
  parent: null, children: [], children_truncated: false, variables: null, variables_truncated: false,
  metadata: { tags: ["cached"], modifiers: [], decorators: ["functools.cache"], base_classes: [], interfaces: [], type_parameters: [],
    raises: ["ValueError"], handled_exceptions: [], free_names: [], free_name_kinds: {}, free_name_candidates: {}, accessed_attributes: [], exported_as: [] },
  raw_call_count: 2, ...over,
});

export const rawCall = (id, name, over = {}) => ({
  reference_kind: "RAW", call_id: id, called_name: name, receiver: null, callee_expr: name, call_kind: "NAME", line: 5, column_byte: 4,
  arguments: ["a"], arg_count: 1, keyword_names: [], flags: { is_await: false, is_constructor: false, is_super_call: false, is_self_call: false, is_method_ref: false },
  source_symbol_id: null, source_symbol: "run", file_path: "src/a.py", resolution: "PENDING", resolved: false, resolution_method: null,
  target_symbol_id: null, candidate_count: null, parse: parse(), ...over,
});

export const rawImport = (id, module, over = {}) => ({
  reference_kind: "RAW", import_id: id, module, imported_name: null, alias: null, line: 1, is_star: false, is_relative: false, relative_level: 0,
  is_static: false, is_conditional: false, is_type_checking: false, scope: "module", resolved_module: null, candidate_modules: [],
  file_path: "src/a.py", resolution: "PENDING", resolved: false, resolution_method: null, parse: parse(), ...over,
});

export const slice = (over = {}) => ({
  line_granular: true, path: "src/a.py", language: "python", commit_sha: COMMIT, blob_sha: "b".repeat(40), integrity: "VERIFIED", encoding: "utf-8",
  decoding_lossy: false, line_rule: "python", requested_start_line: 1, requested_end_line: 300, start_line: 1, end_line: 3, total_lines: 3,
  truncated: false, lines_omitted: 0, text: "import os\n\ndef run(a):\n", parse: parse(), ...over,
});

export const dirListing = (path, directories, files, over = {}) =>
  envelope({ path, directories, files }, page({ returned: directories.length + files.length, ...over }));

export const scan = (id, over = {}) => ({
  scan_id: id, scan_type: "INCREMENTAL", status: "COMPLETED", snapshot_kind: "MAIN", pr_number: null, from_commit_sha: null, to_commit_sha: COMMIT,
  started_at: "2026-01-01T00:00:00Z", completed_at: "2026-01-01T00:00:03Z", duration_seconds: 3, files_added: 1, files_updated: 2,
  files_unchanged: 3, files_deleted: 4, files_failed: 0, error_message: null, ...over,
});

export const counts = (over = {}) => ({
  files_total: 3, files_by_language: { python: 2, javascript: 1 }, files_by_parse_status: { PARSED: 2, PARTIAL: 1 },
  symbols_total: 5, symbols_by_type: { FUNCTION: 4, CLASS: 1 }, calls_total: 10, calls_by_resolution: { PENDING: 10 },
  imports_total: 4, imports_by_resolution: { PENDING: 3, EXTERNAL: 1 }, ...over,
});

// ------------------------------------------------------------------- resolved relationships (R7)
export const symRef = (id, qualified, over = {}) => ({ symbol_id: id, qualified_name: qualified, type: "FUNCTION", file_path: "src/a.py", start_line: 3, ...over });

export const resolvedCall = (id, over = {}) => ({
  reference_kind: "RESOLVED_CALL", call_id: id, line: 12, column_byte: 4, callee_expr: "run", call_kind: "NAME", caller: symRef("c-" + id, "main"),
  caller_file_path: "src/b.py", caller_is_test: false, resolution: "EXACT", method: "import_from", caveats: [], parse: parse(), ...over,
});

export const callers = (list, over = {}) => ({
  symbol: symRef("s0", "mod.match_0"), basis: "RESOLVED", callers: list,
  totals: { EXACT: list.filter((c) => c.resolution === "EXACT").length, INFERRED: list.filter((c) => c.resolution === "INFERRED").length },
  overridden_by: [], overrides: [], note: "n", ...over,
});

export const evidence = (over = {}) => ({
  reference_kind: "CALL", reference_id: "r1", file_path: "src/b.py", line: 12, expression: "run", source_symbol: symRef("m", "main"),
  resolution: "EXACT", resolved: true, reason_code: null, method: "import_from", resolver_version: 4, resolved_at: "2026-01-01T00:00:00Z",
  target: { symbol: symRef("s0", "mod.match_0"), file_path: null }, candidate_count: null, candidates: [],
  evidence: { version: 1, proof: [{ lookup: "import", name: "run" }] }, parse: parse(), ...over,
});

export const coverage = (over = {}) => ({
  calls: { total: 100, by_status: { EXACT: 10, INFERRED: 5, AMBIGUOUS: 2, EXTERNAL: 40, UNRESOLVED: 30, PENDING: 13 }, reasons: { untyped_receiver: 25, mro_incomplete: 5 },
    classified_fraction: 0.63, affected_by_incomplete_files: 0, pending_by_language: { javascript: 13 } },
  imports: { total: 20, by_status: { EXACT: 8, EXTERNAL: 12 }, reasons: {}, classified_fraction: 1, affected_by_incomplete_files: 0, pending_by_language: {} },
  hierarchy: { edges_by_type: { INHERITS: 3 }, bases_not_linked_by_status: { UNRESOLVED: 2 } },
  resolver_versions: { 4: 133 }, ...over,
});
