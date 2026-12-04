/** A reference counts as resolved only with one of these stored results (matches the backend's RESOLVED_STATES). */
export const RESOLVED = ["EXACT", "INFERRED"];
export const sumKeys = (obj, keys) => keys.reduce((n, k) => n + (obj?.[k] || 0), 0);

/**
 * The six states a stored reference can be in. One vocabulary for every screen, so the same word always means the
 * same thing. Only EXACT and INFERRED are relationships; the other four are reported next to them, never merged in.
 */
export const REF_STATUS = {
  EXACT: {
    label: "Resolved · exact", tone: "success", resolved: true,
    meaning: "A resolver proved this reference reaches the target from scoping and imports alone, and stored the proof.",
  },
  INFERRED: {
    label: "Resolved · inferred", tone: "info", resolved: true,
    meaning: "Linked to one target, but the link relies on an assumption the resolver states (for example the type of a receiver). Treat it as an inference.",
  },
  AMBIGUOUS: {
    label: "Ambiguous", tone: "warning", resolved: false,
    meaning: "A resolver proved the reference reaches one of several candidates and could not tell which. No target is linked.",
  },
  EXTERNAL: {
    label: "External", tone: "neutral", resolved: false,
    meaning: "Reaches code outside this repository (builtin, standard library or a third-party package). Not followed or verified.",
  },
  UNRESOLVED: {
    label: "Unresolved", tone: "danger", resolved: false,
    meaning: "A resolver tried and could not prove a target. The reason is recorded. This is a limit of the analysis, not a finding about the code.",
  },
  PENDING: {
    label: "Pending", tone: "neutral", resolved: false,
    meaning: "No resolver has attempted this reference yet (for example the language has no resolver, or a scan has not finished).",
  },
};
export const REF_ORDER = ["EXACT", "INFERRED", "AMBIGUOUS", "EXTERNAL", "UNRESOLVED", "PENDING"];

const REASONS = {
  dynamic_callee: "The callee is computed at run time",
  untyped_receiver: "The type of the object the method is called on is not known",
  callable_value: "The callee is a value (parameter, variable) that may hold any function",
  rebound: "The name is assigned more than once, so no single definition applies",
  name_not_found: "No definition of the name was found",
  member_not_found: "The module or class has no such member",
  module_not_found: "The imported module is not in this repository",
  module_incomplete: "The module was only partially parsed",
  module_failed: "The module could not be parsed",
  partial_file: "The file was only partially parsed",
  wildcard_unknown: "A star import from an unknown module hides what the name means",
  external_base: "Defined by a class outside this repository",
  mro_incomplete: "The class has a base class that is not fully known, so inherited members cannot be ruled out",
  import_unresolved: "The import this name comes from could not be resolved",
  cycle: "Imports form a cycle",
  depth_limit: "Re-export chain too long to follow safely",
  conditional_definitions: "Defined differently under different conditions",
  multiple_roots: "The module name exists under several source roots",
  multiple_providers: "Several modules could provide the name",
  union_type: "The receiver may have several types",
  unsupported_construct: "A construct the resolver does not handle",
  unparseable_expression: "The expression could not be analysed",
  relative_beyond_root: "A relative import leaves the repository",
  namespace_package: "Namespace package without a defining module",
  asset_module: "A non-code file (JSON, CSS, image): there is no code to link to",
  alias_unsupported: "A path alias (such as @/ or ~/) that depends on bundler or TypeScript configuration, which is not read",
  overloaded: "Several methods of that name fit the arguments, and the argument types are not all known, so the compiler's choice cannot be named",
  package_wildcard: "An import of a whole package: which class it provides depends on how the name is used",
  opaque_exports: "The module builds its exports at run time (spread or computed), so a missing name cannot be ruled out",
};
export const reasonText = (code) => (code ? REASONS[code] || code.replace(/_/g, " ") : null);

/** Knowledge Base links (`base` is `/projects/<id>`). */
export const symbolLink = (base, ref) =>
  `${base}/knowledge-base?${new URLSearchParams({ path: ref.file_path, tab: "symbols", symbol: ref.symbol_id })}`;
export const sourceLink = (base, path, line) =>
  `${base}/knowledge-base?${new URLSearchParams({ path, tab: "source", line: line ?? "" })}`;
