# Java reference resolution (Step 3, Java phase)

Status: implemented and tested locally; blind Tier B sample in `docs/16_Java_Resolution_Evaluation.md` (84 correct, 0 wrong, 0 over-links, 10 missed; provisional); **not run on live
data** (no Java repository is stored). Resolver version 1, parser version 2 for Java. Built on the shared framework (doc 08); it
is a separate resolver, not a subclass of the JavaScript one: Java is statically typed, so the work is name lookup and overload
selection over declared types, not scope analysis.

## 1. Layout

`app/resolution/java/`: `names.py` (primitives, boxing, widening, `java.lang`, JDK roots, a small table of JDK supertypes and
`Object`/`Enum`/record members), `typeref.py` (reads type text: generics, arrays, varargs, annotations, `var`), `expr.py` (a small
parser for receiver expressions: calls, fields, indexing, casts, parentheses, `new`), `engine.py` (type-name lookup, supertypes,
members, overload selection), `calls.py`, `imports.py`, `hierarchy.py`, `resolver.py`. Registry entry `java`; the shared modules
name no language (a static test enforces it).

## 2. Semantics

| Topic | Rule |
|---|---|
| Type names | the compiler's order: type parameters, local classes, member types of the enclosing classes (and their supertypes), single-type imports, the same file, the same package, on-demand imports and `java.lang`. A single-type import shadows a same-package class; a same-package class shadows `java.lang` and an on-demand import. Two on-demand packages of the repository providing the name: AMBIGUOUS `multiple_providers`; one on-demand package outside the repository: EXTERNAL, INFERRED (`wildcard_import_assumed`); several: UNRESOLVED `wildcard_unknown` |
| Receivers | typed from explicit declarations: locals, parameters, fields (own, inherited, outer classes'), `this`, `super`, `X.class`, `new X()`, casts, call results through the method's declared return type, array elements, `System.out`. A local, parameter, field or lambda parameter hides a type of the same name |
| Overloads | the compiler's phases: arity (varargs last), then argument types with widening, boxing and unboxing, then most-specific. EXACT only when every argument type is known; when some are unknown and one overload remains the link is INFERRED (`overload_by_partial_types`); when several remain it is AMBIGUOUS `overloaded` with the finite candidate list |
| Members | own, then supertypes in the repository. A **private** member is not inherited (but a nested class sees its outer classes' private members). `Object`, `Enum` (`values`, `valueOf`, `ordinal`, ...) and record accessors are implicit members. Dynamic dispatch is not modelled: `x.m()` links to the declaration the compiler binds; overrides are OVERRIDES edges |
| Outside the repository | a call on a receiver whose declared type is a JDK or library class is EXTERNAL with qualname `fqn.method` (origin `stdlib` for `java.`, `javax.`, `jdk.`, `sun.`, else `third_party`). A class with a JDK supertype from the known table (`Exception`, `Thread`, ...) can still resolve names it declares or inherits inside the repository; any other outside supertype makes an unresolved unqualified name UNRESOLVED `external_base` |
| Assumptions (INFERRED) | a type-variable bound, `var` from a simple initializer, a partially typed argument list, a method reference, a PARTIAL file on the path, a name taken from the only on-demand import that can provide it |
| Not trusted (UNRESOLVED) | a call inside an anonymous class body (the body could declare any name: `unsupported_construct`), lambda parameters without a declared type and `var` from a complex initializer or a library return value (`untyped_receiver`), unlisted generic substitution |
| Imports | `import a.B;` the class (EXACT) or EXTERNAL; `a.B.C` the nested type; `import a.*;` of a repository package is UNRESOLVED `package_wildcard` (it binds many names, each use is resolved by the call links), of an outside package EXTERNAL; `import static a.B.m;` the method (several overloads: AMBIGUOUS `overloaded`), a static field (the class's file) or a nested type |
| Hierarchy | `extends` gives INHERITS, `implements` and an interface's `extends` of an interface IMPLEMENTS/INHERITS as written, an outside supertype EXTERNAL; OVERRIDES links a method to the nearest non-private, non-static method of a supertype with the same name, arity and erased parameter types |

New reason codes: `overloaded`, `package_wildcard`. Caveats: `overload_by_partial_types`, `wildcard_import_assumed`,
`static_wildcard_assumed`, `declared_type`-style notes in the evidence steps.

## 3. Extractor, persistence and framework changes

* Java extractor (parser version 2): lambda parameters shadow names inside the lambda (`lambda_params` on its calls, as for
  JavaScript); `<anonymous>` marks calls inside an anonymous class body; pattern variables (`instanceof T t`), typed lambda parameters and the locals of `static {}` / instance initializer blocks are
  recorded as variables; call arguments are kept as source text; `package` and `interfaces` are stored; **a field's `private`
  modifier is stored (`variables.extra.is_private`)**, found missing by mutation testing (section 4).
* Loader and layer: `File.package_name` / `module_name` reach the layer view (`FileFacts.package`), the module-independent shared
  types moved to `outcomes.py`.
* Shared framework (language-independent): two new resolver declarations.
  * `LanguageResolver.implicit_dependencies()` — files a file's results depend on without naming them in evidence. Java: every file
    of the same package and of each package imported on demand. The planner adds these edges, so a class added to or edited in a package
    re-resolves the files that can see it.
  * `LanguageResolver.path_set_sensitive` — adding or deleting any file re-resolves every file of the language (a deleted class leaves no
    trace to find its dependents by). Java sets it; Python, JavaScript and TypeScript do not (their names travel through imports, which the
    stage-A import pass already re-checks).

## 4. Verification

| Check | Result |
|---|---|
| Tier A corpus | 10 fixture groups, 24 files, 243 hand-written labels (166 internal, 52 external, 1 ambiguous, 24 unresolvable): **0 wrong, 0 over-links, 0 missed**; EXACT 155/155, INFERRED 11/11, external 52/52 with right origin. Name-only baseline on the same sites: precision 88.6 %, recall 65.5 %. The corpus and the resolver share one author: a regression gate, **not an accuracy figure** |
| Tests | `tests/unit/resolution/test_java.py` (40), `tests/unit/extractors/test_java_resolution_facts.py` (7), `tests/benchmarks/resolution/test_java_resolver_gate.py` (7; gate thresholds are the real corpus sizes) |
| Mutation check | 26 deliberate breakages of the resolver (overload phases, private inheritance, type-name order, wildcard handling, anonymous classes, hierarchy, imports). 11 were caught at once; 15 survived; tests were added for 10 and **21 of 26 are now caught**. One survivor exposed a real defect: a private field of a superclass was treated as inherited, because the extractor never stored field modifiers and the check read the owning class's modifiers instead (fixed: `is_private`). The 5 remaining survivors are redundant guards, not gaps: `most specific picks first` (the alternative equals the original for every reachable input), `incomplete supertypes ignored` (qualified implicit members are guarded twice), private and static methods excluded from OVERRIDES (the overridden side is filtered too), `this` in an anonymous class (caught earlier by the anonymous-body rule) |
| Differential | `tests/integration/test_resolution_incremental_java.py`: random edits (variants, partial files, additions, deletions, moves, same-package shadowing and ambiguity) equal a fresh full run after every step; 14 seeds in the suite, 60 seeds (360 steps) run once. This test found two incremental defects in the first version (see section 3): stale same-package links after a class was added, and stale base-type edges after a class was deleted |
| Local performance (synthetic, 600 files, 40,800 calls, one machine) | scan 29.3 s; full resolution 32.8 s (the same layered shape in JavaScript: 33.2 s); unchanged rescan 3.0 s; leaf edit 24.4 s of which resolution 8.1 s (100 of 600 files dirty, its package); hub edit 600 of 600 dirty |

## 5. Limits

* **Package-level re-resolution.** An edit re-resolves the whole package of the edited file and the packages that import it on
  demand, and adding or deleting a file re-resolves everything (section 3). Correct, but coarse: the synthetic hub edit above re-resolves
  every file. A finer rule needs the set of type names a file declared before and after the edit (backlog).
* Generics are erased: `List<Foo>.get(0).bar()` needs a substitution the resolver does not do (UNRESOLVED `untyped_receiver`); chained calls on
  library return values are the same. Lambda parameters without a declared type, `var` from a complex initializer, and method-reference targets on
  such receivers stay unresolved.
* Annotation processing is not seen: members generated by Lombok, MapStruct or similar are `member_not_found` or `external_base`.
* The package of a file is read from its `package` declaration, not from the directory; one source root per repository is assumed (multi-module
  builds with the same package in two modules look like one package).
* The JDK is a small built-in table (supertypes, `Object`, `Enum`, a few members); a JDK class not in it gives EXTERNAL for calls through it and no member check.
* Not run on live data. The Tier B figures in doc 16 are provisional (model-agent labels, one protocol).
