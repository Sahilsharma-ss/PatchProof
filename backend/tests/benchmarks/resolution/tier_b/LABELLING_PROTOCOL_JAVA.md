
# Tier B labelling protocol: Java

You are labelling reference sites (calls, imports, base types) of a real Java code base so that a static reference resolver can be
scored against YOUR answers. Your answers must come from the source code and the rules of Java (the Java Language Specification,
overload resolution, scoping) only.

## Independence rules (important)

* Work from the source in the directory you are given, and from your own knowledge of Java and the JDK.
* Do NOT open, read, search or run anything under `/Users/ashirwadkumar/Desktop/Patch Proof/PatchProof/backend`, `.../frontend` or any
  other PatchProof directory: it contains the resolver being evaluated and other people's labels. Do not look for other labellers' files.
* Do not guess to be quick. If a site cannot be determined statically, say so with the right reason.
* You may use Read, Grep and shell tools (`grep`, `ls`, `sed -n`) on the source directory. Do not execute or compile the code.

## What you receive

A sheet: one JSON object per line with `id`, `file`, `line`, `kind` (`call` | `import` | `base`), `expression`, `context` (source lines
around the site, the site line marked with `>`), and for calls `call_kind`, `receiver`, `enclosing_symbol`.
Paths are relative to the source directory (a file is `org/example/util/Foo.java`; the directory holds the MAIN sources of one
project, `src/main/java` of a Maven module, and nothing else: no tests, no generated code, no `module-info.java`).
Every class of the project is in that directory; a class that is not there is outside the project (JDK or a library).

* `call`: the call whose callee expression is `expression` on `line` (the first such call on the line unless the id ends `#1`, ...).
  `new X(...)` is a call of `X` (a constructor call). `this(...)` / `super(...)` as the first statement of a constructor are calls of a
  constructor. A method reference `X::m` is a call of `m` on `X` (`X::new` a constructor call of `X`).
* `import`: `expression` is `package:Name` for `import package.Name;` (`package` is everything before the last dot, so a nested type
  `import a.b.Outer.Inner;` is `a.b.Outer:Inner`), `package:*` for `import package.*;`. A static import `import static a.b.C.m;` is
  `a.b.C:m` and `import static a.b.C.*;` is `a.b.C:*`.
* `base`: `expression` is a type after `extends` or `implements` of the class or interface on `line` (one site per type).

## What to decide

Say what the site refers to, as a careful programmer (or the compiler) reading the code would, using ONLY: this project's source, the rules
of Java (type-name scoping: type parameters, local and member types, single-type imports, the same file, the same package, on-demand
imports, `java.lang`; inheritance of members and visibility; overload resolution by arity, argument types, boxing and widening, varargs
and most-specific selection; static vs instance members; `this`/`super`) and which classes are in the JDK or a library.
You do NOT know the contents of libraries, and you may use JDK knowledge only to decide that something is NOT in this project.

Verdicts:

1. `internal` - it refers to ONE definition inside this project.
   * `target`: `path::qualified_name` as the source defines it (`Class.method`, `Outer.Inner`, `Outer.Inner.method`, `Class`, a field's
     class is not a target). When the name is overloaded (several methods or constructors of the same name in the class that declares
     it) append `@line` with the line of the declaration chosen by Java's overload resolution: `path::Parser.parse@120`.
     For a constructor call the target is the constructor declaration `path::C.C@line` (a constructor is named like its class; with `@line`
     of the chosen overload; a class with exactly one constructor still needs no `@line`); a class with NO declared constructor
     (default constructor) gives the CLASS `path::C`. A static-imported constant or field gives just the file path. An import gives the
     class (or member) it names; an on-demand import `import a.b.*` of a package of this project is `unresolvable` / `package_wildcard`.
     A base type gives its class or interface definition.
   * `tier`: `exact` if the compiler would bind it from the declarations alone (a call of a method found in the declared type of the
     receiver, a static call `Class.m()`, an unqualified call of a method of this or an enclosing class, `super.m()`, `new C(...)`,
     an explicitly typed local/field/parameter receiver). `inferred` only when you must rely on an assumption the declarations do not
     prove: a receiver typed by `var` from a complex initializer, a lambda parameter whose type you inferred from a generic method, a type-variable bound,
     a link that passes through a file that is only partly valid Java, a call whose arguments' types you could not all establish but only one overload can apply.
   * Dynamic dispatch is NOT an assumption: `x.m()` with `x` declared as class `C` is `exact` and the target is `C.m` as declared in `C` or the
     nearest superclass (or interface) of `C` that declares it, not an override.
