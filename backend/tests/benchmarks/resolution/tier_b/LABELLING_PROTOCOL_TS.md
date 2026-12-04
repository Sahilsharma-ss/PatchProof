# Tier B labelling protocol: TypeScript

You are labelling reference sites (calls, imports, base classes) of a real TypeScript package so that a static reference resolver
can be scored against YOUR answers. Your answers must come from the source code and the rules of TypeScript (and JavaScript) only.

## Independence rules (important)

* Work from the package source in the directory you are given, and from your own knowledge of TypeScript / JavaScript / Node.
* Do NOT open, read, search or run anything under `/Users/ashirwadkumar/Desktop/Patch Proof/PatchProof/backend`, `.../frontend` or any
  other PatchProof directory: it contains the resolver being evaluated and other people's labels. Do not look for other labellers' files.
* Do not guess to be quick. If a site cannot be determined statically, say so with the right reason.
* You may use Read, Grep and shell tools (`grep`, `ls`, `sed -n`) on the package directory. Do not execute the package.

## What you receive

A sheet: one JSON object per line with `id`, `file`, `line`, `kind` (`call` | `import` | `base`), `expression`, `context` (source lines
around the site, the site line marked with `>`), and for calls `call_kind`, `receiver`, `enclosing_symbol`.
Paths are relative to the corpus directory (so a file is `lib/util/foo.js`). Only `.ts .tsx .mts .cts` files of the package are
in scope (declaration files `.d.ts` were removed); a relative import of a file that is not there (JSON, CSS, plain JavaScript) does not resolve to a definition.
A specifier written with a `.js` extension (`./a.js`) names the TypeScript file that compiles to it (`./a.ts` or `./a.tsx`).

* `call`: the call whose callee expression is `expression` on `line` (the first such call on the line unless the id ends `#1`, ...).
  `new X(...)` is a call of `X` (a constructor call). A JSX tag `<Foo />` is a call of `Foo` (call_kind JSX).
* `import`: `expression` is `module` or `module:name`. `module:default` is a default import, `module:*` a namespace import
  (`import * as ns`) or `export * from`, a bare `module` is a side-effect import or `require("module")` bound as a whole.
  `module:name` is `import { name }`, `export { name } from`, `const { name } = require(module)` or `require(module).name`.
* `base`: `expression` is the expression after `extends` in the class on `line`.

## What to decide

Say what the site refers to, as a careful programmer reading the code would, using ONLY: this package's source, JavaScript's rules
(scoping, hoisting, `this`, classes, ES modules, interfaces, abstract classes, overloads, namespaces, enums, declaration merging, the separate type and value spaces) and which
names are language globals / Node core modules / npm packages. You do NOT know the contents of external packages.

Verdicts:

