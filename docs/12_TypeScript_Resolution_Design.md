# TypeScript reference resolution (Step 3, T-phase)

Status: implemented and tested locally; Blind Tier B sample in `docs/13_TypeScript_Resolution_Evaluation.md` (121 correct, 0 wrong, 0 over-links, 5 missed; provisional); **not run on live
data** (no TypeScript repository is stored). Resolver version 1. Reuses the JavaScript resolver (doc 10) and the shared framework.

## 1. Design: a subclass of the JavaScript resolver

`TypeScriptResolver(JavaScriptResolver)` owns `files.language = typescript` (`.ts .tsx .mts .cts`; `.d.ts` files are TypeScript
files too). It replaces only the pieces that differ, through hooks added to the JavaScript classes (scopes, module index, import
resolver, call resolver, class graph); the JavaScript behaviour is unchanged (its gate, unit and mutation tests still pass).
Registry entry `typescript`; `app/resolution/typescript/{modules,scopes,classes,imports,calls,annotations,hierarchy,resolver}.py`.

## 2. What TypeScript adds

| Topic | Rule |
|---|---|
| Module resolution | the compiler's fixed order: `x.ts`, `x.tsx`, `x.d.ts`, then `x/index.*`: **not ambiguous** (unlike JavaScript's `.js`/`.jsx`); a written `.js/.jsx/.mjs/.cjs` extension names the `.ts/.tsx/.mts/.cts` file; path aliases (`@/`, tsconfig `paths`) stay UNRESOLVED `alias_unsupported`; JSON/CSS `asset_module` |
| Spaces | calls look in the VALUE space (interfaces and type aliases are not values: `interface Foo` next to `function Foo` is no clash); annotations look in the TYPE space (a `const`, parameter or function is not a type); a type-only import (`import type`) binds types only; a name that is both an interface and a value exports as the value |
| Overloads | signatures (`overload` tag) and their implementation are one declaration (functions, methods, namespace members) |
| Declared types | a receiver's class (or interface) comes from a parameter annotation, a variable annotation, a property declaration, a parameter property (`constructor(private repo: Repo)`), a function or method return annotation, or `as C`; the link is INFERRED with caveat `declared_type` (the value may be a subclass). `A \| null`, `A \| undefined`, `readonly A`, `A<T>` read as `A`; a union of classes is AMBIGUOUS `union_type` when each alternative has the member, one inherited definition otherwise a link, and UNRESOLVED `union_type` when an alternative lacks it or is not internal; `any`, `unknown`, primitives, arrays, intersections, function and object types, library types and type parameters give no type; a type parameter hides a class of the same name |
| Interfaces | a call through an interface-typed receiver links to the interface's method, INFERRED (`interface_dispatch`); interfaces `extends` chain; `implements` stores IMPLEMENTS edges, interface `extends` stores INHERITS |
| Namespaces, enums | `N.f()`, `N.Deep.g()` link to the namespace member; an enum member is a value |
| Expression forms | non-null `x!.m()`, `(x as T).m()`, call results `make().m()`, `this.get().load().m()` (each call's result typed by its return annotation) |
| Ambient code | `export declare function/class/const` are exports (extractor fix), `declare function` is a link target |

Everything else is as in doc 10: no block scopes, no object-literal or prototype members, no `f.call`, no library types, no
tsconfig/`package.json` maps; a name or member that cannot be proven is UNRESOLVED with a reason, never linked.

## 3. Extractor and persistence changes (parser version 3 for JavaScript and TypeScript)

* class fields declared in the class body (`private r: Repo;`, `x = new Y()`, `static s = ...`) are now stored as instance/class
  attributes with their annotations (the row mapper dropped them when no method assigned them);
* `export declare ...` is collected as an export;
* the benchmark harness treats `implements` entries as base sites after the `extends` ones.

## 4. Verification

| Check | Result |
|---|---|
| Tier A corpus | 14 fixtures, 363 labels: 9 are the JavaScript ESM fixtures re-written as `.ts` (same labels, same results: the TypeScript resolver does not regress the shared behaviour), 5 are new (`types`, `hierarchy_ts`, `modules_ts`, `misc`, `tsx`): 253 correct links (203 EXACT, 50 INFERRED), 0 wrong, 0 over-links, recall 96.6%, 4/4 ambiguity sets; 9 misses, all in the deferred ledger and unresolved |
| Deferred ledger | the JavaScript ones plus `type_alias` (the alias target is not in the stored facts), `getter_type`, `generic_bound` |
| Unit tests | `tests/unit/resolution/test_typescript.py` (annotations, module order, declared types, unions, spaces, overloads, return/cast/non-null, namespaces, interfaces and edges), extractor fact tests |
| Mutation check | 24 deliberate breakages of the TypeScript code, the TS extractor fix, the row mapper and the shared class chain: 4 first survived (type-only import in the value space, conflicting attribute declarations, namespace duplicates, an equivalent guard); 3 tests added, **all caught except one equivalent mutant** (a redundant guard whose removal changes nothing) |
| Differential | `tests/integration/test_resolution_incremental_ts.py`: 14 seeds of random edits equal a fresh full run; edges INHERITS, IMPLEMENTS and OVERRIDES stored; unchanged rescan writes nothing; a version bump re-resolves everything |

## 5. Limits

* A TypeScript layer contains only TypeScript files: a TypeScript file importing a JavaScript file of the same repository (or the
  reverse) reports `module_not_found`, because the other language's files are not in its layer. Mixed JS/TS repositories therefore
  lose those edges; a cross-language module index is future work.
* No `tsconfig` (paths, baseUrl, `rootDirs`), no `package.json` `exports`; type aliases, getter types and generic bounds are not
  followed; declaration merging of classes with namespaces is not handled; decorators are transparent; JSX typing of props is not used.
* The accuracy statement rests on doc 13 (provisional: model-agent labels). Tier A is same-author.
