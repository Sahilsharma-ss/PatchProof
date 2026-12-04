"""
Normalized data models produced by language extractors.

All new fields have defaults, so existing code that constructs these models
with keyword arguments keeps working.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


@dataclass
class ParameterInfo:
    name: str
    type_hint: Optional[str] = None
    default_value: Optional[str] = None
    # POSITIONAL_ONLY | POSITIONAL_OR_KEYWORD | VAR_POSITIONAL
    # | KEYWORD_ONLY | VAR_KEYWORD
    # (Java varargs `String... args` -> VAR_POSITIONAL)
    kind: str = "POSITIONAL_OR_KEYWORD"
    # For destructured parameters (JS/TS): the individual fields of the pattern,
    # e.g. ({ id, active = false }) -> fields [id, active(default false)].
    fields: list["ParameterInfo"] = field(default_factory=list)
    # Declared optional in the source (TypeScript `x?: T`). Not the same as having a default.
    is_optional: bool = False


@dataclass
class VariableInfo:
    name: str
    value: Optional[str] = None
    type_hint: Optional[str] = None
    # GLOBAL | CLASS | INSTANCE | LOCAL
    # (Java: static/interface fields and enum constants -> CLASS, other fields -> INSTANCE)
    scope: str = "LOCAL"
    start_line: int = 0
    end_line: int = 0
    # ASSIGN | ANNOTATED | AUGMENTED | UNPACK | WALRUS | LOOP | WITH
    # | EXCEPT | TYPE_ALIAS
    # | MATCH (Python `case` capture)
    # | GLOBAL_WRITE | NONLOCAL_WRITE  (Python: assignment to a name declared `global` / `nonlocal`;
    #   it rebinds an OUTER name, it does not create a local. scope is GLOBAL for the former.)
    kind: str = "ASSIGN"
    is_constant: bool = False
    is_final: bool = False
    # Qualified name of the function/method that performs the assignment
    # (set for locals and instance attributes).
    defined_in: Optional[str] = None
    # Destructuring / unpacking: access path into the source expression,
    # e.g. "user.email" for `const { email = "x" } = user`, "arr[0]" for `[a] = arr`.
    # (Java for-each: "each(<iterable expr>)")
    source: Optional[str] = None
    # Fallback used when the destructured value is undefined (`email = "x"`).
    default_value: Optional[str] = None
    # Declared optional in the source (TypeScript `phone?: string`).
    is_optional: bool = False
    # Python: dotted callee of a value that is exactly one call (`x = pkg.Engine(cfg)` -> "pkg.Engine"),
    # so receiver typing does not depend on the (truncated) `value` text. None otherwise.
    value_callee: Optional[str] = None
    # Java: declared `private` (a private field is not inherited by subclasses). Stored only when true.
    is_private: bool = False


@dataclass
class CallInfo:
    # None when the callee is not a plain name/attribute (e.g. f()(), a[0]()).
    called_name: Optional[str]
    receiver: Optional[str] = None
    start_line: int = 0
    end_line: int = 0
    # 0-based offset of the call within its line, counted in UTF-8 BYTES (what tree-sitter and
    # Python's ast report), not in characters. They differ on lines with non-ASCII text.
    column: int = 0
    # Full source text of the callee expression, e.g. "os.path.join".
    callee_expr: str = ""
    # NAME | ATTRIBUTE | DYNAMIC | JSX (JSX component usage `<Foo bar={x} />`)
    call_kind: str = "NAME"
    arg_count: int = 0
    # Source text of each argument (capped). An inline function argument is reported as
    # "<anonymous@LINE:COL>", the name its symbol gets when callbacks are extracted.
    # For JSX usage this stays empty; prop names go in keyword_names.
    arguments: list[str] = field(default_factory=list)
    keyword_names: list[str] = field(default_factory=list)
    is_await: bool = False
    # Receiver is the enclosing method's first parameter (self / cls),
    # or `this` in Java.
    is_self_call: bool = False
    # Receiver is a super(...) call.
    is_super_call: bool = False
    # `new Foo(...)` in languages with an explicit constructor-call syntax
    # (JS/TS/Java/C++). Always False for Python, where it is not syntactic.
    # Java also sets it for enum-constant constructor calls and `Foo::new`.
    is_constructor: bool = False
    # Call written as a method/constructor reference (`Foo::bar`, `Foo::new`),
    # not as an invocation. Constructor references also set is_constructor.
    is_method_ref: bool = False
    # Python: the call sits inside a lambda body. It is attributed to the enclosing symbol (a lambda has
    # no symbol of its own) and runs only when the lambda is called.
    in_lambda: bool = False
    # Python: the parameter names bound by the enclosing lambda(s). JS/TS: the parameter names of the inline
    # callbacks (arrow functions / function expressions that are not symbols) around the call, plus "this" when a
    # non-arrow one rebinds it. Java: lambda parameter names, plus "<anonymous>" inside an anonymous class body. A name that is one of them is NOT the module or
    # enclosing-function name of the same spelling, so a resolver must not look it up in those scopes.
    lambda_params: list[str] = field(default_factory=list)
    # Python: the loop-variable names of the comprehensions/generator expressions the call sits inside (they shadow
    # outer names within the comprehension and do not leak out of it).
    comprehension_vars: list[str] = field(default_factory=list)


@dataclass
class ImportInfo:
    module: str
    alias: Optional[str] = None
    imported_names: list[str] = field(default_factory=list)
    # imported name -> alias (only for names that have one)
    name_aliases: dict[str, str] = field(default_factory=dict)
    # Number of leading dots in "from ..x import y" (0 = absolute).
    level: int = 0
    is_relative: bool = False
    is_star: bool = False
    # `import static a.b.C.m;` / `import static a.b.C.*;` (Java).
    is_static: bool = False
    # Absolute dotted module path. For relative imports this requires the
    # extractor to know repo_root; otherwise None.
    resolved_module: Optional[str] = None
    # Dotted module paths this statement could refer to. For
    # "from pkg import name", both "pkg" and "pkg.name" are candidates; the
    # resolver decides by checking which exists in the repository.
    # (Java: every dotted prefix with at least two segments, longest first.)
    candidate_modules: list[str] = field(default_factory=list)
    # "MODULE" or the qualified name of the enclosing function/class.
    scope: str = "MODULE"
    # Inside if/try (optional or guarded import).
    is_conditional: bool = False
    # Inside "if TYPE_CHECKING:".
    is_type_checking: bool = False
    # JS/TS: how the module is named here. "import" = ESM `import`, "reexport" = `export ... from` (binds nothing
    # locally; `alias` / `name_aliases` are the EXPORTED names), "require" = CommonJS require(), "dynamic" = import().
    # Python and Java leave the default.
    kind: str = "import"
    start_line: int = 0
    end_line: int = 0


@dataclass
class ReferenceInfo:
    """
    A reference an entity makes to something else, as WRITTEN (a fact). Used by languages whose constructs are not
    function calls or imports: an HTML `<script src>`, a `<label for>`, a CSS `var(--x)`, a SQL foreign key or table
    reference, a `getElementById('x')`. Resolution (what it denotes) is derived later and stored beside it
    (`entity_references`); the extractor never resolves.
    """
    # Registered kind (app/resolution/reference_kinds.py), e.g. HTML_SCRIPT_SRC, CSS_VAR_USE, SQL_FOREIGN_KEY.
    kind: str
    # The referenced name or path exactly as written (quotes and url() wrappers removed): "./app.js", "#top", "--gap".
    name: str
    start_line: int = 0
    end_line: int = 0
    # 0-based offset within start_line, in UTF-8 bytes (like CallInfo.column).
    column: int = 0
    # Parser symbol_id of the entity that contains the reference; None = the file itself.
    owner: Optional[str] = None
    # Kind-specific context that is part of the reference's identity (a SQL table qualifier, the CSS property a
    # var() sits in, the form a label belongs to ...).
    qualifier: Optional[str] = None
    # The value is built at run time (a template, a concatenation, a variable): the extractor kept what it saw but
    # a resolver must not guess the target.
    dynamic: bool = False
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass
class SymbolInfo:
    name: str
    # CLASS | FUNCTION | METHOD, plus INTERFACE | ENUM | STRUCT | NAMESPACE
    # | TRAIT | TYPE_ALIAS for languages that have them.
    # (Java: CLASS incl. records, INTERFACE incl. annotation types, ENUM,
    # METHOD incl. constructors.)
    symbol_type: str
    start_line: int
    end_line: int
    qualified_name: str = ""
    parent_name: Optional[str] = None
    parameters: list[ParameterInfo] = field(default_factory=list)
    return_type: Optional[str] = None
    decorators: list[str] = field(default_factory=list)
    # Generic type parameters with their bounds as written, e.g.
    # ["T", "ID", "R extends Comparable<R>"] (Java/TS/C++ ...).
    type_parameters: list[str] = field(default_factory=list)
    # What this type EXTENDS (superclass; for an interface, its parent interfaces).
    base_classes: list[str] = field(default_factory=list)
    # What a class IMPLEMENTS (TS/Java `implements`). Kept apart from base_classes so an
    # `implements` clause cannot later be mistaken for inheritance.
    interfaces: list[str] = field(default_factory=list)
    variables: list[VariableInfo] = field(default_factory=list)
    calls: list[CallInfo] = field(default_factory=list)
    children: list["SymbolInfo"] = field(default_factory=list)

    # ---- identity ----
    # Unique within the repository: "<relative_path>::<qualified_name>",
    # with "#N" appended for repeated definitions (overloads, property setters).
    symbol_id: str = ""
    definition_index: int = 0

    # ---- source info ----
    # First line including decorators (start_line is the def/class line).
    decorated_start_line: int = 0
    signature: str = ""
    docstring: Optional[str] = None
    body_hash: str = ""
    source: Optional[str] = None

    # ---- access control (language-independent) ----
    # Normalized: public | protected | private | package | None (not applicable,
    # e.g. Java local classes).
    visibility: Optional[str] = None
    # Keywords exactly as written in source (e.g. synchronized, virtual,
    # constexpr, readonly). `tags` holds the normalized cross-language ones.
    modifiers: list[str] = field(default_factory=list)

    # ---- semantics (purely syntactic facts) ----
    # Normalized vocabulary shared by all languages: async, static, abstract,
    # final, constructor, property, generator, nested, override, ...
    # (Python also emits staticmethod, classmethod, dunder, dataclass, ...)
    # (Java also emits interface, enum, record, annotation_type,
    # compact_constructor, annotation_element, sealed, non_sealed, native,
    # synchronized, default, local, varargs, exported, entrypoint.)
    tags: list[str] = field(default_factory=list)
    class_keywords: dict[str, str] = field(default_factory=dict)
    complexity: int = 1
    raises: list[str] = field(default_factory=list)
    handled_exceptions: list[str] = field(default_factory=list)
    global_declarations: list[str] = field(default_factory=list)
    nonlocal_declarations: list[str] = field(default_factory=list)
    # Attributes assigned via self.x / cls.x (methods) or aggregated (classes).
    # (Java: this.x = ... or bare field writes.)
    instance_attributes: list[VariableInfo] = field(default_factory=list)
    # self.x / cls.x attributes read or written in this function.
    # (Java: this.x or bare field names.)
    accessed_attributes: list[str] = field(default_factory=list)
    # Names read but not bound in this scope (globals, builtins, closure vars).
    free_names: list[str] = field(default_factory=list)
    # name -> CAPTURED (enclosing function/namespace) | IMPORT | MODULE (module-level
    # declaration) | BUILTIN (known runtime global) | UNRESOLVED. Covers every free_names entry.
    # Java additionally uses WILDCARD (could come from a wildcard import) and
    # PACKAGE (probably a same-package type).
    free_name_kinds: dict[str, str] = field(default_factory=dict)
    # name -> module/package candidates the resolver should try (Java: wildcard-import
    # packages and the file's own package) for WILDCARD / PACKAGE names.
    free_name_candidates: dict[str, list[str]] = field(default_factory=dict)
    # Entity facts that have no home in the programming-language fields above (HTML tag/id/classes/attributes, CSS
    # selector and declarations, SQL column types and constraints, ...). JSON-compatible; stored as extra["attrs"].
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass
class FileInfo:
    file_path: str
    # NOTE: extractors must set this (BaseExtractor._new_file_info should use
    # `self.language`); the default only applies to hand-built instances.
    language: str = "python"
    start_line: int = 1
    end_line: int = 1
    imports: list[ImportInfo] = field(default_factory=list)
    global_variables: list[VariableInfo] = field(default_factory=list)
    symbols: list[SymbolInfo] = field(default_factory=list)

    relative_path: str = ""
    # (Java: "<package>.<PrimaryType>")
    module_name: Optional[str] = None
    # Declared package/namespace (Java `package a.b;`), None for the default package.
    package_name: Optional[str] = None
    docstring: Optional[str] = None
    # Names listed in __all__, if statically determinable.
    # (Java: names of public top-level types.)
    exports: list[str] = field(default_factory=list)
    # Exported (public) name -> the local name it refers to, when statically known:
    # {"helper": "internalHelper", "default": "Shape"}. JS/TS only; empty elsewhere.
    export_targets: dict[str, str] = field(default_factory=dict)
    # Calls executed at import time (module level, incl. __main__ guard).
    # (Always empty for Java.)
    module_calls: list[CallInfo] = field(default_factory=list)
    # Python: `if __name__ == "__main__"`. Java: a `public static void main(String[])` exists.
    has_main_guard: bool = False
    # Leading directive prologue strings, e.g. ["use strict"] / ["use client"] (JS/TS).
    directives: list[str] = field(default_factory=list)
    # JS/TS: how this file exports. "esm" (export statements only), "cjs" (module.exports / exports.x only),
    # "mixed" (both), None (no exports). A require() of a cjs file yields module.exports; of an esm file its namespace.
    module_system: Optional[str] = None
    # JS/TS: the export list cannot be fully known statically (`module.exports = {...spread}`, `= someCall()`).
    exports_opaque: bool = False
    encoding: str = "utf-8"
    content_hash: str = ""
    # Set when the file could not be read/parsed; other fields are partial.
    parse_error: Optional[str] = None
    # References made by the file's entities that are not imports or calls (see ReferenceInfo).
    references: list[ReferenceInfo] = field(default_factory=list)
    # File-level facts of languages with their own (doctype, SQL dialect, charset ...). Stored as extra["attrs"].
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
    
    
    
    # Standardized output using FileInfo, SymbolInfo, ImportInfo, and other models.