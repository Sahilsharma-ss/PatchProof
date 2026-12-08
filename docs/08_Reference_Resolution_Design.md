# Step 3: Reference Resolution — design (awaiting approval; no resolver code written)

Date: 2026-12-03 · Branch `feature/schema-v2` · Scope of this document: architecture, Python-first algorithm,
evidence model, persistence, invalidation, benchmark. Nothing here is implemented. Nothing was applied to
Supabase, the frontend is untouched, and no agent, PR-review or sandbox work is included.

Legend: **[verified]** = read in code or reproduced with a probe in this session. **[proposed]** = a design
choice for you to approve. **[unmeasured]** = no data yet; do not quote it as a result.

---

## 1. Assessment of existing infrastructure

### 1.1 What is already in place (and is good)

| Area | State | Evidence |
|---|---|---|
| Raw references | `function_calls` (call site facts: `called_name`, `receiver`, `call_kind`, `arguments`, `line_number`, `extra.{callee_expr, column, is_self_call, is_super_call, keyword_names, ...}`) and `imports` (`module_name`, `imported_name`, `alias`, `extra.{level, resolved_module, candidate_modules, scope, is_conditional, is_type_checking}`) | `row_mapper.py` **[verified]** |
| Resolution columns | `function_calls`: `target_symbol_id`, `resolution`, `resolution_method`, `candidate_count`. `imports`: `target_file_id`, `target_symbol_id`, `resolution`, `resolution_method`. `relationships`: `resolution`, `resolution_method`. Vocabulary `PENDING / EXACT / INFERRED / AMBIGUOUS / EXTERNAL / UNRESOLVED` in one place (`database/enums.py`) mirrored by CHECKs | models, `enums.py` **[verified]** |
| Work queue | Partial indexes `WHERE resolution = 'PENDING'` on calls and imports | models **[verified]** |
| Isolation | Composite FKs `(repo_id, x_id)`; `target_symbol_id` is an FK to `symbols(repo_id, symbol_id)`, so a link cannot leave its repository | models **[verified]** |
| Re-link on change | `_clear_file_children` resets inbound calls/imports of a rewritten file to `PENDING` and deletes derived edges touching it | `repository_persistence.py` **[verified]** |
| Views | `symbol_edges`, `file_dependencies`, `effective_files()`, `effective_symbols()`, `broken_call_references()`. They only read what a resolver would write; today they return nothing because nothing writes | `0002_effective_views.py` **[verified]** |
| Retrieval | `RawCall`/`RawImport` expose `resolution`, `resolved`, `resolution_method`, `candidate_count`. `resolved` is true only for `EXACT`/`INFERRED` **and** a stored target. Name-only call sites are labelled `NAME_ONLY` and never called "callers". Summary already reports `calls_by_resolution` / `imports_by_resolution` | `retrieval/schemas.py`, `queries/references.py` **[verified]** |
| Layer seam | `layer_files(scope)` is the single place a PR scope will swap in `effective_files()` | `retrieval/scope.py` **[verified]** |
| Scan lifecycle | One transaction per scan; `scans.calls_resolved/unresolved` columns exist but are never filled | `parse_stage.py`, `snapshot.py` **[verified]** |
| Frontend | Already renders "Raw · pending", "Resolved (...)", "Ambiguous", "External", "Unresolved" from backend flags; it infers nothing | doc 07 |

### 1.2 What is missing or wrong for resolution (findings)

1. **No resolver, no module index, no per-snapshot namespace.** Every one of the live rows is `PENDING`
   (CityMatch 376 calls, ClubActivityManager 413, ShapesDemo 16; doc 07).
2. **No place to store evidence.** There is `resolution_method varchar(50)` and a count, nothing else. Ambiguity
   candidates cannot be stored at all, so "ambiguous" would be a bare word.
3. **`relationships` cannot hold an external or unresolved target**: its CHECK requires both endpoints
   (`valid_relationship_endpoints`). External/unresolved base classes therefore need another home (§8.4).
4. **Invalidation is too narrow (a correctness gap against principle 10).** `_clear_file_children` only resets rows
   whose *target* lives in the rewritten file. It misses (a) rows that were `EXTERNAL`/`UNRESOLVED`/`AMBIGUOUS`
   and would now resolve because a definition or module appeared (negative lookups), and (b) rows whose
   resolution passed *through* the rewritten file without ending in it, e.g. `x.m()` resolved to
   `GrandBase.m` via `Base`, where only `Base` (in the rewritten file) changed its base list. Such rows would
   keep a stale `EXACT` link. **[verified by reading the code]**; §9 fixes it.
5. **A parser improvement does not reach already-stored files** (unchanged content hash is skipped; no
   parser-version marker, doc 03 §12.1). Any extractor fix required below needs this marker, otherwise stored
   data silently stays on the old behaviour.
6. **`base_extractor.py` mentions a `dependency_resolver.py` that does not exist.** Stale comment; the design
   below replaces that idea.
7. **Python test data is almost non-existent.** The whole local workspace holds four small Python files
   (AskMyDOC 2, ClubActivityManager 2); the live repositories are JS. "Validate its accuracy" therefore needs
   a corpus decision (§14, D10); the live data cannot validate a Python resolver.

### 1.3 Python extractor: what it captures (probed)

I ran the extractor on a purpose-built probe (nested function, closure, static/class methods, `super()`,
constructor, typed parameter, instance attribute, lambda, comprehension, aliased/relative/conditional imports,
`import a.b.c`, a rebound name). Findings:

* **Source layout is guessed.** `ParserManager` constructs `PythonExtractor(repo_root=...)` without
  `source_roots`, so `src/pkg/core.py` gets `module_name = "src.pkg.core"` and relative imports resolve to
  `src.pkg.*`. A caller's `from pkg.core import X` then matches nothing. The resolver must derive module
  names itself from file paths (§4.2). **[verified]**
* **Calls inside lambda bodies are never extracted** (`f = lambda q: q.bar()`, `cb = lambda: top()`,
  a lambda used as a default value). `_walk_scope` yields the `Lambda` node but does not enter its body, and
  no symbol is created for it. This is a raw-fact recall bug, not a resolver problem. **[verified]**
* **Writes through `global X` / `nonlocal X` are not recorded anywhere** (`_bind` returns early). A module
  function `handler` that is rebound by `global handler; handler = other` looks like a single definition. The
  resolver would link `handler()` to the wrong function. **[verified in code]**
* Calls inside nested functions belong to the nested function's own symbol; calls in a class body belong to
  the class symbol; module-level calls have `source_symbol_id = NULL`; comprehension calls belong to the
  enclosing function. **[verified]**
* `super().m()` is recorded as one call with `is_super_call = True` **plus** a separate call named `super`.
  `cls()` in a classmethod is recorded as a plain NAME call `cls`. **[verified]**
* Decorators and default values are evaluated in the enclosing scope and their calls are attributed there.
  **[verified]**
* Persisted: parameters with `type_hint`, `kind`, `position`; `symbols.return_type`; `extra.base_classes`
  (source text of each base), `extra.decorators`, `extra.tags` (`staticmethod`, `classmethod`, `property`,
  `abstract`, `nested`, ...), `free_names`, `free_name_kinds`, `accessed_attributes`;
  variables with `scope`, `kind`, `type_hint`, `extra.value` (source text capped at 300 characters),
  `extra.defined_in`; instance attributes `self.x = ...` as variables of the method with scope `INSTANCE`.
  `files.extra.exports` (`__all__`, only when a literal list). **[verified]**
* Not persisted: `class_keywords` (metaclass), `global_declarations`, `nonlocal_declarations`.
  **[verified]** `global_declarations` is needed to reason about writes (see above).
* `free_name_kinds` is flow-insensitive and treats lambda parameters as free names, so it is a hint, not an
  authority. The resolver must do its own scope lookup. **[verified by code reading]**
* `_BUILTIN_NAMES` is `dir(builtins)` of the server's own Python, so builtin classification depends on the
  server version. **[verified]**
* A syntax-error file is `PARTIAL` (offending lines blanked, line numbers kept) or `FAILED` (nothing).
  In my probe the line `from .util import helper, *` (invalid Python) was dropped, and `helper` then showed
  up as a module-level definition only, i.e. recovery silently removes bindings. **[verified]**

### 1.4 Capability classification (Python)

Categories: **A** = reliably resolvable with existing metadata; **B** = resolvable with additional static
analysis in the resolver (no extractor change); **C** = requires extractor improvement first; **D** = cannot be
resolved reliably by static analysis. "Status" is the best status the design allows, not a promise.