1. `internal` - it refers to ONE definition inside this package.
   * `target`: `path::qualified_name` as the source defines it (`Class.method`, `outer.inner`, `Class`, `func`). For a module (a
     namespace import, `require(...)` of a module whose `module.exports` is an object, a side-effect import) or a module-level variable,
     give just the file path. For `module.exports = function name(){}` / `= Class` the target is that function / class.
   * `tier`: `exact` if it follows from scoping and module resolution alone (a declared function, an imported function, `Class.staticMethod`,
     `super.m()`, `super(...)`, `new Class()` itself, `new Class().method()`, a namespace member); `inferred` if it needs an assumption: `this.m()` (a subclass
     may override), a receiver whose class comes from a type annotation (`x: C`, a property declaration, a parameter property, a function's
     return type, `as C`), from `const x = new C()` or from `this.attr = new C()`, a call through an interface-typed receiver (target: the
     interface's method), a link that goes through a file that is only partly valid TypeScript.
   * Overload signatures and their implementation are ONE function: the target is the function name. An interface and a value with the same
     name merge: a call refers to the value. For a method of an interface the target is `Interface.method`.
   * A constructor call refers to the CLASS (or constructor function), not its `constructor` method. An import refers to the definition
     (follow `export { x } from`, `export *`, `module.exports = ...` to where it is defined). A base class refers to its class definition.
   * Relative specifiers: `./a` may be `a.js`, `a.jsx`, `a.mjs`, `a.cjs` or `a/index.js` (a file before a directory).
2. `external` - it refers to something outside the package.
   * `origin`: `builtin` (JavaScript / runtime globals: `console`, `Object`, `Math`, `Promise`, `JSON`, `setTimeout`, `process`, `Buffer`...),
     `stdlib` (Node core modules: `fs`, `path`, `node:util`, `events`...), or `third_party` (any other npm package).
   * `ext_path`: dotted name, e.g. `fs.readFileSync`, `Object.keys`, `events`.
   * Use it only when the target is surely outside the package: a name imported from outside, a global. A method of an object whose class
     is external (an array, a string, a Map, a Promise, an instance of an imported class) is NOT covered: label it `unresolvable` /
     `untyped_receiver`.
3. `ambiguous` - statically it can refer to two or more specific definitions of this package and which one cannot be decided (a function
   declared in both branches of an `if`, `./a` provided by both `a.js` and `a.jsx`, two `export *` sources providing the same name).
   `candidates`: at least two `path::qualified_name` strings. If it can only be one of them, it is `internal`.
4. `unresolvable` - it cannot be determined statically. `reason` (closest):
   * `dynamic_callee` the callee is computed (`table[k]()`, `f()()`, `(0, f)()`)
   * `untyped_receiver` an attribute call on a value whose type you cannot establish (an unannotated or `any`/`unknown` parameter, a type
     parameter `T`, a value of an external or library type, an array element, `this` inside a plain function expression)
   * `union_type` the receiver's declared type is a union of several types (`A | B`, not just `A | null`) so the member cannot be pinned down
   * `callable_value` a call of a name that is a parameter / callback parameter / local variable holding an unknown function
   * `rebound` a name declared or assigned more than once so that you cannot say which one applies
   * `name_not_found` a name defined nowhere visible and not a global
   * `member_not_found` a property that does not exist on the (known) module, class or instance
   * `external_base` the member would have to come from an external base class (`extends EventEmitter`)
   * `mro_incomplete` the class hierarchy is not fully known (a base is dynamic or unresolved)
   * `wildcard_unknown` could come from an `export *` of an external or unknown module
   * `opaque_exports` the module builds its exports dynamically (`module.exports = { ...other }`, assigned in a loop) so a name cannot be ruled out
   * `import_unresolved` the name is bound by an import that you cannot resolve to a definition
   * `module_not_found` a relative path that is not a JavaScript file of this package, or a bare path that may be a project alias
   * `alias_unsupported` a path alias such as `@/x`, `~/x`, `#x`
   * `asset_module` a JSON / CSS / image import
   * `unsupported_construct` anything else that static analysis cannot handle (`extends mixin(A)`, `extends (cond ? A : B)`)

Notes: a parameter, a callback parameter, a destructured binding or a block-level `const` hides an outer name of the same spelling; `this` in
an arrow function is the enclosing method's `this`, in a function expression it is not; a getter/setter is not a call target;
Type-only imports (`import type`) bind types, not values. A type parameter hides a class of the same name.

## Output

Write JSON lines to the output path you are given, ONE LINE PER SHEET ENTRY, in the same order, each with the sheet's `id` and:

    {"id": "...", "verdict": "internal|external|ambiguous|unresolvable",
     "target": "path::qualname", "tier": "exact|inferred",           (internal)
     "origin": "builtin|stdlib|third_party", "ext_path": "fs.readFileSync",   (external)
     "candidates": ["path::qualname", "path::qualname"],            (ambiguous)
     "reason": "<one of the reasons above>",                         (unresolvable)
     "tags": ["short", "labels"], "note": "one short sentence on why"}

Include only the fields that belong to your verdict. Verify every `target` path and qualified name really exists (grep for the
`function` / `class` / method definition). A wrong or non-existing target makes the line invalid.
When finished, reply with: how many sites you labelled, and the ids of any sites you found genuinely hard (and why), in under 150 words.