2. `external` - it refers to something outside the project.
   * `origin`: `stdlib` (JDK: `java.*`, `javax.*`, `jdk.*`, `sun.*`) or `third_party` (anything else: other libraries and other modules).
   * `ext_path`: the fully qualified dotted name of the member or type (`java.util.List.of`, `java.lang.String.valueOf`,
     `com.google.gson.annotations.SerializedName`).
   * Use it only when the target is surely outside the project: a type imported from outside or a `java.lang` class, a method called on a
     receiver whose declared type is a JDK / library class, or an inherited member of a JDK supertype.
     A call on a receiver whose type you cannot establish is NOT covered: label it `unresolvable` / `untyped_receiver`.
     A call whose receiver is the RESULT of an external call (`String.valueOf(x).length()`) needs the return type of a library method: `unresolvable` / `untyped_receiver`.
3. `ambiguous` - statically it can refer to two or more definitions of this project and the declarations do not decide which
   (two on-demand imports that both provide the simple name, overloads you cannot choose between because an argument's type is unknown).
   `candidates`: at least two `path::qualified_name[@line]` strings. If it can only be one of them, it is `internal`.
4. `unresolvable` - it cannot be determined statically. `reason` (closest):
   * `untyped_receiver` a call on a value whose type you cannot establish (an expression whose type needs a library method's return type, a lambda
     parameter of unknown type, a `var` from such an expression, a generic type variable without a project bound)
   * `callable_value` not used in Java; do not use
   * `name_not_found` a simple name or type defined nowhere visible (not in the project, not in `java.lang`, not imported)
   * `member_not_found` the receiver type is a class of this project that has no such method/field and no supertype outside the project could add it
   * `external_base` the member would have to come from a supertype outside the project (`extends SomeLibraryClass`) and is not declared in the project
   * `mro_incomplete` a supertype in the hierarchy cannot be found
   * `overloaded` the overloads cannot be narrowed to one (use `ambiguous` instead when you can name the candidates)
   * `package_wildcard` an on-demand import `import a.b.*` of a package that IS in the project (which class it provides depends on the use)
   * `wildcard_unknown` the simple name could come from one of several on-demand imports of packages outside the project
   * `unsupported_construct` anything else that static analysis cannot handle (calls inside an anonymous class body that could be a member of that class,
     expressions needing full generic type inference, `switch` expression results...)
   * `module_not_found` a single-type import of a class that is neither in the project nor plainly a JDK class / library you can name

Notes: a local variable, parameter, field or lambda parameter named like a type hides the type in an expression; a private member is not
inherited by a subclass (but nested classes see the private members of their outer classes); a method of an enclosing class is found by
an unqualified call only if no closer enclosing class has a method of that name; `java.lang` classes (`String`, `Math`, `Object`, ...) are implicit
imports unless the project declares a class of that name in the same package.
Note on generics: erase them: `List<Foo> xs; xs.get(0).bar()` needs `List.get`'s return type, which is `Foo` by the declared type argument; if you can
establish the element type from the declaration with certainty it is `exact`/`inferred`; if it needs more than a plain type argument, it is `untyped_receiver`.

## Output

Write JSON lines to the output path you are given, ONE LINE PER SHEET ENTRY, in the same order, each with the sheet's `id` and:

    {"id": "...", "verdict": "internal|external|ambiguous|unresolvable",
     "target": "path::qualname[@line]", "tier": "exact|inferred",     (internal)
     "origin": "stdlib|third_party", "ext_path": "java.util.List.of",  (external)
     "candidates": ["path::qualname[@line]", "path::qualname[@line]"],  (ambiguous)
     "reason": "<one of the reasons above>",                          (unresolvable)
     "tags": ["short", "labels"], "note": "one short sentence on why"}

Include only the fields that belong to your verdict. Verify every `target` path, qualified name and `@line` really exists (grep for the
`class` / method / constructor declaration; the line is the line where the declaration starts after its annotation lines, normally the line holding the name). A wrong or non-existing target makes the line invalid.
When finished, reply with: how many sites you labelled, and the ids of any sites you found genuinely hard (and why), in under 150 words.
