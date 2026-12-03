# JavaScript reference resolution (Step 3, J-phase)

Status: implemented and tested locally; evaluated on a provisional blind sample (doc 11); **not yet run on live data**. Resolver version 2 (value exports link the file; private members).
It reuses the language-independent framework of doc 08 (layer view, evidence, sink, planner, retrieval, frontend) and adds
only a resolver, an extractor extension and a benchmark. Nothing else in shared code names JavaScript.

## 1. Scope

JavaScript files only (`.js .jsx .mjs .cjs`, `files.language = javascript`). TypeScript has its own language value and is
not resolved; an import of a `.ts` file from JavaScript is "module not found among JavaScript files", never external.
No code is executed. `package.json`, `tsconfig`/`jsconfig` paths and bundler aliases are not read (not in the layer).

## 2. Extractor facts added (parser version 2 for JavaScript and TypeScript)

| Fact | Why |
|---|---|
| import `kind`: import, reexport, require, dynamic | `export { x } from` binds nothing locally; `require` and `import` have different default semantics |
| `import * as ns` / `export * as ns` keep their alias (row mapper fixed) | namespace calls `ns.f()` could not be resolved |
| file `module_system` (esm, cjs, mixed), `exports_opaque` | `require(m)` yields module.exports for CommonJS and the namespace for ES modules; spread exports hide names |
| `lambda_params` on calls: parameters of inline callbacks, and `"this"` when a non-arrow function rebinds it | a callback parameter that hides an import was being linked to the import (found by the benchmark) |
| instance-attribute rows kept per distinct value (same-line double assignment) | an attribute assigned two classes on one line looked single-typed |

Existing stored JS/TS files are re-extracted by the next scan (parser version 1 < 2). Existing Python rows are unaffected.

## 3. Semantics

**Specifiers.** Relative: Node's file-then-directory order (exact path, `+.js .jsx .mjs .cjs`, `dir/index.*`); several
extensions or several index files are AMBIGUOUS (bundler-dependent). Non-code extensions: UNRESOLVED `asset_module`.
`node:x` and Node core names: EXTERNAL stdlib. `@/`, `~/`, `#`, `/`: UNRESOLVED `alias_unsupported`. A bare specifier whose
first segment is a directory of the repository (`src/util`): UNRESOLVED `module_not_found` (could be a baseUrl import), not
external. Any other bare specifier: EXTERNAL third_party (package name, subpath dropped from the package).

**Exports** follow ES module semantics: an explicit export beats `export *`; a name provided by two different stars is
AMBIGUOUS; an external, missing or opaque star source is never read as "does not exist" (`wildcard_unknown`,
`opaque_exports`); star cycles are cut with the spec's resolve set; named re-export chains are followed to a depth of 8, a
longer or cyclic chain is a canonical UNRESOLVED `import_unresolved` (same answer whatever the resolution order).
`require()` of a CommonJS file that assigned `module.exports = value` is that value; otherwise the module. A default import
of a CommonJS module without a default is the module (interop).

**Scopes.** Parameters, nested functions/classes, local variables and local requires, then module-level functions, imports
and variables. The extractor gives no block ranges, so a name declared at more than one place on the scope chain is not pinned
to one declaration: exactly one declaration is used; a lone parameter beats outer declarations; several function declarations at
one level are AMBIGUOUS `conditional_definitions`; anything else is UNRESOLVED `rebound`. Names the extractor binds locally
(destructured parameters, callback parameters, catch variables) hide outer declarations even when the resolver sees no
declaration. A name nobody declares is EXTERNAL builtin only if it is on the explicit global list; otherwise `name_not_found`.

**Calls.** A dotted chain is evaluated segment by segment: module export, class static member, instance method, external
qualified name. `this.m()` is INFERRED (a subclass may override) and only where `this` is not rebound by a function
expression; `super.m()` and `super(...)` follow the proven parent chain and are EXACT; `new X()` links the class;
`const x = new C(); x.m()` and `this.attr.m()` (every assignment `new` of one class) are INFERRED; a `const` alias of a name is
followed. JSX component tags resolve like names. Values, parameters, `let` bindings and calls of calls are not typed:
UNRESOLVED `callable_value` / `untyped_receiver` / `dynamic_callee`.

**Classes.** One `extends` per class; the chain is COMPLETE, EXTERNAL, UNKNOWN or INVALID as in doc 08. Methods are looked up
only in the proven part; a name not found is UNRESOLVED (`member_not_found`, `external_base`, `mro_incomplete`, `cycle`).
A method and an instance property of one name is `rebound`. INHERITS and OVERRIDES edges are written through the generic hook.

