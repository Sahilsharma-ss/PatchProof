# Tier B labelling protocol

You are labelling reference sites (calls, imports, base classes) of a real Python package so that a static reference resolver
can be scored against YOUR answers. Your answers must come from the source code and the rules of Python only.

## Independence rules (important)

* Work from the package source in the directory you are given, and from your own knowledge of Python.
* Do NOT open, read, search or run anything under `/Users/ashirwadkumar/Desktop/Patch Proof/PatchProof/backend` or any other
  PatchProof directory: it contains the resolver being evaluated and other people's labels. Do not look for other labellers' files.
* Do not guess to be quick. If a site cannot be determined statically, say so with the right reason.
* You may use Read, Grep and shell tools (`grep`, `ls`, `sed -n`) on the package directory. Do not execute the package.

## What you receive

A sheet: one JSON object per line with `id`, `file`, `line`, `kind` (`call` | `import` | `base`), `expression`, `context` (source lines
around the site, the site line marked with `>`), and for calls `call_kind`, `receiver`, `enclosing_symbol`.
Paths are relative to the corpus directory (so a file is `anyio/_core/_exceptions.py`).

* `call`: the call whose callee expression is `expression` on `line` (if the same expression appears twice on the line, it is the first
  one unless the id ends with `#1`, then the second, ...).
* `import`: `expression` is `module` or `module:name`. Relative modules keep their dots (`._core._exceptions:TaskNotFinished` means
  `from ._core._exceptions import TaskNotFinished`). `module:*` is a star import.
* `base`: `expression` is one base class as written in the `class` statement on `line`.

## What to decide

Say what the site refers to, as a careful programmer reading the code would, using ONLY: this package's source, Python's language rules
(scoping, imports, MRO, `super()`, constructors), and which names are builtins / standard library / third-party packages. You do NOT
know the contents of external modules (so you cannot tell what a star import from an external module provides).

Verdicts:

1. `internal` - it refers to ONE definition inside this package.
   * `target`: `path::qualified_name` (qualified name as in the source, e.g. `Class.method`, `outer.inner`, `Class`). For a module (an
     import of a submodule, `import pkg.mod`) or a module-level variable, give just the file path, e.g. `anyio/_core/_exceptions.py`.
   * `tier`: `exact` if it follows from scoping/imports alone (module-level function, imported function, `Class.method` through the named
     class, constructor `Class(...)`, a method found through the named class's inheritance); `inferred` if it needs an assumption: `self.m()`
     / `cls.m()` / `super().m()` (a subclass may override), a receiver whose type comes from an annotation, an assignment `x = C()`, a return
     annotation or an attribute assignment, a decorator you cannot see through, or a name that is rebound only through an alias.
   * A constructor call `C(...)` refers to the CLASS `C` (not `__init__`). A `from m import n` import refers to the definition of `n`
     (follow re-exports through `__init__.py` to where it is defined). A base class refers to its class definition.
2. `external` - it refers to something outside the package.
   * `origin`: `builtin` (Python builtins such as `len`, `isinstance`, `super`, `Exception`), `stdlib` (standard library module), or
     `third_party` (any other installed distribution).
   * `ext_path`: the dotted name, e.g. `os.path.join`, `collections.OrderedDict`, `len`, `typing.TypeVar`.
   * Use it only when the target is surely outside the package (a name imported from outside, a builtin, a method of an object whose class
     is surely external and cannot be an internal subclass is NOT covered: label those `unresolvable` with `untyped_receiver`).
3. `ambiguous` - statically it can refer to two or more specific definitions of this package and which one cannot be decided (a name
   defined in two branches of an `if`/`try`, the same module name provided under two import roots, a receiver that is one of several known
   classes). `candidates`: at least two `path::qualified_name` strings. If it can only be one of them, it is `internal`.
4. `unresolvable` - it cannot be determined statically. `reason` (pick the closest):
   * `dynamic_callee` the callee is computed (`table[k]()`, `f()()`, `getattr(...)()`)
   * `untyped_receiver` an attribute call on a value whose type you cannot establish (unannotated parameter, result of an untyped call,
     loop variable, `with ... as x`, container element, instance of an external class)
   * `callable_value` a call of a name that is a parameter / loop variable / local variable holding an unknown callable
   * `rebound` a name assigned more than once so that you cannot say which value it has
   * `name_not_found` a name that is not defined anywhere statically visible (and is not a builtin)
   * `member_not_found` an attribute that does not exist on the (known) module or class
   * `external_base` the member would have to come from an external base class that you cannot see
   * `mro_incomplete` the class hierarchy is not fully known (a base is dynamic/unresolvable)
   * `wildcard_unknown` could come from a star import of an external/unknown module
   * `import_unresolved` the name is bound by an import that you cannot resolve to a definition
   * `module_not_found` a relative import or module path that does not exist in the package
   * `unsupported_construct` anything else that static analysis cannot handle

Trust annotations (an annotated parameter has that type; label `inferred`). Treat `self` in a method as an instance of the enclosing class.
`TYPE_CHECKING`-only imports do not exist at run time. Code in `try/except ImportError` fallbacks may bind the same name twice.

## Output

Write JSON lines to the output path you are given, ONE LINE PER SHEET ENTRY, in the same order, each with the sheet's `id` and:

    {"id": "...", "verdict": "internal|external|ambiguous|unresolvable",
     "target": "path::qualname", "tier": "exact|inferred",           (internal)
     "origin": "builtin|stdlib|third_party", "ext_path": "os.path.join",   (external)
     "candidates": ["path::qualname", "path::qualname"],            (ambiguous)
     "reason": "<one of the reasons above>",                         (unresolvable)
     "tags": ["short", "labels"], "note": "one short sentence on why"}

Include only the fields that belong to your verdict. Verify every `target` path and qualified name really exists (grep for the
`def`/`class`). A wrong or non-existing target makes the line invalid.
When finished, reply with: how many sites you labelled, and the ids of any sites you found genuinely hard (and why), in under 150 words.