| # | Capability | Cat. | Best status | Notes |
|---|---|---|---|---|
| 1 | Local function call `f()` inside the defining function's module, single definition | A | EXACT | symbols + variables + imports prove a unique binding; needs the scope rules of §5 |
| 2 | Function defined in the same module, called from another function | A | EXACT | module scope lookup; any second binding of the name (assignment, import, conditional def) → not EXACT |
| 3 | Cross-module call via `from m import f` | A | EXACT | needs the resolver-side module index (§4.2), not the extractor's `module_name` |
| 4 | Cross-module call via `import m; m.f()` / `import a.b.c; a.b.c.f()` | A | EXACT | longest-prefix match on the module index |
| 5 | Absolute imports | A | EXACT / AMBIGUOUS | ambiguous when several source roots contain the module |
| 6 | Relative imports | A | EXACT | pure path arithmetic from the file path; extractor value is not trusted |
| 7 | Aliased imports (`as`) | A | EXACT | `alias` stored per name |
| 8 | Nested scopes / closures (read of enclosing function's name) | A | EXACT | parent chain via `parent_symbol_id`; class scopes are skipped for nested code |
| 9 | `global` / `nonlocal` reads | A | EXACT | resolution goes to the declared scope |
| 10 | `global`/`nonlocal` **writes** that rebind a name | **C** | – | writes are dropped by the extractor; until fixed, a function that is rebound this way must not be EXACT (§12) |
| 11 | Calls inside **lambda** bodies | **C** | – | not extracted at all |
| 12 | `self.m()` / `cls.m()` where `m` is in the enclosing class or its resolved bases | B | INFERRED | needs MRO; dispatch may reach a subclass override (D2) |
| 13 | `staticmethod` / `classmethod` through the class name `C.m()` | A | EXACT | tags exist |
| 14 | `cls(...)` in a classmethod | B | INFERRED | constructor of enclosing class (could be a subclass) |
| 15 | Constructor calls `C(...)` | A | EXACT (class) | target is the class symbol; its `__init__` found via MRO goes in the evidence (D1) |
| 16 | `super().m()` | B | INFERRED | next class in MRO after the current class; needs a fully known MRO |
| 17 | Method call on a locally instantiated object `o = C(); o.m()` | B | INFERRED | every binding of `o` in that scope must be a constructor of the same class; flow-insensitive |
| 18 | Method call on an annotated parameter/variable `x: C` | B | INFERRED | annotations are not enforced at runtime |
| 19 | `self.attr.m()` where `self.attr = C()` in every assignment | B | INFERRED | all assignments must agree |
| 20 | Inherited methods | B | INFERRED | MRO over resolved bases; any unresolved base → unknown |
| 21 | Built-in functions | A | EXTERNAL (builtin) | only if no shadowing binding and no unverifiable wildcard import; depends on server Python version (D12) |
| 22 | External packages / stdlib | A | EXTERNAL | root module not in the repository's module index; `sys.stdlib_module_names` distinguishes stdlib |
| 23 | Wildcard import from an internal module | B | EXACT / AMBIGUOUS | module namespace + `__all__`; ambiguous if two star-imports provide the name |
| 24 | Wildcard import from external module | D | UNRESOLVED | names unknowable without executing/typing the library |
| 25 | Re-export chains (`__init__.py` re-exports) | B | EXACT | follow import chain, depth-limited, cycle → UNRESOLVED |
| 26 | Decorated functions | B | EXACT target + caveat | known-transparent decorators (`staticmethod`, `classmethod`, `property`, `functools.wraps`-style) keep EXACT; unknown decorators cap at INFERRED (a decorator can replace the callable) |
| 27 | Duplicate/conditional definitions of one name | B | AMBIGUOUS | all definitions listed as candidates |
| 28 | Untyped receiver `x.m()`, `x` a plain parameter | D | UNRESOLVED | duck typing; matching `m` by name is forbidden |
| 29 | `getattr`, `setattr`, `importlib.import_module`, `globals()[n]`, `eval`, monkeypatching, descriptors, `__getattr__` | D | UNRESOLVED (`dynamic`) | recorded with a reason, never guessed |
| 30 | Return values of calls `f().m()` | B/D | INFERRED via return annotation only | unannotated → UNRESOLVED |
| 31 | `.pyi` stubs next to `.py` | B | – | prefer `.py`; stubs only when alone; both counted as one module |
| 32 | Non-call references (function passed as callback, annotations, attribute reads) | **C** | – | not raw references today; out of Step 3 scope (D13) |

Counts of the 32 rows: A = 13, B = 12, B/D (row 30) = 1, C = 3, D = 3. These are my judgement of what is
*possible*; the benchmark (§14) measures how much is *achieved*.

---

## 2. Reference resolution architecture

```
            scan commits facts (files, symbols, calls, imports, variables, parameters)
                                      │
                       ┌──────────────▼──────────────┐
                       │ 1. DIRTY-SET PLANNER         │  which files' references must be (re)resolved (§9)
                       └──────────────┬──────────────┘
                       ┌──────────────▼──────────────┐
                       │ 2. LAYER VIEW LOADER         │  bulk-read the layer's facts into memory,
                       │    (snapshot-scoped, read)   │  one query per table, per language
                       └──────────────┬──────────────┘
                       ┌──────────────▼──────────────┐
                       │ 3. LANGUAGE RESOLVER         │  pure function: (LayerView, reference) -> Resolution
                       │   PythonResolver (Step 3)    │  no DB, no I/O, no execution of repo code
                       │   JS / TS / Java later       │
                       └──────────────┬──────────────┘
                       ┌──────────────▼──────────────┐
                       │ 4. SINK                      │  validates invariants, bulk-writes results,
                       │    (snapshot-scoped, write)  │  evidence, candidates, coverage; same transaction
                       └─────────────────────────────┘
```

Design rules:

* **The resolver is a pure library** over an immutable in-memory `LayerView`. Loading and persisting are
  separate (the same split as parser → mapper → persistence). Unit tests need no database.
* **Layer view = (repo_id, snapshot_id, language)** plus, for a future PR layer, the base layer. Every lookup
  goes through the view; nothing holds a bare repository id. Isolation is structural: the view only contains
  rows loaded for that scope, and the sink refuses to write a row whose `repo_id`/`snapshot_id` is not the
  view's.
* **A reference is never resolved by name alone.** The resolver may only reach a symbol through a *proof
  path* (scope chain, import binding, module index, proven class hierarchy, declared type). A name match is
  only the final step inside a path whose earlier steps are proven (e.g. "method `step` in the proven MRO of
  proven class `Base`").
* **Raw reference rows are never changed or deleted by the resolver.** It only fills the resolution columns.
* **Evidence travels with the result.** The sink rejects a result without evidence.
* **Incremental by construction.** The planner produces a dirty set of files; the resolver resolves only the
  references in those files, reading the (already-resolved) namespaces of their dependencies.

---

## 3. Language-independent abstractions

Defined once, used by every language resolver; Python fills them first.

```python
Language        # "python" | "javascript" | "typescript" | "java"
LayerView       # immutable snapshot of one layer: files, symbols (tree), imports, variables, parameters, calls
FileFacts       # path, language, parse_status (PARSED|PARTIAL|FAILED), module names, is_test, exports
SymbolFacts     # id, qualified_name, type, parent, file, tags, bases, decorators, params, return_type
ReferenceKind   # CALL | IMPORT | BASE_CLASS | (later: REFERENCE, TESTS)
Reference       # the raw row: id, kind, source file/symbol, text (callee_expr, receiver, module, name), line, flags

Binding         # what a name means inside a scope:
                #   ModuleBinding(file)            SymbolBinding(symbol)
                #   ExternalBinding(module, qualname, origin: stdlib|third_party|builtin)
                #   InstanceBinding(class)         # value known to be an instance of a class
                #   UnknownBinding(reason)         # parameter, loop var, rebinding, dynamic, ...
                #   AmbiguousBinding([Binding])    # a finite set of proven alternatives

Resolution(
    status,            # EXACT | INFERRED | AMBIGUOUS | EXTERNAL | UNRESOLVED
    target,            # symbol_id (calls/bases) or file_id (+ optional symbol_id) for imports; None unless EXACT/INFERRED
    method,            # controlled vocabulary (§7)
    evidence,          # ordered proof steps + caveats (§7)
    candidates,        # for AMBIGUOUS: proven alternatives, capped
    reason_code,       # for UNRESOLVED/AMBIGUOUS: why (§6)
    consulted_files,   # file ids read to decide this (used for tests and diagnostics, §9)
)

class LanguageResolver(Protocol):
    language: str
    version: int                                   # bump when behaviour changes -> re-resolve (§9)
    def module_index(self, view) -> ModuleIndex
    def resolve_imports(self, view, files) -> list[Resolution]
    def resolve_calls(self, view, files) -> list[Resolution]
    def resolve_hierarchy(self, view, files) -> list[HierarchyEdge | ExternalBase]
```

What is language-specific and therefore *not* abstracted: how module names map to files (Python dotted paths vs
JS relative paths + `package.json`/`tsconfig` vs Java packages), scoping rules, what "exported" means, how a
receiver's type is known. The shared parts are the data model, the status semantics, the evidence format, the
sink, the planner and the benchmark harness. This follows the extractor contract ("a language is one class plus
a registry line"): a resolver is one class plus a registry line.

---

## 4. Proposed Python resolution algorithm

### 4.1 Inputs per file (all already persisted unless marked)

symbols (qualified name, parent chain, type, tags, decorators, bases, return type) · parameters (name, kind,
annotation) · variables (name, scope, kind, annotation, value text, `defined_in`) · imports (with `scope`,
`level`, flags) · `files.extra.exports` · file `parse_status`. Marked changes: `global_declarations`,
global/nonlocal writes, lambda calls (§12).

### 4.2 Stage 1 — Module index (per snapshot, language `python`)

For each `.py`/`.pyi` file compute its dotted names relative to every plausible **import root**:

* Package base: walk up while the directory contains `__init__.py`; the first directory without one is that
  file's base. Namespace packages (no `__init__.py`) are supported by treating every directory as a package
  when no `__init__.py` exists anywhere above.
* Import roots of the repository = `{repo root}` ∪ `{ bases above}` ∪ roots declared in `pyproject.toml`
  (`[tool.setuptools] package-dir`, `[tool.pytest.ini_options] pythonpath`) or `setup.cfg`, **read as static
  text** (TOML/INI parse, no execution). [proposed; D9]
* A module name may therefore map to several files (e.g. `utils` → `src/utils.py` and `tests/utils.py`). The
  index stores *all* of them; the lookup decides (below).
* `foo/__init__.py` is module `foo`; `foo.py` and `foo/__init__.py` both present → ambiguous module (Python
  prefers the package; the resolver records the tie instead of silently picking).
* `.py` wins over `.pyi` for the same name; a stub alone is used and flagged.

Relative imports never use the index of roots: `level`, the importing file's path and `is __init__` give the
package by path arithmetic (the extractor's `resolved_module` is **not** trusted because it depends on the
unconfigured `source_roots`). Going above the repository root → `UNRESOLVED(relative_beyond_root)`.

Lookup `find_module(name, from_file)`:
1. exact name across roots → one file: found; several files: if the importing file's own base root contains one,
   prefer it with method `own_root`; otherwise `AMBIGUOUS` with all candidates.
2. none: if the first component is `sys.stdlib_module_names` → `EXTERNAL(stdlib)`; else if it is declared as a
   dependency or simply absent from the repository → `EXTERNAL(third_party)`; the evidence states which test
   decided it ("no file in the snapshot provides this module").
3. Absence is only trusted when the repository's Python files are all `PARSED`/known: a missing module could
   be a `FAILED` file that exists but has no module facts. `FAILED` files are still indexed by *path*, so the
   module exists; its contents are unknown (→ `UNRESOLVED(module_failed)` for member lookups).

### 4.3 Stage 2 — Import resolution (per import row)

Output per row: `target_file_id` (the module), `target_symbol_id` (the imported member, if it is one),
`resolution`, evidence. Rules:

* `import a.b.c` → module `a.b.c` found: bind the first segment `a` in the importing scope to module `a`
  (its package `__init__`), keep `a.b.c` in the evidence. `import a.b.c as x` → bind `x` to `a.b.c`.
* `from m import n [as alias]` → locate module `m`. Then, **in this order** (Python's own order):
  1. `n` is a member of `m`'s namespace (a definition, a variable, or an imported/re-exported name; follow
     chains up to depth 8 with a visited set) → `target_symbol_id`.
  2. `n` is a submodule `m.n` → `target_file_id` = that file, no symbol.
  3. both exist → member wins, submodule listed as a caveat.
  4. neither → `UNRESOLVED(member_not_found)`, but only if `m` is complete (`PARSED`); a `PARTIAL`/`FAILED`
     `m` gives `UNRESOLVED(module_incomplete)`.
* `from m import *` → bind every name in `m`'s `__all__` (or its non-underscore namespace when no literal
  `__all__`); `m` external or incomplete → record `WILDCARD_UNKNOWN` on the file's scope: later name lookups
  that fall through to this point become `UNRESOLVED(wildcard_unknown)` instead of `builtin`/`not found`.
* Imports under `if TYPE_CHECKING` bind names **for annotations only**; they are never used to resolve calls
  (evidence `type_checking_only`), unless the same name is also imported at runtime.
* `try: import x / except ImportError: import y as x` → two imports bind `x`; both conditional. If both
  resolve to the same module: that module with caveat `conditional`; otherwise `AMBIGUOUS`.
* Function-local imports (`scope` = a symbol's qualified name) bind only in that function.

Each import row gets its own resolution (`EXACT` / `AMBIGUOUS` / `EXTERNAL` / `UNRESOLVED`). `INFERRED` is not
used for imports in v1.

### 4.4 Stage 3 — Namespaces and class hierarchy

* **Scope tree** per file from `parent_symbol_id`: module → (class | function)*. Each scope has *bindings*:
  child definitions (def/class), imports with that `scope`, variables of that scope, parameters (function
  scopes). A name with **more than one** binding in one scope is a `AmbiguousBinding` when all are
  definitions/imports with known targets, and an `UnknownBinding(rebound)` when any is an arbitrary
  assignment (`helper = decorate(helper)` in my probe).
* Class bodies: names are visible to code in the class body but **not** to methods or nested functions (Python
  rule); the lookup skips class scopes when walking outward from a function.
* **Base classes** (`extra.base_classes`, source text) are evaluated in the *enclosing* scope of the class:
  parse the text (`ast.parse(..., mode="eval")`, parsing only), accept `Name` and dotted `Attribute` chains,
  resolve with the same lookup as any name. `Generic[T]`, `Protocol`, call expressions and subscripts →
  the subscripted/called part is recorded as `UNKNOWN` base; metaclass is out of scope.
* **MRO**: C3 linearization over resolved bases. Result states: `COMPLETE` (all bases internal and resolved),
  `PARTIAL_EXTERNAL` (some base is external such as `Exception` or `models.Model` — attributes found *before*
  the external base in the MRO remain provable; names not found internally are `UNRESOLVED(external_base)`,
  because the external base may define them), `UNKNOWN` (an unresolved base) and `CYCLIC`/`INCONSISTENT`
  (C3 failure → no claims).
* Derived symbol edges: `INHERITS` (internal base) and `OVERRIDES` (a method whose name also exists in a
  *proven* ancestor). `OVERRIDES` uses a name match only **inside** an already proven hierarchy, which is the
  evidence, not a guess.

### 4.5 Stage 4 — Call resolution (per call row)

The resolver parses `callee_expr`/`receiver` text (parsing only) and evaluates the receiver to a static value:
`Module`, `Class`, `Instance(Class)`, `External(path)`, `Function`, or `Unknown(reason)`.

| `call_kind` | Procedure |
|---|---|
| NAME `f(...)` | LEGB walk from the call's scope outward (function scopes, skipping class scopes for nested code; module; builtins). The first scope that binds the name decides. Binding = def/class → `EXACT` (class → constructor, §4.6); import → follow the import result; unique alias assignment `g = f` where the value is a single resolvable name → follow with `INFERRED`; parameter / loop variable / `with`/`except` target / other assignment → `UNRESOLVED(callable_value)`; ambiguous set → `AMBIGUOUS`; not bound anywhere → builtin (`EXTERNAL(builtin)`) unless a wildcard-unknown applies → `UNRESOLVED(wildcard_unknown)`; not bound and not builtin → `UNRESOLVED(name_not_found)` |
| ATTRIBUTE `r.m(...)` | evaluate `r`: `Module` → member lookup in that module's namespace (`EXACT`); `Class` → class attribute in MRO (`EXACT` if found in the named class chain without needing instance type, e.g. static/class method); `Instance(C)` → method in `C`'s MRO (`INFERRED`); `External` → `EXTERNAL` with the dotted external path; `self`/`cls` (is_self_call or first parameter) → the enclosing class (`INFERRED`, §4.6); `Unknown` → `UNRESOLVED` with the reason of the receiver |
| `super().m(...)` | `is_super_call`; next class after the enclosing class in its MRO that provides `m`; MRO not `COMPLETE` → `UNRESOLVED(mro_incomplete)` |
| DYNAMIC `f()()`, `a[0]()` | `UNRESOLVED(dynamic_callee)` |

Receiver value inference ("object type inference where statically justified"), flow-insensitive and
deliberately small:

* `x = C(...)` where `C` resolves to a class: `Instance(C)`.
* `x: C`/parameter annotation `C` (also string annotations, `Optional[C]` → `C` with caveat `optional`,
  `C | None` likewise): `Instance(C)`; a union of two internal classes → `AmbiguousBinding`.
* `self.a = C(...)` for **every** assignment to `self.a` across the class's methods: `Instance(C)`; any
  assignment of a different kind → unknown.
* Every binding of the name in the scope must agree; one disagreeing or unparseable binding makes it unknown.
  Value text cut at 300 characters is unparseable → unknown.
* No call-return inference except an explicit return annotation on a resolved function (`-> C`).
* No inference from method names, argument counts or attribute usage.

### 4.6 Special cases

* **Constructor** `C(...)`: target is the **class symbol** (D1); evidence records `init_symbol_id` (found by
  MRO) or `no_explicit_init`. A class decorated with `@dataclass`/similar still resolves to the class.
* **`self`/`cls`**: the receiver name is the first positional parameter of a method (not a staticmethod). The
  call target is looked up in the MRO of the *enclosing class*. Status `INFERRED` because the runtime object
  may be a subclass (D2). Evidence lists `overridden_in` (subclasses that override the method, if proven by
  `OVERRIDES` edges) so impact analysis can include them.
* **Decorators**: a decorator from the known-transparent list keeps `EXACT`; any other decorator is a caveat
  `decorated:<text>` and caps the status at `INFERRED`. `@property` access is an attribute, not a call: not a
  raw reference (§12).
* **Calls inside `PARTIAL` files**: capped at `INFERRED` with caveat `partial_file` (recovered symbols may be
  wrong). **`FAILED` files** contribute no references and no members.

### 4.7 Stage 5 — Hierarchy, then write

After calls: write `INHERITS`/`OVERRIDES` edges (internal) and base-class records for external/unresolved
bases (§8.4). Compute and store per-scan coverage counters.

---

## 5. Resolution stages and precedence rules

Stage order is fixed because later stages consume earlier results: **module index → imports → scope bindings →
class hierarchy → calls → derived edges**. Calls within a file may depend on imports of the same and other
files, so imports of the whole dirty closure are done first, then hierarchy, then calls.

Precedence inside the name lookup (first applicable wins; a tie is `AMBIGUOUS`, never an arbitrary pick):

1. Names bound in the innermost enclosing *function* scopes (parameters, local definitions, locals,
   function-local imports), honouring `global`/`nonlocal` declarations, which redirect to the declared scope.
2. Class body scope, only for code directly in the class body.
3. Module scope: definitions, runtime imports, variables, in-module star-imports.
4. `from x import *` providers (internal, with proven namespaces).
5. Builtins (only when nothing above can supply the name, §4.5).
6. Otherwise `UNRESOLVED(name_not_found)`.

Within one scope, if multiple bindings exist: all are definitions/imports with known targets → `AMBIGUOUS`; any
other kind of binding → `UNRESOLVED(rebound)`.

For imports: relative by path arithmetic > absolute with unique module > absolute with own-root preference >
`AMBIGUOUS`; member over submodule (Python's order).

For attributes: instance attributes assigned in methods are *not* looked up when a class attribute of the same
name is a method (descriptor semantics are not modelled: caveat `shadowing_possible` → `INFERRED` at most).

---

## 6. Resolution status semantics

| Status | Meaning (contract) | Target stored? | Counts toward "resolved" in the API? |
|---|---|---|---|
| `PENDING` | Not attempted for this version of the facts/resolver | no | no |
| `EXACT` | A **proof path** of deterministic lookups ends at exactly one internal symbol/file; every file consulted is `PARSED`; no typing assumption was needed | **yes** | yes |
| `INFERRED` | One internal target, but the path relies on an assumption listed in `evidence.caveats` (declared type, single-assignment agreement, class hierarchy / possible override, `PARTIAL` file, unknown decorator) | **yes** | yes (always shown with its caveats) |
| `AMBIGUOUS` | A finite set of proven alternatives (conditional definitions, two source roots, two star-import providers, a union annotation). None is linked | **no**; candidates stored | no |
| `EXTERNAL` | The reference provably leaves the repository (builtin, stdlib, third party). `evidence.external` has module, qualified path, origin | no | no (classified, not "resolved") |
| `UNRESOLVED` | The resolver ran and could not decide. `reason_code` says why. Includes dynamic behaviour and incomplete data | no | no |

DB invariants (proposed CHECKs, §8): `EXACT`/`INFERRED` ⇒ target present; every other status ⇒ no target.
This makes "a link exists only if it is resolved" a database rule (principle 1 and 2).

`reason_code` vocabulary (UNRESOLVED/AMBIGUOUS), stored so coverage can be broken down:
`dynamic_callee`, `untyped_receiver`, `callable_value`, `rebound`, `name_not_found`, `member_not_found`,
`module_incomplete`, `module_failed`, `partial_file`, `wildcard_unknown`, `external_base`, `mro_incomplete`,
`relative_beyond_root`, `import_unresolved` (the name is bound by an import that did not resolve), `cycle`, `depth_limit`, `conditional_definitions`, `multiple_roots`, `multiple_providers`,
`union_type`, `unsupported_construct`, `unparseable_expression`.

`UNRESOLVED` caused by incomplete data (`partial_file`, `module_failed`, `module_incomplete`) is reported as
a separate line in coverage: "unresolved because the data is incomplete" is a different problem from "dynamic".

---

## 7. Evidence and confidence representation

**Confidence = status.** I do not propose a numeric score: with a few hundred labelled sites a probability
would be false precision. The benchmark reports measured precision per status instead (§14); the API can show
the measured number next to the label once it exists.

Evidence is a compact JSONB document stored on the reference row (D4):

```json
{
  "v": 1,
  "method": "import_from",
  "steps": [
    {"k": "scope",   "scope": "Engine.go", "name": "helper", "bound_in": "module", "line": 5},
    {"k": "import",  "import_id": "…", "module": "pkg.util", "name": "helper"},
    {"k": "module",  "file": "src/pkg/util.py", "via": "root:src"},
    {"k": "member",  "qualified_name": "helper", "line": 3}
  ],
  "caveats": ["decorated:cache"],
  "candidates": [],
  "reason": null,
  "external": null,
  "target_key": {"path": "src/pkg/util.py", "qualified_name": "helper"},
  "completeness": {"consulted_files": 3, "incomplete": []}
}
```

* `steps` ordered, each step cites a stored fact (row id or path + line) so a human can re-check it; capped at
  12 steps and ~2 KB per row (excess steps are summarised, flagged `truncated`).
* `method` from a controlled vocabulary (stored in `resolution_method`, queryable): `local_def`,
  `enclosing_def`, `module_def`, `import_from`, `import_module`, `import_alias`, `module_attr`, `reexport`,
  `wildcard_internal`, `static_class_call`, `constructor`, `self_method`, `cls_method`, `super_method`,
  `inherited_method`, `receiver_assignment`, `receiver_annotation`, `instance_attribute`, `alias_assignment`,
  `builtin`, `stdlib`, `third_party`.
* `target_key` = `(file_path, qualified_name)` of the target: layer-independent, so a PR layer can map a MAIN
  result onto its own symbols (doc 03 §3). Symbol ids die with a layer; this key does not.
* No source code is stored in evidence (the DB stores no code, doc 03); only paths, names, lines.
* `resolver_version` (smallint) and `resolved_at` are stored per row so an upgrade of the resolver can
  re-resolve exactly the outdated rows.

---

## 8. Database persistence strategy

Proposed migration `0006_reference_resolution` (**drafted only after approval; not applied to Supabase**).

### 8.1 Columns

| Table | Add |
|---|---|
| `function_calls` | `evidence jsonb`, `reason_code varchar(40)`, `resolver_version smallint`, `resolved_at timestamptz` |
| `imports` | same, plus `candidate_count int` (calls already have it) |
| `relationships` | `evidence jsonb`, `resolver_version smallint` |
| `files` | `parser_version smallint` (re-extract unchanged files after an extractor fix; §12) |

### 8.2 Invariant CHECKs

`function_calls`: `(resolution IN ('EXACT','INFERRED')) = (target_symbol_id IS NOT NULL)`; evidence (a JSON object) required when
`resolution <> 'PENDING'`. `imports`: `(resolution IN ('EXACT','INFERRED')) = (target_file_id IS NOT NULL OR
target_symbol_id IS NOT NULL)`. These make a wrong state unrepresentable instead of relying on code review.
Adding a CHECK on a table with existing `PENDING` rows is safe because `PENDING` satisfies both sides.

### 8.3 Candidates (D5)

`reference_candidates(repo_id, ref_kind, ref_id, candidate_symbol_id nullable, candidate_file_id nullable, rank,
reason)` with composite FKs `ON DELETE CASCADE` to symbols/files, index on the candidate columns. Needed so
"possible callers of X" can be queried; JSON-only candidates would make that a full scan. Capped at 10 per
reference (`candidate_count` keeps the true number).

### 8.4 Derived edges and external bases

* Internal `INHERITS` / `OVERRIDES` → `relationships` (existing unique indexes make re-runs idempotent).
* External or unresolved base class (`Exception`, `models.Model`): cannot go in `relationships` (CHECK needs both
  endpoints). Stored in `unresolved_references` (`reference_type = 'BASE_CLASS'`, status `EXTERNAL`/`UNRESOLVED`),
  replaced wholesale per class on each resolve. No new table.
* `unresolved_references` rows created by the parser for free names stay; the resolver only updates their
  `resolution_status` when a call result settles the same name (optional, low priority).

### 8.5 Write path

* The sink diffs old vs new result in memory and writes only changed rows (`UPDATE … FROM (VALUES …)` or
  `executemany` over `unnest` arrays), because each statement costs ~70 ms on Supabase (doc 07).
* Candidates and relationships: delete-then-insert per file in the dirty set.
* Counters: fill the existing `scans.calls_resolved / calls_unresolved` and add a coverage JSON to the scan row
  (or reuse `error_message` only for failures; a `resolution_stats jsonb` column on `scans` is proposed).
* Same transaction as the scan (D3): the published snapshot never contains facts without their resolution
  state, and a resolver crash does not corrupt it (see D3 for the failure policy).

---

## 9. Incremental resolution and invalidation strategy

### 9.1 Why a file-level reverse-dependency closure

Every reference's decision depends only on: its own file, files reached through the import graph from it
(modules, re-exports, base classes, wildcard providers), and the module index. So *the files whose references
can change when file set C changes* are exactly:

```
D = C
  ∪ reverse-transitive closure of C over  imports.target_file_id   (who imports C, who imports those, ...)
  ∪ files with an import/relationship that was not EXACT/INFERRED and whose candidate_modules/names
    match a module added or removed in C                           (negative lookups)
```

This is sound (never misses an affected row) and simple. It is also *conservative*: it re-resolves whole files,
and `utils`-like hub modules pull in many files. That is acceptable at demo scale; the optimisation (stop
propagating through a file whose exported-namespace and class-hierarchy fingerprint did not change) is listed as
future work, not required for correctness. **[unmeasured: dirty-set sizes on real repositories.]**

### 9.2 Triggers and actions

| Event | Action |
|---|---|
| File added / modified / deleted | existing `_clear_file_children` resets inbound targets; **new**: planner computes D (§9.1) and sets every reference in D to `PENDING`, then resolves D |
| Module index changes (a `.py` file added/removed/moved, `__init__.py` appears, root config changes) | recompute the module index fingerprint; if it changed, re-resolve **all imports of the language** (cheap, O(imports)), and re-resolve every file whose import outcome changed, then their closure |
| `resolver_version` bumped | all rows with an older version → `PENDING` |
| `parser_version` bumped | files with an older version are re-extracted even if their hash is unchanged; then as "modified" |
| Failed/partial status of a file changes | counted as a content change of that file |
| Scan fails | transaction rolls back; previous resolution state remains (same as today for facts) |

Required change to persistence: `PersistStats` must also return the changed file ids and, for deleted files, their
module names (the file row is gone afterwards). No other change to the parse path.

### 9.3 Idempotence and equivalence

* Running the resolver twice on an unchanged snapshot must change zero rows (diff in the sink; asserted in tests).
* **Incremental result ≡ full re-resolution** for any edit sequence: tested differentially (§15). This is the
  main guard against invalidation bugs.

---

## 10. Integration with repository retrieval

Existing contract is kept: `RawCall` / `RawImport` stay as they are, with `resolved`, `target_symbol_id` and
`candidate_count` now meaningful. Additions (documented here, built in phase R6; **no frontend change in
this step**):

| Endpoint | Meaning |
|---|---|
| `/symbols/{id}/callers` | calls with `target_symbol_id = id` and status `EXACT`/`INFERRED`, each with status, method and caveats |
| `/symbols/{id}/possible-callers` | calls whose `AMBIGUOUS` candidate set contains `id`; always labelled, never merged into callers |
| `/symbols/{id}/callees` | resolved targets of the symbol's calls, plus counts of external / ambiguous / unresolved |
| `/symbols/{id}/hierarchy` | bases (internal + external), subclasses, overrides |
| `/file/dependencies`, `/file/dependents` | from `imports.target_file_id` |
| `/references/{call_id}/evidence` | the evidence document of one reference |
| `/summary` (extended) | resolution coverage: by status, by `reason_code`, by language, plus "incomplete because of PARTIAL/FAILED files" |

The name-only call-site search stays, and keeps its permanent "NAME_ONLY" warning: once resolution exists it
remains useful precisely for showing what a name search *would* have wrongly claimed. Authorization, snapshot
scope and read-only transactions are reused unchanged; every query already joins `files` by
`(repo_id, snapshot_id)`.

Honest-label rule for consumers: an API client that wants "callers" must use `/callers`; an `INFERRED` edge is
returned with its caveats; `AMBIGUOUS`, `EXTERNAL` and `UNRESOLVED` are returned as counts and separate lists.

---

## 11. Future PR overlay compatibility

Constraints the Step 3 design keeps, so Step 5 needs no rewrite:

1. **Layer-parameterised resolver.** `LayerView` is built from `layer_files(scope)`; a PR view is
   `effective_files(P)` (PR files override MAIN by path). The resolver does not know which kind it got.
2. **Never write outside the target layer.** A PR-layer resolve writes results only onto PR-layer rows. MAIN rows
   are shared by every PR and by readers; they are never mutated by a PR.
3. **Layer-independent target keys** (`target_key` = path + qualified name) in evidence, so a MAIN reference
   whose target sits in a PR-replaced file can be re-pointed without symbol ids (doc 03 §3 mapping).
4. **The dirty-set algorithm is the PR-impact algorithm.** For a PR changing set C, the set `D` of §9.1 computed
   on the effective graph is exactly "MAIN files whose references may change under this PR". For those, a PR
   overlay resolution is computed against the effective view. Where to keep those overlay results for
   *MAIN-file* references (a small `reference_overrides` table keyed by PR snapshot vs. computing on demand) is
   deliberately left to Step 5; the library interface supports either.
5. **`broken_call_references()`** already detects calls to removed targets purely from stored links; resolver
   output from MAIN feeds it unchanged.
6. **Merge**: after a PR merges, MAIN is re-resolved incrementally (§9) by the same code path as any scan; the
   PR layer is deleted (cascade) — no special case.

---

## 12. Required extractor or schema changes

### 12.1 Extractor (Python) — proposed, small

| # | Change | Why | Tested by |
|---|---|---|---|
| E1 | Extract calls inside **lambda bodies**; attribute them to the enclosing symbol with a flag `in_lambda` (D8) | recall bug found by probe; resolver cannot recover a fact that is absent | extractor unit test with the probe cases |
| E2 | Record **`global`/`nonlocal` writes** as variables of kind `GLOBAL_WRITE`/`NONLOCAL_WRITE` with the target scope; persist `global_declarations`/`nonlocal_declarations` in `symbols.extra` | otherwise a rebound module name looks like a single definition (§1.3) | extractor test + resolver benchmark case |
| E3 | Persist `class_keywords` (metaclass) in `symbols.extra` | known unknown for attribute resolution; lets the resolver say `metaclass_present` | extractor test |
| E4 | Optional: `VariableInfo.value_callee` (callee text of a value that is exactly one call) so receiver inference does not depend on the 300-character value cap | robustness; the resolver otherwise treats truncated text as unknown | extractor test |
| E5 | **`files.parser_version`** and re-extraction of unchanged files when it increases | any extractor change must reach stored data (doc 03 §12.1) | integration test: bump, rescan, rows changed |

Not proposed for Step 3: emitting non-call references (callbacks, annotations, attribute reads) (D13).

### 12.2 Schema — see §8 (`0006`): evidence/reason/version columns, invariant CHECKs, `reference_candidates`,
`parser_version`, optional `scans.resolution_stats`. Applied locally for tests only; **Supabase only on your
explicit approval, as a separate step** (same procedure as migration 0004/0005).

### 12.3 Resolver-side data not needing schema change

The module index, scope tree, MRO and receiver types are computed in memory per run from stored facts.

---

## 13. Performance and scalability considerations

* **Work is linear in references plus a hierarchy/index build.** Module index: O(files). Scope trees: O(symbols).
  Name lookup: O(depth) with hash maps per scope. MRO: per class, memoised. Re-export chains are depth-limited.
* **Loading:** one bulk SELECT per table per language slice (≈10 statements). At ~70 ms per statement on
  Supabase (doc 07), per-reference queries are not acceptable; everything is in memory.
* **Memory:** a full layer is loaded for the dirty set's *dependencies*. Rough planning figure: tens of thousands
  of symbols and hundreds of thousands of calls fit in memory comfortably; **[unmeasured]** — the benchmark phase
  must record rows, peak memory and wall time on the largest available Python repository and on a synthetic
  100k-call repository, and state the observed limit.
* **Writes:** diff in memory, bulk-update only changed rows.
* **Indexes:** existing ones suffice for resolution (`ix_calls_pending`, by file, by target). New: partial index
  on `(repo_id, resolution)` where `resolution <> 'PENDING'` only if the coverage query needs it (measure first).
* **Concurrency:** resolver runs inside the scan slot (one RUNNING scan per snapshot), so two resolvers never
  write the same layer. Retrieval reads under `REPEATABLE READ` and sees the pre- or post-scan state, never half.
* **Hub modules** can make the dirty set large; mitigation is the fingerprint cut (future), not a correctness
  shortcut.

---

## 14. Independent benchmark design

Goal: measure how often the resolver is right, using expected answers that **do not come from the resolver**.

### 14.1 Principles

* Labels are written by hand **before** the resolver exists, from reading the fixture code; the benchmark is
  committed first (phase R0) so it cannot be fitted to the output.
* The resolver's output is never an input to label creation. If a label is disputed, the code is re-read; the
  resolver is not consulted.
* Audit channel (not the oracle): fixtures are our own code, so for the *dynamic-dispatch and aliasing fixtures*
  a small trace script (`sys.setprofile`) can run the fixture entry point and confirm that labelled edges
  that are executed really occur. This is test tooling run on our own fixtures, not part of the resolver, which
  never executes repository code. Static tools (e.g. Jedi, Pyright) may be reported as *agreement rates* but
  are not ground truth.
* Dev/test split: Tier A fixtures and the dev slice of Tier B may be used while building; the held-out Tier B test
  slice is looked at once per release candidate.

### 14.2 Corpus

| Tier | Content | Size (proposed) | Purpose |
|---|---|---|---|
| A: synthetic | ~12 small packages, each built around one hazard: same-name functions in several modules; shadowing at module, class and function level; import aliases (`as`, `from . import x as y`); relative vs absolute and a `src/` layout with a second root; wildcard imports (internal, `__all__`, two providers, external); nested functions/closures/`nonlocal`/`global` rebinding; class hierarchies (diamond, multiple inheritance, override, `super()`, unresolved/external base, conditional base); static/class methods, `cls()`; constructor + `__init__` inheritance; typed parameter, annotated attribute, locally instantiated object, **reassigned variable of two classes**; decorators (transparent and replacing); duplicate/conditional definitions; builtins shadowed by a local; stdlib and third-party calls; lambdas; `getattr`/`importlib`/monkeypatch; a `PARTIAL` file (syntax error) and a `FAILED` file in the import chain; a repository with two top-level packages of the same module name | ≈300 labelled call sites, ≈80 labelled imports, ≈30 hierarchy facts | targeted correctness, each hazard separately countable |
| B: real code | 2–3 permissively licensed Python repositories you choose (D10), different styles (a library, an application, a test-heavy package) | 150–200 call sites, **stratified random** by `call_kind` and by file, drawn by a seeded script; ~50% of them held out | realistic distribution; the number we can quote |
| C: this repository | `backend/` of PatchProof itself (large, our own style) | optional 50 sites | sanity only; not independent of authorship |

The live Supabase data contains no meaningful Python (§1.2 finding 7), so it is not part of the benchmark.

### 14.3 Label format

One file per fixture (`labels.yaml`), one entry per **call site, import, and hierarchy fact**:

```yaml
- site: {file: pkg/core.py, line: 27, col: 8, expr: "e.run"}     # identifies the raw reference
  expect: {kind: internal, target: {path: pkg/core.py, qualname: Base.run}, tier: inferred_ok}
  tags: [inherited_method, local_instance]
  note: "e = Engine(...) is the only binding of e; Engine inherits run from Base"
- site: {file: pkg/core.py, line: 31, expr: "fn"}
  expect: {kind: unresolvable, reason: dynamic_callee}
- site: {file: app.py, line: 9, expr: "load"}
  expect: {kind: ambiguous, candidates: [a.py::load, b.py::load]}
- site: {file: app.py, line: 12, expr: "np.zeros"}
  expect: {kind: external, origin: third_party, module: numpy}
```

`expect.kind ∈ {internal, external, ambiguous, unresolvable}`. `tier` says the *highest* status a careful human
would accept (`exact_ok` / `inferred_ok`), so an `INFERRED` answer on an `exact_ok` site is counted as correct
target but reported in the status-calibration table. Every label carries tags (construct classes) for breakdown.
Each label is reviewed by a second person on Tier A samples; for Tier B all labels are double-labelled and
Cohen's kappa is reported.

### 14.4 Matching a prediction to a label

Join on `(file, line, column, callee_expr)`; a prediction without a label or a label without a prediction is a
harness error that fails the run (not a metric).

### 14.5 Metrics (all counted per reference, micro-averaged; macro by tag also reported)

Let *L* be the label and *P* the stored result.

* **TP** — `P ∈ {EXACT, INFERRED}`, label `internal`, same target.
* **FP-wrong** — `P ∈ {EXACT, INFERRED}`, label `internal`, **different** target.
* **FP-overlink** — `P ∈ {EXACT, INFERRED}` but label is `external`, `ambiguous` or `unresolvable` (a relationship
  that should not exist). This is the error the principles forbid most.
* **FN** — label `internal` and `P` is not a link to the right target (`AMBIGUOUS`, `UNRESOLVED`, `EXTERNAL`,
  `PENDING`, or a wrong link — a wrong link counts as both FP-wrong and FN).
* **TN** — label non-internal and `P` is not a link (correctly withheld).

`Precision = TP / (TP + FP-wrong + FP-overlink)`, `Recall = TP / (TP + FN)`, `F1 = 2PR/(P+R)`.
Also reported:

* **Resolution coverage** = `(EXACT + INFERRED + EXTERNAL) / all references` — how many references received a
  definite classification (independent of correctness).
* **Ambiguity rate** = `AMBIGUOUS / all`; **unresolved rate** by `reason_code`.
* **External-classification precision/recall** (label `external` vs `P = EXTERNAL`, plus origin accuracy).
* **Ambiguity quality**: for label `ambiguous`, whether the stored candidate set equals / contains the labelled set.
* **Calibration**: precision of `EXACT` and of `INFERRED` reported **separately**, with Wilson 95% intervals.
  With ~300 sites an interval can be ±3–5 points; the report states it and does not claim more.
* Breakdown by `call_kind`, by tag, by language, and by "file complete vs `PARTIAL`".
* **Proposed gates** (D10, to be agreed; they are targets, not results): `EXACT` precision ≥ 99% on Tier A and
  ≥ 97% on held-out Tier B; `INFERRED` precision ≥ 90%; zero FP-overlink on the `must_not_link` tag set
  (ambiguous names, shadowing, untyped receivers, dynamic dispatch).
* **Baseline for comparison**: the name-only matcher (what the existing `/references/call-sites` does) run on
  the same labels, to show what resolution adds and how many false edges naive name matching would create. This
  is the baseline an examiner will ask for.

### 14.6 Invariant checks (no labels needed, run on every fixture and every real repository)

* Every `EXACT`/`INFERRED` row has a target, evidence, a method, and the target's `repo_id`/snapshot equal the
  caller's.
* No `EXACT` reference passes through a `PARTIAL`/`FAILED` file (`PARTIAL` caps at `INFERRED`).
* Idempotence: second run changes zero rows.
* Incremental ≡ full (§15).
* **Metamorphic tests**: (1) adding an unrelated function with the same name in an unrelated module changes no
  resolution; (2) adding a nearer shadowing binding changes the affected reference to the right result and
  nothing else; (3) renaming a function and all its uses consistently preserves the *structure* of the
  resolved graph; (4) moving a module to another directory with updated imports preserves it.

---

## 15. Testing strategy

| Level | What | Needs DB |
|---|---|---|
| Unit (pure) | module index and `find_module`; relative-import arithmetic; scope lookup and precedence; MRO/C3 incl. diamond and inconsistent; receiver inference; evidence building; status invariants — all on in-memory `LayerView`s built from the extractor's output for Tier A fixtures | no |
| Benchmark runner | Tier A (every build), Tier B (on demand), metrics of §14.5, per-tag report; fails if gates are not met | no |
| Mutation checks | as in the extractor audit: deliberately break each rule (e.g. let the lookup skip the class-scope rule, accept name-only match, ignore a `PARTIAL` cap) and confirm a test fails; the 16-of-16 standard of doc 05 is the target | no |
| Integration (real PostgreSQL) | scan → resolve → read back; counts equal in-memory result; CHECK invariants reject a bad write; two repositories with identical paths/names never cross-link; delete repo leaves no candidates/relationships; stale-scan reclaim with resolver; concurrent scans | yes (`DATABASE_URL_TEST`) |
| Incremental | edit/add/delete/rename a file, move a module, add a shadowing definition, make a base class external, make a file `PARTIAL`; assert the dirty set and that results equal a full re-resolve; random edit sequences (seeded) compare incremental vs full | yes |
| Retrieval | callers/callees/possible-callers/evidence endpoints; `resolved` flag semantics; 404 for another user's repository; no cross-snapshot result | yes |
| Performance | recorded, not gated: resolve time and peak memory for the largest available Python repo and a synthetic 100k-call repo; dirty-set sizes for typical single-file edits | yes |
| Regression | existing 454 backend + 59 frontend tests must keep passing at every phase | – |

Execution note: the 281 DB-dependent tests of the 454 only run with `DATABASE_URL_TEST`; no local test
database currently exists (I did not create one). It is needed from phase R1 on.

---

## 16. Known limitations (to state in the report, not hide)

1. Static analysis of Python cannot determine dynamic behaviour (rows 28–29 of §1.4). Those references stay
   `UNRESOLVED` by design; the **achievable** coverage is therefore below 100% and unknown until measured.
2. Receiver typing is flow-insensitive and local: no interprocedural inference, no generics, no `TypedDict`/
   `Protocol` structural typing, no return-type inference without annotations.
3. Annotations are trusted only as `INFERRED`; a wrong annotation gives a wrong inferred edge.
4. `self.m()` links to the enclosing class's method; a subclass override may be the runtime target (shown via
   `overridden_in`, not by multiplying edges).
5. Third-party and stdlib internals are not analysed: `EXTERNAL` means "leaves the repository", not "resolved".
6. Import roots are heuristic plus static config; unusual `sys.path` manipulation, `conftest` path hacks,
   installed-editable layouts and namespace packages spanning roots can be misjudged (shown as `AMBIGUOUS`
   or `UNRESOLVED`, not guessed).
7. Builtin and stdlib classification depends on the server's Python version unless pinned (D12).
8. Non-call references (callbacks, annotations, attribute reads, `@property` reads) are not resolved (D13).
9. A `PARTIAL` file may contain wrong symbols; its references are capped at `INFERRED` and flagged.
10. Conservative invalidation re-resolves more than strictly necessary.
11. The dirty-set argument assumes every cross-file dependency is visible as an import edge; dynamic imports
    are not, and are `UNRESOLVED` anyway.
12. The benchmark has finite size: Tier B numbers carry wide intervals and cannot prove correctness for all code;
    results apply to repositories "like" the sample.
13. Hand labels can be wrong; mitigated by double labelling and by the trace audit, not eliminated.
14. JavaScript/TypeScript/Java are **not** designed in detail here beyond the shared abstractions; their module
    systems (`package.json`/`tsconfig` paths, ES/CJS interop, Java packages and overloads) need their own design
    notes before implementation.

---

## 17. Phased implementation roadmap

Each phase ends with a "done when" test; phases are independently reviewable commits on `feature/schema-v2`.

| Phase | Work | Done when |
|---|---|---|
| **R0 Benchmark first** | Tier A fixtures + `labels.yaml` + benchmark runner skeleton + name-only baseline; no resolver | benchmark loads, validates labels against the extractor's raw references (every labelled site exists and vice versa), name-only baseline numbers recorded |
| **R1 Prerequisites** | E1–E5 extractor changes, `parser_version`, `PersistStats` changed ids, migration `0006` drafted and run on a **local** database; test DB created | extractor tests pass; `alembic check` clean locally; existing 454 + 59 pass |
| **R2 Framework + imports** | abstractions (§3), module index, import resolution, sink with invariants, evidence, coverage counters | benchmark import labels pass gate; invariants pass; idempotence test |
| **R3 Name calls** | scope tree, LEGB lookup, builtins/stdlib/third-party, aliases, closures, `global`/`nonlocal`, ambiguity, shadowing | name-call labels meet gate; metamorphic tests pass |
| **R4 Classes** | hierarchy + MRO, constructors, `self`/`cls`/`super`, static/class methods, inherited methods, INHERITS/OVERRIDES, external bases | class labels meet gate |
| **R5 Typed receivers** | local instantiation, annotations, instance attributes, return annotations | `INFERRED` precision measured and reported; gate decided |
| **R6 Incremental** | dirty-set planner, invalidation, differential tests, resolver in scan transaction (D3) | incremental ≡ full over seeded random edits |
| **R7 Retrieval** | callers / possible-callers / callees / hierarchy / evidence endpoints, extended summary; **no frontend change** | integration tests incl. authorization and no cross-snapshot results |
| **R8 Evaluation report** | Tier B labelling and held-out run, all §14.5 metrics, performance numbers, `docs/09_Python_Resolution_Evaluation.md` | report written with measured numbers and limitations |
| **R9 Other languages** | per-language design note, then JS/TS, then Java, each reusing the framework and benchmark harness | per language: own Tier A + gate |

Applying `0006` to Supabase, any frontend work, and any PR-overlay work are separate steps after their own
approval.

---

## 17.1 Status log

* **2026-12-03 — approvals:** D1–D5, D7–D10 and D15 approved as recommended (D10 Tier B repositories still to be chosen).
* **R0 (benchmark first) — done:** `backend/tests/benchmarks/resolution/` (12 fixture packages, 125 hand labels, harness,
  name-only baseline, 38 harness tests; see its README). The name-only baseline on the 93 labelled calls:
  precision 90.9% (4 over-links), recall 65.6%, 0 of 11 externals classified. These numbers describe the baseline on
  a small, name-unique corpus and are not a claim about real repositories.
* **D15 — done:** local database `patchproof_test` (PostgreSQL 17.7, no pgvector); `alembic upgrade head` and
  `alembic check` clean; full backend suite 454 passed locally.
* Labelling rule added: labels reflect what is determinable from sources + language rules + knowledge of which
  modules are builtin/stdlib/third-party, not the contents of external modules (benchmark README).
* New reason code `import_unresolved` added to §6.
* **R1 (prerequisites) — done, local database only (migration 0006 is NOT applied to Supabase):**
  * E1 lambda-body calls (`CallInfo.in_lambda`, attributed to the enclosing symbol), E2 global/nonlocal writes
    (`GLOBAL_WRITE`/`NONLOCAL_WRITE` variables, `global_declarations`/`nonlocal_declarations` stored), E3 `class_keywords`
    stored, E4 `VariableInfo.value_callee`. 16 new extractor tests; undoing the extractor change fails 12 of them.
    The benchmark label that depended on E1 lost its `gap` tag (no label depends on an extractor gap now).
  * E5 `files.parser_version` + `app/services/parser/versions.py` (python = 2, others 1; NULL = 1). A scan re-extracts
    unchanged files of a language whose stored version is older. `PersistStats` now returns `changed`
    (file id, path), `removed` (path, module name) and `reparsed_for_parser`.
  * Migration `0006`: evidence / reason_code / resolver_version / resolved_at on calls and imports (+ `candidate_count`
    on imports), evidence + resolver_version on relationships, `reference_candidates`, `scans.resolution_stats`,
    CHECKs (link ⇔ EXACT/INFERRED; evidence required unless PENDING), RLS and revoked anon rights on the new table.
    `upgrade → downgrade → upgrade` and `alembic check` are clean on PostgreSQL 17.7.
  * **Deviations from §8, found by tests:** (1) the "link lost its target" repair trigger fires only for the foreign
    key's own `SET NULL` action (`pg_trigger_depth() > 1`); my first version also repaired client writes and so hid a
    buggy "EXACT without target" write. (2) SQLAlchemy stores Python `None` in JSONB as JSON `null`, which passed
    `evidence IS NOT NULL`; the evidence columns now use `JSONB(none_as_null=True)` and the CHECK additionally requires
    `jsonb_typeof(evidence) = 'object'`. A resolver sink must therefore never write `evidence=None` for a verdict.
    (3) `_clear_file_children` now clears every resolution field together (link, evidence, reason, version, time).
  * Existing tests that stored impossible states (EXACT without target, a stale target on PENDING, links without
    evidence) were changed: the database now rejects those states (tested), and the reader's own defensive rule is
    unit-tested separately.
  * Tests: 18 new integration tests (`test_resolution_foundations.py`) incl. the trigger (disabling it fails the two
    tests that need it), candidates (constraints, cascades, cross-repository rejection), parser-version behaviour,
    change lists. Full backend suite: 528 passed locally.

* **R2 (framework + imports) — done, local database only:** `backend/app/resolution/` — `types.py` (Resolution, Candidate,
  EvidenceBuilder; the contract is enforced in the constructor), `layer.py` (immutable LayerView built from rows, shared by
  the database loader and the tests), `loader.py` (bulk SELECTs; MAIN only, PR layers raise `NotImplementedError` until
  Step 5), `python/modules.py` (module index from paths), `python/namespace.py`, `python/imports.py`, `registry.py`,
  `sink.py` (scoped, diffing, flush-only), `service.py` (`resolve_snapshot`, fills `scans.resolution_stats` when given a
  scan id). Calls stay `PENDING`; the resolver is not yet called from the scan (R6).
  * **Measured:** on the 31 predicted import labels of the Tier A corpus: 20 internal links (18 EXACT, 2 INFERRED) all
    correct, 8 of 8 externals with the right origin, the 1 ambiguous label with the exact candidate set, 0 over-links.
    **This is a regression gate, not an accuracy result:** the same author wrote the labels (committed before the resolver)
    and the resolver, the corpus is small, and the first run was perfect. Independent labels and Tier B are still needed.
  * Label change after the resolver code existed (before its first run): the module `helpers` imported from
    `suite/check_helpers.py` is found under exactly one root, so both labels became `exact` (the importer's own root only
    matters when roots compete). The reasoning is in the rule of §4.2, not in the resolver's output.
  * **Deviations / decisions made while building (please review):**
    1. D9 is only partly delivered: roots are heuristic (repo root, every file's package base); `LayerView.extra_roots`
       exists, but reading `pyproject.toml`/`setup.cfg` is not implemented (config files are not in the layer).
    2. `target_file_id` of an import = the file the statement depends on: the module for a member (symbol) import, the
       submodule file for `from pkg import submodule`, the module for a variable member. Re-exports adopt the final target.
    3. Caveats that cap a link at INFERRED: `own_root`, `shadows_stdlib`, `stub_only`, `namespace_fallback`,
       `partial_file`, `failed_file`, `wildcard_unknown`. A name found in a PARTIAL file is INFERRED, a name missing from one
       is `UNRESOLVED(module_incomplete)`, a member of a FAILED file is `UNRESOLVED(module_failed)`.
    4. Several `import *` providers: the later one wins (EXACT, caveat `star_order`) unless any provider is conditional
       (AMBIGUOUS). This follows Python's rule and the benchmark label; it differs from the more conservative text of §4.3.
    5. Results cut short by a cycle or the 8-hop limit are replaced by `UNRESOLVED(import_unresolved)` with fixed evidence and
       are never memoized, so a result never depends on traversal order (a test found two such order effects; the order
       test resolves the same imports in three orders and compares full evidence).
    6. `module_not_found` (an internal package exists but not this submodule) is not `EXTERNAL`; `namespace_package`
       (a directory without `__init__.py`) cannot be linked to a file and stays `UNRESOLVED`.
  * **Known limitation shown by a test:** if a new module appears, an unchanged importing file keeps its old `UNRESOLVED`
    row until the resolver runs again (persistence only resets rows whose target changed). A whole-snapshot run fixes it;
    doing it incrementally is the R6 dirty-set planner.
  * Tests: 47 resolver unit tests (pure), 11 integration tests (load, store, evidence, candidates, idempotence — disabling
    the diff fails 2 —, change handling, isolation, sink refusal, scan stats), the benchmark gate. Full backend suite:
    589 passed locally; `alembic check` clean.

* **Language independence audit and refactor (before R3):** audited the shared code for language assumptions and fixed
  what was found. See section 19 for the contract, the recipe for a new language, and the couplings that remain.
  * Found and removed: `ImportFacts.level` / `.bound_name` (Python import semantics) in the shared fact types; reasons
    `relative_beyond_root` / `namespace_package` in the shared vocabulary; a single hard-wired language in the loader,
    service, sink and registry; a language name in the benchmark harness (`#=>`, `*.py`, ParserManager) and its predictor;
    retrieval's line-splitting rule keyed on the string "python".
  * Now: `LanguageResolver` base class (`name`, `languages`, `version`, `handles_calls`); registry keyed by the languages a
    resolver declares (JavaScript and TypeScript could share one); `LayerView` takes several languages and keeps
    language-only facts in `extra`; one generic sink for imports and calls; orchestration runs every registered resolver for
    the languages present in a snapshot; reason codes are a shared vocabulary plus `register_reasons(owner, ...)`; the
    benchmark has a `BenchmarkLanguage` descriptor (extensions, comment marker, extractor) and one `resolver` predictor;
    line rules and parser versions are per-language registry data (`app/services/parser/versions.py`).
  * Proven, not claimed: a fake language that exists only in tests (`tests/support/toy_language.py`: extractor, resolver,
    benchmark descriptor, its own reason code) runs through the shared benchmark harness, persistence, orchestration,
    sink, candidates and retrieval, side by side with Python in one snapshot, with no change to any shared module
    (`test_extensibility.py`, `test_extensibility_toy.py`); static tests fail if a shared module imports a language
    package or contains language-specific code.
* **R3 (name-based call resolution) — done, local database only:** `python/calls.py`. Scope chain (function scopes, class
  body only for code directly in it, module, wildcard providers, builtins) honouring `global`/`nonlocal`; definitions,
  local and module imports, aliases (`g = f`, INFERRED), constructors (a name that denotes a class), module attributes
  and attribute chains (`pkg.sub.f()`, `os.path.join`), external origin (`builtin`/`stdlib`/`third_party`), ambiguity
  with candidate symbols (several roots, conditional definitions), unknown decorators and PARTIAL/FAILED files capping
  or blocking results. Receivers that need a class hierarchy or a type (`self.m()`, `x.m()`, `Class.m()`, `super()`) are
  `UNRESOLVED(unsupported_construct | untyped_receiver)`, never guessed. A name bound by an import that failed is
  `import_unresolved` with the import's own reason kept in the evidence. Resolver version 2.
  * Extractor additions found necessary by the benchmark (parser version 4): `lambda_params` (a lambda's own parameter
    names), `comprehension_vars` (loop variables of enclosing comprehensions), and `case` captures stored as `MATCH`
    variables. The comprehension case was a real false positive: `[real() for real in items]` resolved to a module function
    because the extractor never recorded the loop variable. Still not modelled: PEP 695 type parameters, `del`, and names
    bound only by `exec`/`globals()`; conditional bindings are flow-insensitive on purpose.
  * **Measured on the Tier A corpus (labels by the same author; 116 call labels; not an accuracy claim, see section 16):**
    resolver on all call labels: precision 100% (0 wrong links, 0 over-links; EXACT 50/50, INFERRED 6/6), recall 74.7%
    (the 19 misses are all class/type constructs owed to R4/R5 and all come out UNRESOLVED, asserted by a test);
    on the 94 labels in R3's scope: precision 100%, recall 100%, 14 of 14 externals classified with the right origin.
    The name-only baseline on the same labels: precision 85% (1 wrong target, 8 over-links), recall 68%, 0 of 14
    externals classified. Gate tests assert zero wrong/over-links, EXACT never wrong, and that every remaining miss is a
    known deferred construct that came out unresolved.
  * Mutation check: 7 of 8 deliberate breaks of rules in `calls.py` were caught (class-scope visibility, `global`, unknown
    decorators, PARTIAL distrust, unknown wildcard, parameter shadowing, lambda shadowing). The eighth (ignore `nonlocal`)
    is an equivalent mutant: `NONLOCAL_WRITE` variables are already excluded from local bindings.
  * New fixture `scopes2` (29 labels: class body vs method scope, `global`/`nonlocal`, local imports, aliases, lambda and
    comprehension shadowing, `case` capture, decorators, submodule attributes, recursion, definition order) was labelled from
    Python's rules after the first resolver run on the older fixtures, so it is not blind either.
  * Tests: 29 pure call tests, 9 integration tests (stored status/method/evidence, candidates, DB-loader versus in-memory
    equivalence, idempotence, change handling, isolation, sink refusal, scan stats), 5 extractor tests. Full backend suite:
    650 passed locally; `alembic check` clean.
  * Known and visible: a caller file that did not change keeps its old result until the resolver runs again (shown by
    `test_resolving_again_corrects_calls_whose_own_file_never_changed`); R6 makes that incremental and wires resolution
    into the scan. `resolve_snapshot` is not called by the scan yet.

* **R4 (classes, hierarchy) — done, local database only:** resolver version 3.
  * **Generic framework addition (once, for every language):** `HierarchyResult` (`BaseResolution` per base-class reference
    with the same status semantics as a call, `OverrideEdge`), `LanguageResolver.handles_hierarchy` / `resolve_hierarchy()`
    (optional), one sink `write_hierarchy` (linked bases -> `relationships` INHERITS/IMPLEMENTS, overrides -> OVERRIDES,
    other bases -> `unresolved_references` type `BASE_CLASS`), orchestration and per-resolver stats. The toy-language proof
    still passes unchanged (it does not implement the hook). The benchmark gained a language-independent `base` label kind.
  * **Python (`python/classes.py`, `hierarchy.py`, `calls.py`):** bases are resolved where the class statement stands (the
    enclosing scope); C3 MRO with explicit states COMPLETE / EXTERNAL / UNKNOWN / INVALID; lookups are only conclusive in the
    proven part of the MRO (an external node reached first gives `external_base`, an unknown base gives `mro_incomplete`,
    nothing is `member_not_found` unless the MRO is complete). `self.m()`/`cls.m()`/`super().m()` are INFERRED (D2) with the
    subclasses that override the name in `details.overridden_in`; `Class.m()` (static/class/inherited through the named class)
    is EXACT; metaclass, unknown decorators and PARTIAL files cap at INFERRED; `cls()` and `Class()` link the class and record
    `__init__` found through the MRO (D1; `details.init`, `init: mro|none|external|unknown`); `object` members resolve to
    `EXTERNAL(builtin, object.__x__)`; properties and data attributes are `callable_value`, a method shadowed by an instance
    attribute gets caveat `shadowing_possible`; `@overload` stubs resolve to the implementation, other duplicate definitions
    are AMBIGUOUS. A module used as a base class or called (`class B(os)`, `os()`) is `unsupported_construct`, not an external
    class/call (found by a unit test).
  * **OVERRIDES:** a method redefining one of the nearest proven ancestor (name match only inside the proven MRO prefix); skipped
    for private-mangled names, properties and duplicate definitions; INFERRED when a PARTIAL file is involved.
  * **Measured on the Tier A corpus (same-author labels; not an accuracy claim):** calls 118 labels: precision 100% (0 wrong,
    0 over-links; EXACT 52/52, INFERRED 15/15), recall 89.3%; the 8 misses are all typed-receiver cases owed to R5 and all
    come out UNRESOLVED. On the 109 call labels outside R5's scope: precision and recall 100%, 15/15 externals. Base classes:
    23 labels (internal, external with origin, generic alias, `object`, unresolved, dynamic, ambiguous), all correct.
    Imports: 48 labels, all correct. Name-only baseline on calls: precision 85%, recall 68%, 0 externals classified.
  * New fixture `hierarchy` (base-class forms) and base labels on `classes`; the gate test now also covers base classes and
    its deferred-tag set shrank to the R5 tags only.
  * Mutation check: 12 of 12 deliberate breaks of class/MRO/override rules were caught (naive MRO order, external base skipped,
    property ignored, `super()` seeing its own class, missing `overridden_in`, override across an external base, unknown MRO
    treated as known, missing downgrade for instance receivers, extra downgrade for named classes, shadowing ignored, module
    accepted as a base, dropped `__init__` evidence).
  * Tests: 27 pure class tests, 9 integration tests (stored edges and base records, parser rows untouched, DB-versus-in-memory
    equivalence, idempotence, add/update/remove on change, isolation, sink refusal, scan stats). Full backend suite: 688 passed
    locally; `alembic check` clean.
  * Known limits: `unresolved_references` has no reason/evidence column, so the reason a base did not link is not stored
    (only its status); a base class whose resolution passed through an unchanged file that later changes is stale until the
    resolver runs again (R6); instance attributes (`self.helper.assist()`) are data attributes of unknown type until R5;
    `TESTS` edges and `IMPLEMENTS` are not produced (D13, no Python interface construct).

* **R5 (typed receivers) — done, local database only** (resolver version unchanged at 3: the change is in call results, which
  the next scan re-resolves because `calls.py` changed; bump `RESOLVER_VERSION` to 4 before the first real run, noted for R6).
  * **What is inferred (flow-insensitive, always INFERRED with caveat `inferred_receiver_type` and a `receiver_type` evidence
    step naming how):** a declared annotation (`x: C`, `"C"`, `Optional[C]`, `C | None`, `Annotated`/`Final`/`ClassVar`
    wrappers; evaluated in the ENCLOSING scope of the function, and `Optional`/`Union` are recognised only if they resolve to
    `typing`); `x = C(...)` / `x = f(...)` with `-> C` (E4 `value_callee`); a function's, method's or property's return
    annotation for `f().m()` and `Class().m()`; `self.a` when EVERY assignment to `a` across the proven classes of the MRO is typed
    (`self.a = C()`, `self.a = param_with_annotation`, `a: C`, class variables; `None` assignments are ignored, so an Optional
    attribute set later is typed). All bindings of a name in a scope must be typed; one untypable binding (loop/with/except/unpack
    target, unannotated parameter, unknown call) makes the whole name unknown. Types never come from method names, argument
    counts or usage.
  * **Unions** (several classes from annotations or differing assignments): the member is looked up in each class; if two or more
    classes provide it the call is `AMBIGUOUS(union_type)` with symbol candidates; if exactly one provides it (the others lack
    the member, so that path would raise) it is INFERRED with caveat `union_member_in_one_class`; if any class could provide it
    through an external or unknown base, or has it as data, nothing is claimed.
  * **Receiver expressions:** the receiver of an attribute call is now evaluated as an expression (name chains, calls, attributes on
    calls), not only as a dotted name. Names bound by a lambda parameter or comprehension variable still shadow. A receiver whose
    value cannot be typed is `untyped_receiver` (a rebound name is reported the same way when used as a receiver).
  * **Deliberately not inferred** (labelled in the corpus with what is true, tag `external_receiver_type`, and asserted to come
    out UNRESOLVED): attributes of instances of external classes or builtins (`list[...]` annotations, `pathlib.Path`, `str`
    literals), generic containers, `Self`, flow-sensitive narrowing, walrus/`with`/loop targets, interprocedural inference, a
    subclass that reassigns an attribute (only the proven MRO of the receiver's static class is read).
  * **Measured on the Tier A corpus (same-author labels; 256 labels; not an accuracy claim):** calls 170 labels: 0 wrong links,
    0 over-links, EXACT 73/73, INFERRED 39/39, all 5 ambiguity sets exact; every label in scope is right (166/166 incl. 15/15
    externals); the 4 labels outside the design (external receiver types) are the only misses and all are UNRESOLVED. Imports 61
    and bases 25 labels all correct. Name-only baseline on calls: precision 83.5% (1 wrong target, 15 over-links), recall 72.3%.
    New fixture `receivers2` (66 labels; annotations, Optional/Union, constructors, return annotations, instance and class
    attributes, inherited attributes, property returns, union attributes, loop/with/unpack/reassigned negatives) was labelled from
    Python's semantics after the R5 code existed for the older `receivers` fixture, so it is not blind either; one label was
    judged by principle rather than to match the resolver: a receiver name with several untypable bindings is `untyped_receiver`
    (the code was changed to say so; the label was not).
  * Mutation check: 12 of 12 deliberate breaks caught (unknown bindings ignored, missing inference caveat, `Optional` not
    unwrapped, `Optional` trusted by name, union linked instead of ambiguous, union ignoring blocking members, `None` not ignored,
    loop targets typed, return annotation ignored, attribute cycle guard off, shadowed typed name, annotation scope). One mutant
    (annotation scope) was first MISSED, which exposed a missing test; it was added.
  * Tests: 24 pure type-inference tests plus updates to the call tests. Full backend suite: 713 passed locally; `alembic check`
    clean.

* **R6 (incremental resolution, scan wiring) — done, local database only:** resolver version 4 (typed receivers re-resolve on first run).
  * **Wired into the scan (D3):** `run_parse_stage` now runs persist -> resolve -> publish in ONE transaction. Resolution runs
    in a savepoint: if it fails, its writes are rolled back, the facts are still published (READY), references stay PENDING, the
    scan is `COMPLETED_WITH_ERRORS` with "reference resolution failed ..." and `resolution_stats.error`; the next scan heals
    it without any file changing (PENDING rows alone make files dirty). Tested incl. a failure after the imports were written.
    `scans.calls_resolved` = EXACT+INFERRED, `calls_unresolved` = UNRESOLVED+AMBIGUOUS+PENDING for the WHOLE snapshot (EXTERNAL
    is neither; the breakdown is in `resolution_stats.snapshot`).
  * **Planner (`planner.py`, language-independent, reads only stored rows):** dirty = changed files + files with PENDING /
    older-version / candidate-inconsistent rows; stage A (file set changed): re-resolve ALL imports first and add the files whose
    import result changed; then the reverse closure over dependency edges: import targets, ambiguity candidates (import and
    call), call targets, hierarchy edges, and every file in the stored `evidence.completeness.consulted`. A result whose
    consulted list was truncated (> 12 files) puts its file in an `unbounded` set that is re-resolved whenever anything is.
    A language resolver stays a pure function of the view, so incremental correctness reduces to "dirty covers every file whose
    stored result would differ". `LanguageResolver.resolve_imports/calls/hierarchy(files)` take an optional source-file subset.
  * **The guard is differential:** after random edit sequences (edits, PARTIAL/FAILED variants, added/removed/moved modules, a
    second import root making `import utils` ambiguous), the stored state of INCREMENTAL resolution must equal a from-scratch scan
    plus FULL resolution (compared by paths, names, lines, statuses, methods, reasons, evidence, candidates, edges, bases). 14
    seeds x 6 steps pass. It found a real bug on its first run (`write_hierarchy` rejected a base pointing into an untouched file;
    the sink now separates symbols a result may point at from symbols whose stored facts it owns).
  * **Mutation check of the planner:** 8 of 8 deliberate breaks caught (no closure, no stage A, stale rows ignored, changed files
    ignored, consulted files ignored, and each structural source — import targets, import candidates, call targets, call
    candidates, hierarchy edges — ignored). Five of those were first MISSED because the sources overlap; a per-source test
    (each source alone, evidence lists emptied, the others removed) was added.
  * **Deviation from D2:** call evidence no longer stores `overridden_in`. The list of overriding subclasses depends on files that
    IMPORT the base's file, i.e. the reverse of every dependency edge, so a stored list would go stale without the base file
    changing and incremental would differ from full. It is derivable from the stored OVERRIDES edges; evidence keeps the caveat
    `runtime_class_may_be_subclass`.
  * **Performance finding (measured, not assumed):** after a bulk insert PostgreSQL's planner statistics are stale and a 110-row
    `UPDATE function_calls` took 12 s on a 20k-call repository (1.7 ms after `ANALYZE`); persistence of a one-file edit took
    13.6 s. Bulk scans (>= 10 files added/removed, or >= 50 rewritten) now `ANALYZE` the resolution tables inside the scan.
    `tests/perf/resolution_perf.py` (synthetic 300-file layered repo: 3,300 symbols, 20,400 calls, 1,500 imports; one machine,
    local PostgreSQL 17, indicative only): scan incl. analyze 7.3 s; FULL resolution 14.2 s (peak 101 MB Python allocations,
    process RSS 312 MB); incremental with nothing changed 1.3 s; leaf edit: persist 0.14 s + resolve 1.6 s (1 of 300 files dirty);
    hub edit: resolve 3.2 s (36 of 300 dirty). Parsing the whole repository (3.1 s) is now the largest part of an edit's cost.
    Not measured: Supabase (about 70 ms per statement, so expect roughly 100x more statement time for per-row work and rely on
    the batched statements), repositories above this size, concurrent scans.
  * **Known limits:** the language layer is always loaded whole (memory is linear in the repository; an incremental run saves
    compute and writes, not loading); dependency edges are read from the whole snapshot on every incremental run; a file that
    gains an `__init__.py` or a new root changes module names globally, which stage A handles by re-resolving all imports;
    TESTS edges and non-call references are still not produced.
  * **Deployment note:** this branch's code needs migration 0006 (and its columns). It is NOT applied to Supabase; applying it
    is a separate step needing your explicit approval, and the app must not run against the 0005 schema (it already could not
    since R1 added `files.parser_version`).
  * Tests: 29 incremental/planner integration tests (differential x14, leaf/hub/new-module/ambiguity/version behaviour, planner
    sources), 6 scan-pipeline tests (real clone-scan-resolve, failure and healing), retrieval tests updated (they asserted PENDING
    before resolution existed). Full backend suite: 748 passed locally; `alembic check` clean.

* **R7 (resolved relationships in retrieval) — done, local database only, backend only (the frontend is unchanged):** eight new
  read-only routes under `/api/repositories/{id}` and matching `RetrievalService` methods, all in the existing architecture
  (guarded dependency, one REPEATABLE READ READ ONLY transaction, repository AND snapshot scoping through the files on both ends
  of a relationship, bounded pages, stable ordering, the same error shapes):
  `symbols/{id}/callers`, `symbols/{id}/possible-callers`, `symbols/{id}/callees`, `symbols/{id}/hierarchy`,
  `file/dependencies`, `file/dependents`, `references/calls/{id}/evidence`, `references/imports/{id}/evidence`; and
  `/summary` gained `resolution` (coverage).
  * **Honesty rules, each tested:** callers are EXACT/INFERRED calls with a stored target (never matched by name; INFERRED ones carry
    their caveats and method); ambiguous calls appear only under `possible-callers` (with their candidates) and are never merged
    into callers; EXTERNAL, UNRESOLVED and PENDING are counted apart in callees (PENDING = nobody has attempted it, not "unresolved");
    a call through a base class or typed receiver reports `overridden_by` (from the stored OVERRIDES edges) because a subclass may
    receive it; hierarchy lists linked bases, external and unresolved bases (status only: `unresolved_references` stores no
    reason), subclasses and overrides; dependencies/dependents are import edges plus ambiguity candidates ("possible dependents"),
    a file never depends on itself; evidence returns the stored document, the target and the candidates, and is null while PENDING.
  * **Coverage in `/summary.resolution`:** per calls and imports: counts by status, reasons for UNRESOLVED/AMBIGUOUS, the fraction
    classified (EXACT+INFERRED+EXTERNAL over references a resolver has attempted), how many are unresolved because of PARTIAL/FAILED
    data, and `pending_by_language` (a language without a resolver shows up here, not as a failure); hierarchy edge counts and
    unlinked base statuses; and the resolver versions present. One grouped query per reference table (summary budget 8 -> 12 statements).
  * **Scoping/isolation:** a PR-layer call resolved to a MAIN symbol never appears in MAIN's callers or coverage; ids from another
    repository or the wrong kind (a symbol id as a call id) are 404, malformed ids 422; two identical repositories never see each other.
  * **Language independence held:** the toy language that exists only in tests gets callers, callees, dependencies, dependents and
    coverage (with its own reason code) from the same endpoints with no change; the static test that shared retrieval code names no
    language passes for the new modules.
  * **Mutation check of the queries:** 6 deliberate breaks caught after four tests were added for states the first tests did not reach
    (pending callees, a self-import, an unresolved hierarchy edge row, PR-layer rows in coverage). 3 other mutants (callers /
    dependents not filtering on EXACT/INFERRED) are EQUIVALENT: the CHECK constraints of migration 0006 already make a target without
    EXACT/INFERRED unrepresentable, so those filters are defence in depth.
  * **Cost:** statement counts per endpoint are constant (asserted equal on a repository 40 files larger; at most 8 per call). Not measured
    on Supabase.
  * Tests: 20 integration tests in `test_r7_resolved_relationships.py`, the authorization matrix now covers all 26 routes automatically
    (route-count guard updated), 1 toy-language test. Full backend suite: 785 passed locally; `alembic check` clean; the frontend suite
    (59) still passes unchanged. The frontend does not use these endpoints yet and still renders the old summary fields.

* **2026-12-04 — D10 approved:** anyio, alembic and mako accepted as the Tier B corpus; R8 closed.
* **R8 (evaluation) — done (corpus approved; accuracy figures remain provisional until labels are human-reviewed):** Tier B tooling (`tests/benchmarks/resolution/tier_b/`: blind sampling, sheets, label I/O, agreement, evaluator, CLI, 11 tests), three MIT packages (anyio, alembic, mako; corpus approved by the project owner 2026-12-04 as D10), 128 blind sites labelled by two independent model agents per package (kappa 1.0). Held-out result: 47 correct, 0 wrong, 0 over-links, 3 missed (precision 100 % [92.4, 100], recall 94.0 % [83.8, 97.9]); name-only baseline 78.6 % / 64.7 %. Misses: call-result receivers and `with ... as` bindings (backlog). No resolver change in R8. Full report: `docs/09_Python_Resolution_Evaluation.md`.

* **2026-12-04 — JavaScript Tier B corpus approved:** enhanced-resolve, postcss, css-tree and undici (lib/) accepted (D10, JavaScript).
* **J (JavaScript resolver) — done locally, 2026-12-04:** second language on the unchanged framework (outcome helper moved to a shared module; `VariableFacts.extra` added; registry entry). Extractor facts at parser version 2, 332 Tier A labels (0 wrong, 0 over-links), 31 mutations caught, JS differential test, synthetic performance comparable to Python. Blind Tier B sample (doc 11): 101 correct links, 0 wrong, 0 over-links, 7 missed; not run on live data. Details and limits: `docs/10_JavaScript_Resolution_Design.md`.

* **T (TypeScript resolver) — done locally, 2026-12-04:** a subclass of the JavaScript resolver (compiler module order, type/value spaces, overloads, declared types, interfaces, namespaces, IMPLEMENTS edges); parser version 3 (class fields, `export declare`); 363 Tier A labels, 24 mutations caught, differential test. Blind Tier B (doc 13): 121 correct, 0 wrong, 0 over-links, 5 missed; corpus approved 2026-12-04 (zod, query-core, react-query, css-color); not run on live data. Design: `docs/12_TypeScript_Resolution_Design.md`.
* **Java resolver — done locally, 2026-12-04:** a separate resolver on the shared framework (type-name scoping, overload selection by arity/types/varargs/boxing/most-specific, typed receivers, private non-inheritance, JDK as EXTERNAL, INHERITS/IMPLEMENTS/OVERRIDES); parser version 2 (lambda parameters, anonymous bodies, pattern variables, initializer locals, field `private`); two framework declarations (`implicit_dependencies`, `path_set_sensitive`); 243 Tier A labels, 21 of 26 mutations caught (5 redundant), differential test (60 seeds). Blind Tier B (doc 16): 84 correct, 0 wrong, 0 over-links, 10 missed; corpus approved 2026-12-04 (D10, Java); not run on live data. Design: `docs/15_Java_Resolution_Design.md`.

## 18. Decisions requiring your approval

| # | Decision | My recommendation | Alternatives |
|---|---|---|---|
| D1 | Edge target of a constructor call `C(...)` | the **class** symbol; `__init__` (via MRO) in the evidence | edge to `__init__`; or both |
| D2 | Status of `self.m()`, `cls.m()`, typed-receiver and inherited-method calls | **INFERRED** (a subclass may override); `overridden_in` in evidence; `EXACT` only for lexical/import/module-attribute/static-class proofs | EXACT when no overrider exists today (unstable as code changes) |
| D3 | Where the resolver runs and failure policy | inside the scan transaction before the snapshot is published; on resolver failure keep the facts, leave references `PENDING`, mark the scan `COMPLETED_WITH_ERRORS` with the error (never fail the whole scan for a resolver bug) | separate post-scan job (readers could see facts without resolution for a while) |
| D4 | Evidence storage | JSONB column on the reference row | separate `reference_evidence` table (cleaner, extra join and write cost) |
| D5 | Ambiguity candidates | relational `reference_candidates` table (capped at 10) | JSON in evidence only (cannot answer "possible callers of X" efficiently) |
| D6 | Invalidation granularity | file-level reverse import closure + negative-lookup matching (§9) | per-row dependency tracking (more precise, much more code and storage) |
| D7 | Migration `0006` with invariant CHECKs (`resolved ⇔ target present`) | yes; apply to local test DB now, to Supabase only after a separate approval | no CHECKs (invariants only in code) |
| D8 | Extractor changes: lambda-body calls attributed to the enclosing symbol with `in_lambda`; record global/nonlocal writes; `parser_version` | yes, as E1–E5 (E4 optional) | anonymous symbols for lambdas as JS does for callbacks |
| D9 | Python import-root policy | heuristic roots + static read of `pyproject.toml`/`setup.cfg`; ambiguity reported, never guessed | require per-repository configuration; or heuristics only |
| D10 | Benchmark corpus and gates | Tier A synthetic (≈300 sites) + Tier B: **you choose 2–3 permissively licensed Python repos**; ≈200 double-labelled sites; gates as in §14.5 | smaller corpus (wider intervals) or different gates |
| D11 | Builtin names when an unverifiable wildcard import exists in the file | `UNRESOLVED(wildcard_unknown)` (prefer unresolved over wrong) | `EXTERNAL(builtin)` with a caveat |
| D12 | Python version used for builtins and stdlib module lists | the server's running Python, recorded in `resolver_version` evidence; allow a per-repository override later | pin a fixed list (e.g. 3.12) |
| D13 | Scope of Step 3 relationships | calls, imports, INHERITS, OVERRIDES only; **TESTS** edges and non-call REFERENCES in a later step | include TESTS now (needs `is_test` + resolved calls; small); include REFERENCES (needs extractor work) |
| D14 | Retrieval/API additions (§10) | build in R7 after the resolver is measured; frontend after that, separately | build API earlier alongside each phase |
| D15 | Test database | create a local scratch database `patchproof_test` (local only, never Supabase) at the start of R1 | use a Docker Postgres; or skip DB tests (not recommended) |

Nothing will be implemented until you reply on these decisions (at minimum D1–D5, D7–D10, D15 to start R0/R1).

---

## 19. Adding a language (contract, recipe, remaining couplings)

### 19.1 What is shared and what a language owns

| Shared, language-independent (must not change for a new language) | A language provides |
|---|---|
| Schema, migrations, composite FKs, CHECKs, candidates table, `reason_code` (free text) | an **extractor** emitting `FileInfo`/`SymbolInfo`/`CallInfo`/`ImportInfo` (existing models) |
| `row_mapper`, `repository_persistence`, incremental scans, `parser_version` re-extraction | one line in `EXTRACTOR_CLASSES`; its entry in `versions.py` (`PARSER_VERSIONS`, `LINE_RULES` if lines are counted differently) |
| `app/resolution`: `types`, `layer`, `base`, `registry`, `loader`, `sink`, `service` | a **resolver**: subclass of `LanguageResolver`, registered in `registry.RESOLVER_CLASSES`; reads only `LayerView` facts, language-only facts via each fact's `extra` |
| Retrieval layer and its `resolved` semantics; graph views `symbol_edges`, `file_dependencies`, `broken_call_references` | extra **reason codes** via `register_reasons(owner, ...)` (optional) |
| Benchmark harness: label grammar, validator, metrics, baseline, `resolver` predictor, runner | a **benchmark descriptor** (`BenchmarkLanguage`: extensions, comment marker, extractor) and labelled fixtures under `fixtures/<name>/` |
| Evidence format, status semantics, confidence = status, caps for PARTIAL/FAILED | the language's own rules for scopes, modules, receivers, and which caveats lower a status |

Contract details a resolver relies on (documented in `layer.py` / `base.py`):
`LanguageResolver.languages` are values of `files.language`; the view holds only those files; `resolve_imports()` and
(optionally) `resolve_calls()` return one `Resolution` per row keyed by `import_id` / `call_id`; a call links to a symbol
only, an import to a file and/or a symbol; evidence is built with `EvidenceBuilder` (no ids, no timestamps) so re-runs
are byte-identical; `version` is bumped when behaviour changes.

### 19.2 Recipe (in this order, as for Python)

1. **Benchmark first:** register a `BenchmarkLanguage`, write fixtures and hand labels (the validator checks every raw
   reference is labelled), commit them before any resolver code.
2. **Extractor** (or reuse the existing one): add to `EXTRACTOR_CLASSES`, `PARSER_VERSIONS` (and `LINE_RULES`).
3. **Resolver:** subclass `LanguageResolver`, register it; put language reasons in the package `__init__`.
4. Run `pytest tests/benchmarks tests/unit/resolution`: `test_extensibility.py` fails if a shared module imports a language
   package or names a language, and the toy-language tests show what the shared infrastructure must keep supporting.
5. No migration, no change to persistence, orchestration, retrieval, views or the harness.

### 19.3 Couplings that remain (honest list)

* **Extractor conventions are shared vocabulary**, documented in `parser_models.py`: `imported_name == "*"` for a star
  import, import `scope == "MODULE"`, call kinds `NAME`/`ATTRIBUTE`/`DYNAMIC`, symbol types, variable scopes. A new extractor
  must follow them (or the shared mapper/loader needs a documented extension, once, for everyone).
* **Retrieval** reports `line_rule: "python"` in its API for the universal-newline rule (a compatibility value; the rule
  itself is registry data). Renaming it is an API change for a later step.
* **Derived edges**: `INHERITS`/`IMPLEMENTS`/`OVERRIDES` have a generic hook since R4 (`resolve_hierarchy`, optional);
  `TESTS` edges and non-call references have none yet. A language whose "base" notion differs (Java `implements`) maps it
  to `relation="IMPLEMENTS"` in `BaseResolution`; nothing else is shared-code work.
* **Languages that share a module system** (JavaScript/TypeScript) are expected to share one resolver through
  `LanguageResolver.languages`; the mechanism exists and is tested only with single-language resolvers.
* **PR layers**: the loader refuses non-MAIN snapshots (Step 5); the resolver interface is layer-parameterised already.
* Nothing in this section is implemented for any language other than Python and the test-only toy language.