**Partial files.** Links read from or into a PARTIAL file are capped at INFERRED; a builtin or "not found" claim made in a
PARTIAL file is withheld (`partial_file`).

New reason codes (registered by the language, not in the shared list): `asset_module`, `alias_unsupported`, `opaque_exports`.

## 4. Verification

| Check | Result |
|---|---|
| Tier A corpus | 13 fixtures, 332 labels written from JavaScript's rules before the resolver was fitted: 213 linked correct (186 EXACT, 27 INFERRED), 0 wrong, 0 over-links; recall 96.8%; 40/43 external right; 5/5 ambiguity sets; 7 misses, all in the deferred ledger and unresolved |
| Deferred ledger (tests fail if anything else is missed, or a deferred case is linked) | `needs_block_scopes` (a block-level declaration hiding an outer name), `mutable_binding` (`let x = new C()`), `external_receiver_type` (`new Map().get`, `"a".toUpperCase`), `call_apply`, `object_literal` methods |
| Name-only baseline on the same labels | lower precision and recall; links by name where it must not (tested) |
| Unit tests | `tests/unit/resolution/test_javascript.py`, `tests/unit/extractors/test_javascript_resolution_facts.py` |
| Mutation check | 31 deliberate breakages of the resolver, extractor and row mapper; 3 first survived (destructured parameters, `new X().m` values, a reason code), tests added, **all caught**; a planner-dependency mutation is caught by the differential test |
| Differential | `tests/integration/test_resolution_incremental_js.py`: 14 seeds of random edits (variants, partial files, additions, moves, ambiguity by a new `.jsx`) equal a fresh full run; unchanged rescan writes nothing; version bump re-resolves |
| Local performance (synthetic, 300 files, 18,600 calls) | scan 13.2 s; full resolution 18.8 s; unchanged 1.4 s; leaf edit 1.99 s resolve; hub edit 3.3 s (36 of 300 files dirty); RSS 286 MB |

Defects the benchmark found in this work (fixed): callback parameters hiding imports; `this` inside function expressions;
double assignment on one line merged by the row mapper.

## 5. Limits and what is not claimed

* The Tier A corpus and resolver share one author: a regression gate, **not an accuracy figure**. A blind Tier B sample on four
  real packages is in `docs/11_JavaScript_Resolution_Evaluation.md` (provisional: model-agent labels, corpus awaiting approval).
* No block scopes, no object-literal methods, no prototype assignments (`F.prototype.m = ...`), no `Function.prototype.call/apply`,
  no types of external instances, no JSDoc, no `package.json` exports/imports maps, no TypeScript path aliases, no webpack
  aliases, no `import()` target typing, no getters/setters as call targets.
* An exports table is only as good as the extractor's export facts (`export_targets`, `exports`).
* Live data is unchanged: JavaScript repositories in Supabase stay PENDING until rescanned (a rescan writes to Supabase and
  needs explicit approval; it also re-extracts JS/TS files because of parser version 2). No migration is needed.

## 6. Live validation (2026-12-04, with the project owner's approval for ShapesDemo and both CityMatch records)

All three records were rescanned from their local clones (HEAD equal to the indexed commit, clean trees), which also re-extracted
their JS files (parser version 2). Results are now stored with evidence: ShapesDemo 16 calls (8 exact, 1 inferred, 2 external, 5
unresolved), 5 imports exact, INHERITS and OVERRIDES edges; each CityMatch record 471 calls (33 exact, 9 inferred, 188 external, 241
unresolved: untyped receivers, callable values, 16 in the PARTIAL `InfoForm.jsx`) and 87 imports (26 exact, 56 external, 1 inferred,
4 unresolved). Checked read-only: no PENDING row, evidence on every attempted row, no link without a target, no target in another
repository, no EXACT in a PARTIAL file, resolver version 2 everywhere, `live_retrieval_check.py` passes, the retrieval service
returned callers, callees, hierarchy, dependencies and evidence for each repository, and the real payloads rendered in the
frontend components in a throwaway test (not kept: it embeds repository content).

**A pre-existing persistence defect was found and fixed.** Module-level variables have no symbol, so re-extracting a changed file
did not delete them: every rescan left another copy (CityMatch 299 and 304 rows for 245 distinct; ClubActivityManager 170 for 166).
The two CityMatch records first resolved differently (`rebound` instead of `untyped_receiver` for the same code) because of it. The
cleanup now deletes a file's variables with its other facts (regression test fails without the fix), the resolver ignores a
declaration stored twice, and the duplicate rows of the three approved repositories were removed (1, 54, 59) before they were
resolved again; afterwards both CityMatch records are identical. ClubActivityManager still holds 4 duplicate variable rows (not part of
the approved rescans); they do not change its stored results today.
