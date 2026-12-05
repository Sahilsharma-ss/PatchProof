"""
JavaScript extractor (tree-sitter). Handles .js .jsx .mjs .cjs.

Reports syntactic facts only; cross-file resolution belongs to
dependency_resolver.py and framework meaning (React / Express / Next / ...) belongs to
framework analyzers that consume this output. The extractor keeps the facts those
analyzers need (call arguments, JSX usage, callbacks, object-literal handlers) without
hard-coding any framework.

Conventions specific to JS (so the resolver knows what it gets):
  * FileInfo.module_name        repo-relative path without extension, "/index" removed.
  * FileInfo.directives         leading directive strings: ["use strict"], ["use client"].
  * ImportInfo.imported_names   "default" for default imports, "*" for namespace
                                imports (with is_star=True and alias=<local name>).
  * ImportInfo.level            1 for "./x", 2 for "../x", 3 for "../../x"; 0 for packages.
  * ImportInfo.resolved_module  repo-relative path without extension for relative
                                specifiers, the package specifier otherwise.
  * ImportInfo.candidate_modules  concrete file paths the resolver should try.
  * require("x") / import("x") (also with a no-substitution template literal) are
    ImportInfo entries, not calls.
  * CallInfo.arguments          source text of every argument (capped). Inline function
                                arguments appear as "<anonymous@LINE:COL>".
                                `app.get("/u/:id", auth, handler)` ->
                                arguments ['"/u/:id"', 'auth', 'handler'].
  * JSX usage                   `<Card title="x" {...rest} />` is a CallInfo with
                                call_kind="JSX", called_name="Card" (member form
                                `<UI.Card>`: receiver "UI", called_name "Card"),
                                keyword_names=["title", "..."] and arg_count=#props.
                                Lower-case (intrinsic) elements like <div> are not calls.
  * Callbacks                   Anonymous function arguments of "registrar" calls become
                                their own symbols (name "<anonymous@LINE:COL>", tags
                                "anonymous", "callback"): route/middleware registration
                                (`app.get/post/put/delete/patch/all/use/route/param`,
                                `router.*`), event registration (`on`, `once`,
                                `addListener`, `addEventListener`, `listen`) and test
                                blocks (`describe/it/test/before*/after*`). Their calls
                                belong to the callback, not to the enclosing scope.
                                Disable with extract_callbacks=False; extract_anonymous=True
                                makes *every* anonymous function a symbol.
  * Object-literal handlers     Methods and function-valued properties of an object that
                                is assigned to a variable, `module.exports`, `exports.x`
                                or `export default` become METHOD symbols owned by that
                                name (tag "object_method"), e.g. `userController.getUser`.
                                parent_name points at the owner name even though the
                                owner is a variable, not a symbol.
  * React tags                  "react_component": capitalised function/arrow (or default
                                export) whose body renders JSX / createElement, or a class
                                extending (React.)Component / PureComponent
                                (also "class_component"). "react_hook": function named
                                useXxx. "uses_hooks": body calls useXxx(). "hoc" plus the
                                wrapper name (memo, forwardRef, observer): the inner
                                function of `const X = memo(forwardRef(...))` is the
                                symbol "X".
  * Anonymous callbacks / object-literal methods that are not covered above are scanned
    inline: their calls belong to the enclosing symbol (or to module_calls at top level,
    which therefore means "lexically at module level", not strictly "run at import time").
  * Only declarations (const/let/var) are recorded as variables, not reassignments.
  * `this.x = ...` is recorded as an instance attribute inside methods and inside
    constructor functions (capitalised function names).
  * Syntax errors do not stop extraction: tree-sitter recovers, the partial result is
    returned and FileInfo.parse_error is set to the first error location.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import tree_sitter_javascript as _tsjs
from tree_sitter import Language, Node, Parser

from app.services.parser.extractors.base_extractor import BaseExtractor
from app.services.parser.models.parser_models import (
    CallInfo,
    FileInfo,
    ImportInfo,
    ParameterInfo,
    SymbolInfo,
    VariableInfo,
)

_FUNC_DECLS = {"function_declaration", "generator_function_declaration"}
_FUNC_EXPRS = {"arrow_function", "function_expression", "generator_function", "function"}
_CLASS_EXPRS = {"class"}
_NON_ARROW_THIS = {"function_expression", "generator_function", "function", "method_definition"}
_BRANCH_TYPES = {
    "if_statement", "for_statement", "for_in_statement", "while_statement",
    "do_statement", "catch_clause", "ternary_expression",
}
_COND_TYPES = {"if_statement", "try_statement", "ternary_expression", "switch_case"}
_JSX_TYPES = {"jsx_element", "jsx_self_closing_element", "jsx_fragment"}
_WS = re.compile(r"\s+")
_MAIN_GUARD = re.compile(r"require\.main\s*===?\s*module")

# Syntax that is valid but that the pinned tree-sitter grammars reject (see docs/20_M1_Validation.md).
# A file that fails to parse is retried on a SAME-LENGTH copy with the offending bytes blanked, so every byte
# offset (and therefore every line, column and source slice) is unchanged; text is always read from the original.
# JSX text: a bare `&` or `&&` (`<Label>Distance & Travel</Label>`) is legal JSX but the grammar expects an entity.
# Linear on purpose: the run is matched without requiring `&` inside the pattern. An earlier version put `&` in the middle
# (`>([^<>{}]*&[^<>{}]*)<`), which re-scanned the rest of the run for every `&` when no `<` followed: quadratic.
_JSX_TEXT_RUN = re.compile(rb">([^<>{}]*)(?=<)")
_BARE_AMP = re.compile(rb"&(?!#?[A-Za-z0-9]+;)")
_LINE_SPLIT = re.compile(r"\r\n|\r|\n")
_HOOK = re.compile(r"^use[A-Z0-9]")
_REACT_BASE = re.compile(r"(?:^|\.)(?:Pure)?Component$")
_REACT_WRAPPERS = frozenset({"memo", "forwardRef", "observer"})
# Calls whose inline function arguments are extracted as callback symbols.
_HTTP_METHODS = frozenset({
    "get", "post", "put", "delete", "patch", "all", "head", "options", "route", "param",
})
_REGISTRAR_METHODS = _HTTP_METHODS | frozenset({
    "use", "on", "once", "addListener", "addEventListener", "listen",
})
_TEST_FUNCS = frozenset({
    "describe", "it", "test", "suite", "context", "specify",
    "beforeEach", "afterEach", "beforeAll", "afterAll", "before", "after",
})
# Runtime globals (ECMAScript + Node + common browser APIs): never reported as UNRESOLVED.
_JS_GLOBALS = frozenset("""
undefined NaN Infinity globalThis Object Function Array String Number Boolean Symbol BigInt Math Date
RegExp Error TypeError RangeError SyntaxError ReferenceError EvalError URIError AggregateError JSON
Promise Map Set WeakMap WeakSet WeakRef Proxy Reflect Intl ArrayBuffer SharedArrayBuffer DataView
Uint8Array Int8Array Uint16Array Int16Array Uint32Array Int32Array Float32Array Float64Array
BigInt64Array BigUint64Array Atomics Iterator console process Buffer require module exports
__dirname __filename global setTimeout clearTimeout setInterval clearInterval setImmediate
clearImmediate queueMicrotask structuredClone URL URLSearchParams TextEncoder TextDecoder
AbortController AbortSignal Event EventTarget fetch Headers Request Response FormData Blob File
atob btoa performance crypto window document navigator location history localStorage sessionStorage
alert confirm prompt requestAnimationFrame cancelAnimationFrame parseInt parseFloat isNaN isFinite
encodeURI encodeURIComponent decodeURI decodeURIComponent escape unescape eval arguments
describe it test expect jest vi beforeEach afterEach beforeAll afterAll suite context specify
before after
""".split())


@dataclass
class _Decl:
    node: Node                    # function / class / method node
    name: str
    kind: str                     # "class" | "function" | "method"
    outer: Node                   # node that defines the symbol's own line span
    owner: Optional[str] = None   # explicit owner (e.g. Foo for Foo.prototype.bar = ...)
    tags: list[str] = field(default_factory=list)
    is_static: bool = False
    this_kind: Optional[str] = None   # `this` inherited from the enclosing scope (arrows)


@dataclass
class _Scan:
    scope: str
    owner: Optional[str] = None
    this_kind: Optional[str] = None       # "INSTANCE" | "CLASS" | None
    variables: list[VariableInfo] = field(default_factory=list)
    instance_attrs: list[VariableInfo] = field(default_factory=list)
    calls: list[CallInfo] = field(default_factory=list)
    raises: list[str] = field(default_factory=list)
    handled: list[str] = field(default_factory=list)
    decls: list[_Decl] = field(default_factory=list)
    attrs: set[str] = field(default_factory=set)
    complexity: int = 1
    declared: set[str] = field(default_factory=set)   # names bound in this scope
    loads: set[str] = field(default_factory=set)      # names read
    assigned: set[str] = field(default_factory=set)   # bare names written
    skip: set[int] = field(default_factory=set)       # binding/target identifiers (by start byte)
    jsx: bool = False                                 # renders JSX / React.createElement


@dataclass
class _Ctx:
    rel_path: str
    src: bytes
    imports: list[ImportInfo] = field(default_factory=list)
    seen_ids: dict[str, int] = field(default_factory=dict)
    handled_requires: set[tuple[int, int]] = field(default_factory=set)
    export_map: dict[str, str] = field(default_factory=dict)   # local -> public
    export_targets: dict[str, str] = field(default_factory=dict)   # public -> local name
    exports_opaque: bool = False
    esm_exports: bool = False
    cjs_exports: bool = False
    chain: list = field(default_factory=list)   # enclosing (kind, declared-names) scopes
    import_names: set[str] = field(default_factory=set)   # names bound by module-level imports


class JavaScriptExtractor(BaseExtractor):
    language = "javascript"
    extensions = (".js", ".jsx", ".mjs", ".cjs")

    # Extensions tried when resolving a relative specifier to a file.
    resolve_extensions: tuple[str, ...] = (".js", ".jsx", ".mjs", ".cjs", ".json")
    # Node types whose declaration binds a name in the enclosing scope.
    _declaring_types = frozenset(_FUNC_DECLS | {"class_declaration"})
    # Class-body member node types treated as methods.
    _method_member_types: tuple[str, ...] = ("method_definition",)
    # Extra statement-level node types handled by _visit_extra (language specific).
    _extra_node_types: frozenset = frozenset()

    def __init__(
        self,
        repo_root: str | Path | None = None,
        include_source: bool = False,
        max_value_length: int = 300,
        max_docstring_length: int = 4000,
        max_file_bytes: int = 5_000_000,
        raise_on_error: bool = False,
        extract_anonymous: bool = False,
        extract_callbacks: bool = True,
        max_argument_length: int = 200,
    ) -> None:
        super().__init__(repo_root, max_file_bytes, raise_on_error)
        self.extract_anonymous = extract_anonymous
        self.extract_callbacks = extract_callbacks
        self.max_argument_length = max_argument_length
        self.include_source = include_source
        self.max_value_length = max_value_length
        self.max_docstring_length = max_docstring_length
        self._lang = Language(_tsjs.language())

    # Subclasses (TypeScript) override to pick a grammar per file.
    def _language_for(self, path: Path) -> Language:
        return self._lang

    # Which syntax node must directly contain each kind of blanked span. A masked parse is accepted only if every
    # blanked byte sits in the construct the mask is meant for; otherwise the original error stands.
    _MASK_OWNERS = {"amp": "jsx_text", "variance": "type_parameters"}

    @staticmethod
    def _ampersand_spans(src: bytes) -> list[tuple[int, int]]:
        """Byte spans of every `&` that is not an entity, inside `>text<` runs. Linear in len(src)."""
        if b"&" not in src:
            return []
        spans: list[tuple[int, int]] = []
        for m in _JSX_TEXT_RUN.finditer(src):
            run = m.group(1)
            if b"&" in run:
                base = m.start(1)
                spans.extend((base + a.start(), base + a.end()) for a in _BARE_AMP.finditer(run))
        return spans

    @staticmethod
    def _blank_spans(src: bytes, spans) -> bytes:
        """A copy of `src` with each span replaced by spaces of the SAME length (every offset is unchanged)."""
        out = bytearray(src)
        for start, end in spans:
            out[start:end] = b" " * (end - start)
        return bytes(out)

    def _blank_jsx_ampersands(self, src: bytes) -> bytes:
        return self._blank_spans(src, self._ampersand_spans(src))

    def _masked_variants(self, src: bytes, path: Path) -> list[tuple[bytes, list[tuple[int, int, str]]]]:
        """Candidate same-length copies of `src` to re-parse when the original has syntax errors, with what was blanked."""
        spans = self._ampersand_spans(src)
        return [(self._blank_spans(src, spans), [(a, b, "amp") for a, b in spans])] if spans else []

    def _span_is_justified(self, root: Node, span: tuple[int, int, str]) -> bool:
        node = root.descendant_for_byte_range(span[0], span[1])
        return node is not None and node.type == self._MASK_OWNERS[span[2]]

    def _recover(self, parser: Parser, src: bytes, path: Path):
        """
        The tree of a same-length masked copy of `src`, or None if no masked copy is trustworthy.

        The span finders are deliberately simple, so they also pick up text inside comments and string literals, and
        `f(a, in x)` looks like a variance modifier. A masked parse is therefore accepted only if every blanked span sits
        directly in the construct the mask is meant for (`_MASK_OWNERS`). Spans that do not are dropped and the copy is
        re-parsed once without them: harmless ones (comments, strings) fall away, and genuinely invalid code keeps its error.
        """
        for masked, spans in self._masked_variants(src, path):
            for _ in range(2):
                tree = parser.parse(masked)
                if tree.root_node.has_error:
                    break
                kept = [sp for sp in spans if self._span_is_justified(tree.root_node, sp)]
                if len(kept) == len(spans):
                    return tree
                if not kept:
                    break
                spans = kept
                masked = self._blank_spans(src, [(a, b) for a, b, _ in spans])
        return None

    # ==================================================================
    # ENTRY POINT
    # ==================================================================

    def extract_source(
        self, source: str, file_path: str | Path = "<string>", encoding: str = "utf-8"
    ) -> FileInfo:
        path = Path(file_path)
        info = self._new_file_info(path, source, encoding)
        ctx = _Ctx(rel_path=info.relative_path, src=source.encode("utf-8", "replace"))

        if self.repo_root is not None:
            info.module_name = self._module_name(ctx.rel_path)

        try:
            parser = Parser(self._language_for(path))
            tree = parser.parse(ctx.src)
        except Exception as exc:  # grammar/ABI problems, etc.
            if self.raise_on_error:
                raise
            info.parse_error = f"{type(exc).__name__}: {exc}"
            return info

        root = tree.root_node
        if root.has_error:
            # Retry on a same-length masked copy (see _recover); the original tree and its error stand otherwise.
            recovered = self._recover(parser, ctx.src, path)
            if recovered is not None:
                tree, root = recovered, recovered.root_node
        if root.has_error:
            bad = self._first_error(root)
            info.parse_error = (
                f"SyntaxError: unexpected syntax near line {bad.start_point.row + 1}"
                if bad is not None else "SyntaxError"
            )

        info.docstring = self._module_doc(root, ctx)
        info.directives = self._directives(root, ctx)
        info.has_main_guard = bool(_MAIN_GUARD.search(source))
        info.exports, ctx.export_map, ctx.exports_opaque = self._collect_exports(root, ctx)
        info.export_targets = dict(ctx.export_targets)
        info.exports_opaque = ctx.exports_opaque

        scan = _Scan(scope="GLOBAL")
        self._scan(list(root.children), scan, ctx, this_ok=False)
        ctx.chain = [("module", scan.declared)]

        info.global_variables = scan.variables
        info.module_calls = sorted(scan.calls, key=lambda c: (c.start_line, c.column))
        for decl in scan.decls:
            info.symbols.append(self._build(decl, ctx, None))
        info.imports = sorted(ctx.imports, key=lambda i: i.start_line)
        info.module_system = ("mixed" if ctx.esm_exports and ctx.cjs_exports else "esm" if ctx.esm_exports
                              else "cjs" if ctx.cjs_exports else None)
        return info

    def _directives(self, root: Node, ctx: _Ctx) -> list[str]:
        """Directive prologue: leading string-literal statements ("use strict", "use client")."""
        out: list[str] = []
        for c in root.children:
            if c.type in ("comment", "hash_bang_line"):
                continue
            first = c.named_children[0] if c.named_children else None
            if c.type == "expression_statement" and first is not None and first.type == "string":
                out.append(self._string_value(first, ctx))
                continue
            break
        return out

    # ==================================================================
    # SCOPE WALKER
    # ==================================================================

    def _scan(self, roots: list[Node], scan: _Scan, ctx: _Ctx, this_ok: bool) -> None:
        stack = [(n, this_ok, False, ()) for n in reversed(roots)]
        while stack:
            node, this_ok, cond, shadow = stack.pop()
            t = node.type

            if t in _BRANCH_TYPES or t == "switch_case":
                scan.complexity += 1
            elif t == "binary_expression":
                op = node.child_by_field_name("operator")
                if op is not None and self._t(op, ctx) in ("&&", "||", "??"):
                    scan.complexity += 1
            if t in _JSX_TYPES:
                scan.jsx = True

            decl = self._boundary(node, ctx, scan, this_ok)
            if decl is not None:
                scan.decls.append(decl)
                if decl.node.type in self._declaring_types:
                    scan.declared.add(decl.name)
                for child in reversed(node.children):
                    if child.type in ("decorator", "class_heritage"):
                        stack.append((child, this_ok, cond, shadow))
                continue

            if t == "import_statement":
                self._esm_import(node, ctx, scan, cond)
                continue
            if t == "export_statement" and node.child_by_field_name("source") is not None:
                self._reexport(node, ctx, scan, cond)
            elif t == "variable_declarator":
                self._declarator(node, scan, ctx, cond)
            elif t in ("call_expression", "new_expression"):
                self._call(node, scan, ctx, this_ok, cond, shadow)
            elif t in ("jsx_opening_element", "jsx_self_closing_element"):
                self._jsx(node, scan, ctx, shadow)
            elif t in ("assignment_expression", "augmented_assignment_expression"):
                self._record_assignment(node, scan, ctx)
                self._this_assignment(node, scan, ctx, this_ok)
            elif t == "update_expression":
                self._record_update(node, scan, ctx)
            elif t == "identifier":
                self._record_load(node, scan, ctx)
            elif t == "shorthand_property_identifier":
                scan.loads.add(self._t(node, ctx))
            elif t in _FUNC_EXPRS or t == "method_definition":      # inline callback
                bound = self._param_bindings(node)
                for b in bound:
                    self._declare(b, scan, ctx)
                names = {self._t(b, ctx) for b in bound}
                if t != "arrow_function":
                    names.add("this")                          # a function expression / method rebinds `this`
                shadow = shadow + tuple(sorted(names - set(shadow)))
            elif t == "member_expression":
                obj = node.child_by_field_name("object")
                prop = node.child_by_field_name("property")
                if obj is not None and obj.type == "this" and this_ok and prop is not None:
                    scan.attrs.add(self._t(prop, ctx))
            elif t == "catch_clause":
                scan.handled.append("<any>")
                param = node.child_by_field_name("parameter")
                for b in self._binding_nodes(param):
                    self._declare(b, scan, ctx)
                    scan.variables.append(
                        self._var(self._t(b, ctx), None, node, "EXCEPT", scan, ctx)
                    )
            elif t == "throw_statement":
                scan.raises.append(self._thrown(node, ctx))
            elif t == "for_in_statement":
                self._loop_vars(node, scan, ctx)
            elif t in self._extra_node_types:
                self._visit_extra(node, scan, ctx)

            child_this = this_ok and t not in _NON_ARROW_THIS
            child_cond = cond or t in _COND_TYPES
            for child in reversed(node.children):
                stack.append((child, child_this, child_cond, shadow))

    # ------------------------------------------------------------ boundaries

    def _boundary(
        self, node: Node, ctx: _Ctx, scan: Optional[_Scan] = None, this_ok: bool = False
    ) -> Optional[_Decl]:
        decl = self._boundary_core(node, ctx)
        if decl is None and (node.type in _FUNC_EXPRS or node.type in _CLASS_EXPRS):
            own = node.child_by_field_name("name")
            kind = "class" if node.type in _CLASS_EXPRS else "function"
            if own is not None:                       # named function/class expression
                decl = _Decl(node, self._t(own, ctx), kind, node)
            elif kind == "function" and (self.extract_anonymous or self._is_callback(node, ctx)):
                row, col = node.start_point
                tags = ["anonymous"]
                if node.parent is not None and node.parent.type == "arguments":
                    tags.append("callback")
                if node.type == "arrow_function":
                    tags.append("arrow")
                decl = _Decl(node, f"<anonymous@{row + 1}:{col + 1}>", kind, node, tags=tags)
        if decl is not None and node.type == "arrow_function" and scan is not None and this_ok:
            decl.this_kind = scan.this_kind           # arrows inherit `this`
        return decl

    def _boundary_core(self, node: Node, ctx: _Ctx) -> Optional[_Decl]:
        t = node.type
        if t in _FUNC_DECLS or t == "class_declaration":
            name = node.child_by_field_name("name")
            if name is None:
                return None
            kind = "class" if t == "class_declaration" else "function"
            return _Decl(node, self._t(name, ctx), kind, node)

        # `const ctl = { getUser(req, res) {...} }`: method of an assigned object literal
        if t == "method_definition" and node.parent is not None and node.parent.type == "object":
            owner = self._object_owner(node.parent, ctx)
            if owner is None:
                return None
            d = self._method_decl(node, ctx)
            d.owner = owner
            d.tags.append("object_method")
            return d

        if t not in _FUNC_EXPRS and t not in _CLASS_EXPRS:
            return None
        kind = "class" if t in _CLASS_EXPRS else "function"
        parent = node.parent
        if parent is None:
            return None

        if parent.type == "variable_declarator" and parent.child_by_field_name("value") == node:
            name = parent.child_by_field_name("name")
            if name is None or name.type != "identifier":
                return None
            stmt = parent.parent
            outer = stmt if stmt is not None and stmt.type in (
                "lexical_declaration", "variable_declaration"
            ) and stmt.named_child_count == 1 else parent
            tags = ["arrow"] if t == "arrow_function" else []
            return _Decl(node, self._t(name, ctx), kind, outer, tags=tags)

        if parent.type == "export_statement" and parent.child_by_field_name("value") == node:
            tags = ["default_export"] + (["arrow"] if t == "arrow_function" else [])
            return _Decl(node, "default", kind, node, tags=tags)

        if parent.type == "assignment_expression" and parent.child_by_field_name("right") == node:
            left = parent.child_by_field_name("left")
            outer = parent.parent if parent.parent is not None and parent.parent.type == "expression_statement" else parent
            tags = ["arrow"] if t == "arrow_function" else []
            if left is None:
                return None
            if left.type == "identifier":
                return _Decl(node, self._t(left, ctx), kind, outer, tags=tags)
            if left.type == "member_expression":
                text = self._t(left, ctx)
                if text == "module.exports":
                    # `module.exports = function handler() {}` keeps its own name, like
                    # `export default function handler() {}` does.
                    own = node.child_by_field_name("name")
                    return _Decl(node, self._t(own, ctx) if own is not None else "default",
                                 kind, outer, tags=tags)
                m = re.fullmatch(r"(?:module\.)?exports\.([A-Za-z_$][\w$]*)", text)
                if m:
                    return _Decl(node, m.group(1), kind, outer, tags=tags)
                m = re.fullmatch(r"([A-Za-z_$][\w$]*)\.prototype\.([A-Za-z_$][\w$]*)", text)
                if m:
                    return _Decl(node, m.group(2), "method", outer, owner=m.group(1),
                                 tags=tags + ["prototype_method"])
                # `Person.create = function () {}` / `lib.helper = () => {}`: a function stored on
                # an object. Without this its calls were attributed to the module.
                m = re.fullmatch(
                    r"([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\.([A-Za-z_$][\w$]*)", text)
                if m and m.group(1).split(".")[0] not in ("this", "module", "exports"):
                    return _Decl(node, m.group(2), "method", outer, owner=m.group(1),
                                 tags=tags + ["static_assignment"])
            return None

        # `{ getUser: async (req, res) => {...} }` in an assigned object literal
        if parent.type == "pair" and parent.child_by_field_name("value") == node:
            obj = parent.parent
            key = parent.child_by_field_name("key")
            if obj is not None and obj.type == "object" and key is not None:
                owner = self._object_owner(obj, ctx)
                if owner is not None and key.type in ("property_identifier", "string", "number"):
                    tags = ["object_method"] + (["arrow"] if t == "arrow_function" else [])
                    return _Decl(
                        node, self._t(key, ctx).strip("'\""),
                        "method" if kind == "function" else "class", parent,
                        owner=owner, tags=tags,
                    )
            return None

        # `const Card = memo(forwardRef((props, ref) => ...))`
        if parent.type == "arguments" and kind == "function":
            return self._wrapped_component(node, ctx)
        return None

    def _object_owner(self, obj: Node, ctx: _Ctx) -> Optional[str]:
        """Name an object literal is bound to (variable, module.exports, export default)."""
        p = obj.parent
        if p is None:
            return None
        if p.type == "variable_declarator" and p.child_by_field_name("value") == obj:
            n = p.child_by_field_name("name")
            return self._t(n, ctx) if n is not None and n.type == "identifier" else None
        if p.type == "export_statement" and p.child_by_field_name("value") == obj:
            return "default"
        if p.type == "assignment_expression" and p.child_by_field_name("right") == obj:
            left = p.child_by_field_name("left")
            if left is None:
                return None
            text = self._t(left, ctx)
            if text == "module.exports":
                return "default"
            m = re.fullmatch(r"(?:module\.)?exports\.([A-Za-z_$][\w$]*)", text)
            if m:
                return m.group(1)
            return text if left.type == "identifier" else None
        if p.type == "pair" and p.child_by_field_name("value") == obj:      # nested object
            outer_obj = p.parent
            key = p.child_by_field_name("key")
            if outer_obj is not None and outer_obj.type == "object" and key is not None:
                base = self._object_owner(outer_obj, ctx)
                if base is not None:
                    return f"{base}.{self._t(key, ctx).strip(chr(39) + chr(34))}"
        return None

    def _wrapped_component(self, node: Node, ctx: _Ctx) -> Optional[_Decl]:
        """The function inside memo(...) / forwardRef(...) / observer(...), named by its binding."""
        wrappers: list[str] = []
        cur = node
        while True:
            args = cur.parent
            if args is None or args.type != "arguments":
                break
            call = args.parent
            if call is None or call.type != "call_expression":
                break
            named = [c for c in args.named_children if c.type != "comment"]
            if not named or named[0] != cur:
                break
            fn = call.child_by_field_name("function")
            base = self._t(fn, ctx).rsplit(".", 1)[-1] if fn is not None else ""
            if base not in _REACT_WRAPPERS:
                break
            wrappers.append(base)
            cur = call
        if not wrappers:
            return None
        gp = cur.parent
        tags = ["hoc"] + wrappers + (["arrow"] if node.type == "arrow_function" else [])
        if gp is not None and gp.type == "variable_declarator" and gp.child_by_field_name("value") == cur:
            name = gp.child_by_field_name("name")
            if name is None or name.type != "identifier":
                return None
            stmt = gp.parent
            outer = stmt if stmt is not None and stmt.type in (
                "lexical_declaration", "variable_declaration"
            ) and stmt.named_child_count == 1 else gp
            return _Decl(node, self._t(name, ctx), "function", outer, tags=tags)
        if gp is not None and gp.type == "export_statement" and gp.child_by_field_name("value") == cur:
            return _Decl(node, "default", "function", gp, tags=tags + ["default_export"])
        return None

    def _is_callback(self, node: Node, ctx: _Ctx) -> bool:
        """Inline function passed to a route / middleware / event / test registrar call."""
        if not self.extract_callbacks:
            return False
        args = node.parent
        if args is None or args.type != "arguments":
            return False
        call = args.parent
        fn = call.child_by_field_name("function") if call is not None and call.type == "call_expression" else None
        if fn is None:
            return False
        if fn.type == "identifier":
            return self._t(fn, ctx) in _TEST_FUNCS
        if fn.type != "member_expression":
            return False
        obj = fn.child_by_field_name("object")
        prop = fn.child_by_field_name("property")
        name = self._t(prop, ctx) if prop is not None else ""
        if name in _HTTP_METHODS:
            # app.get("/x", fn) / router.param("id", fn); not map.get(key, fn)
            first = next((c for c in args.named_children if c.type != "comment"), None)
            return first is not None and first.type in ("string", "template_string", "regex", "array")
        if name in _REGISTRAR_METHODS:
            return True
        return obj is not None and obj.type == "identifier" and self._t(obj, ctx) in _TEST_FUNCS

    # --------------------------------------------------------------- imports

    def _esm_import(self, node: Node, ctx: _Ctx, scan: _Scan, cond: bool) -> None:
        source = node.child_by_field_name("source")
        if source is None:
            return
        spec = self._string_value(source, ctx)
        names: list[str] = []
        aliases: dict[str, str] = {}
        alias: Optional[str] = None
        star = False
        type_only = any(c.type == "type" for c in node.children)

        for clause in node.named_children:
            if clause.type == "import_require_clause":      # TS: import x = require("y")
                ident = next((c for c in clause.named_children if c.type == "identifier"), None)
                alias = self._t(ident, ctx) if ident is not None else None
                continue
            if clause.type != "import_clause":
                continue
            for part in clause.named_children:
                if part.type == "identifier":
                    names.append("default")
                    aliases["default"] = self._t(part, ctx)
                elif part.type == "namespace_import":
                    star = True
                    names.append("*")
                    ident = next((c for c in part.named_children if c.type == "identifier"), None)
                    alias = self._t(ident, ctx) if ident is not None else None
                elif part.type == "named_imports":
                    for spec_node in part.named_children:
                        if spec_node.type != "import_specifier":
                            continue
                        n = spec_node.child_by_field_name("name")
                        a = spec_node.child_by_field_name("alias")
                        if n is None:
                            continue
                        names.append(self._t(n, ctx))
                        if a is not None:
                            aliases[self._t(n, ctx)] = self._t(a, ctx)
        self._add_import(ctx, scan, node, spec, names, aliases, alias, star, cond, type_only)

    def _reexport(self, node: Node, ctx: _Ctx, scan: _Scan, cond: bool) -> None:
        spec = self._string_value(node.child_by_field_name("source"), ctx)
        names: list[str] = []
        aliases: dict[str, str] = {}
        alias = None
        star = False
        clause = next((c for c in node.named_children if c.type == "export_clause"), None)
        ns = next((c for c in node.named_children if c.type == "namespace_export"), None)
        if clause is not None:
            for s in clause.named_children:
                n = s.child_by_field_name("name")
                a = s.child_by_field_name("alias")
                if n is not None:
                    names.append(self._t(n, ctx))
                    if a is not None:
                        aliases[self._t(n, ctx)] = self._t(a, ctx)
        else:
            star = True
            names.append("*")
            if ns is not None:
                ident = next((c for c in ns.named_children if c.type == "identifier"), None)
                alias = self._t(ident, ctx) if ident is not None else None
        type_only = any(c.type == "type" for c in node.children)
        self._add_import(ctx, scan, node, spec, names, aliases, alias, star, cond, type_only, bind=False, kind="reexport")

    def _add_import(
        self, ctx: _Ctx, scan: _Scan, node: Node, spec: str, names: list[str],
        aliases: dict[str, str], alias: Optional[str], star: bool, cond: bool,
        type_only: bool = False, bind: bool = True, kind: str = "import",
    ) -> None:
        if bind:   # local names this import introduces
            bound = (
                ([alias] if alias else [])
                + [aliases.get(n, n) for n in names if n not in ("*", "default")]
                + ([aliases["default"]] if "default" in aliases else [])
            )
            scan.declared.update(bound)
            if scan.owner is None:                      # module-level import
                ctx.import_names.update(bound)
        resolved, candidates, level = self._resolve_specifier(spec, ctx)
        ctx.imports.append(
            ImportInfo(
                module=spec,
                alias=alias,
                imported_names=names,
                name_aliases=aliases,
                level=level,
                is_relative=level > 0,
                is_star=star,
                resolved_module=resolved,
                candidate_modules=candidates,
                scope=scan.owner or "MODULE",
                is_conditional=cond,
                is_type_checking=type_only,
                kind=kind,
                start_line=node.start_point.row + 1,
                end_line=node.end_point.row + 1,
            )
        )

    def _resolve_specifier(self, spec: str, ctx: _Ctx) -> tuple[Optional[str], list[str], int]:
        if not spec.startswith("."):
            return (spec or None), ([spec] if spec else []), 0
        parts = spec.split("/")
        level = 1 + sum(1 for p in parts if p == "..")
        if self.repo_root is None or posixpath.isabs(ctx.rel_path):
            return None, [], level
        base = posixpath.normpath(posixpath.join(posixpath.dirname(ctx.rel_path), spec))
        if base.startswith(".."):
            return None, [], level
        stem, ext = posixpath.splitext(base)
        # TS-style "./x.js" may point at x.ts, so also try the bare stem.
        if ext in (".js", ".jsx", ".mjs", ".cjs"):
            stem_for_try = stem
        elif ext in self.resolve_extensions:
            stem_for_try = None
        else:
            stem_for_try = base
        candidates: list[str] = [base]
        if stem_for_try:
            candidates += [stem_for_try + e for e in self.resolve_extensions]
            candidates += [f"{stem_for_try}/index{e}" for e in self.resolve_extensions]
        seen: set[str] = set()
        candidates = [c for c in candidates if not (c in seen or seen.add(c))]
        resolved = stem if ext in self.resolve_extensions + (".ts", ".tsx") else base
        return resolved, candidates, level

    # --------------------------------------------------------------- exports

    def _collect_exports(self, root: Node, ctx: _Ctx) -> tuple[list[str], dict[str, str], bool]:
        public: list[str] = []
        locals_map: dict[str, str] = {}
        opaque = False

        def add(pub: str, local: Optional[str] = None) -> None:
            if pub not in public:
                public.append(pub)
            if local and local not in locals_map:
                locals_map[local] = pub
            # public -> local, kept separately: one local can be exported under
            # several names (`export class A`, `export default A`).
            if local and pub not in ctx.export_targets:
                ctx.export_targets[pub] = local

        for node in root.named_children:
            if node.type == "export_statement":
                ctx.esm_exports = True
                decl = node.child_by_field_name("declaration")
                value = node.child_by_field_name("value")
                if decl is not None:
                    for name in self._declared_names(decl, ctx):
                        add(name, name)
                is_default = any(c.type == "default" for c in node.children)
                if is_default and value is not None:
                    if value.type == "identifier":
                        add("default", self._t(value, ctx))
                    else:
                        add("default", "default")
                elif is_default and decl is not None:
                    n = decl.child_by_field_name("name")
                    add("default", self._t(n, ctx) if n is not None else "default")
                clause = next((c for c in node.named_children if c.type == "export_clause"), None)
                has_source = node.child_by_field_name("source") is not None
                if clause is not None:
                    for s in clause.named_children:
                        n = s.child_by_field_name("name")
                        a = s.child_by_field_name("alias")
                        if n is None:
                            continue
                        pub = self._t(a if a is not None else n, ctx)
                        add(pub, None if has_source else self._t(n, ctx))
                elif has_source:
                    ns = next((c for c in node.named_children if c.type == "namespace_export"), None)
                    ident = next((c for c in ns.named_children), None) if ns is not None else None
                    add(self._t(ident, ctx) if ident is not None else "*")

            elif node.type == "expression_statement":
                expr = node.named_children[0] if node.named_children else None
                if expr is None or expr.type != "assignment_expression":
                    continue
                left = expr.child_by_field_name("left")
                right = expr.child_by_field_name("right")
                if left is None or right is None:
                    continue
                ltext = self._t(left, ctx)
                if ltext == "module.exports" or re.fullmatch(r"(?:module\.)?exports\.[A-Za-z_$][\w$]*", ltext):
                    ctx.cjs_exports = True
                if ltext == "module.exports":
                    if right.type == "identifier":
                        add("default", self._t(right, ctx))
                    elif right.type == "object":
                        for m in right.named_children:
                            if m.type == "shorthand_property_identifier":
                                add(self._t(m, ctx), self._t(m, ctx))
                            elif m.type == "pair":
                                k = m.child_by_field_name("key")
                                v = m.child_by_field_name("value")
                                if k is None:
                                    continue
                                local = self._t(v, ctx) if v is not None and v.type == "identifier" else None
                                add(self._t(k, ctx), local)
                            elif m.type == "method_definition":
                                n = m.child_by_field_name("name")
                                if n is not None:
                                    add(self._t(n, ctx))
                            elif m.type == "spread_element":
                                opaque = True
                    else:
                        own = right.child_by_field_name("name") if right.type in _FUNC_EXPRS | _CLASS_EXPRS else None
                        add("default", (self._t(own, ctx) if own is not None else "default")
                            if right.type in _FUNC_EXPRS | _CLASS_EXPRS else None)
                        if right.type not in _FUNC_EXPRS | _CLASS_EXPRS:
                            opaque = True
                else:
                    m = re.fullmatch(r"(?:module\.)?exports\.([A-Za-z_$][\w$]*)", ltext)
                    if m:
                        local = self._t(right, ctx) if right.type == "identifier" else m.group(1)
                        add(m.group(1), local)
        return public, locals_map, opaque

    def _declared_names(self, decl: Node, ctx: _Ctx) -> list[str]:
        if decl.type in ("lexical_declaration", "variable_declaration"):
            out: list[str] = []
            for d in decl.named_children:
                if d.type == "variable_declarator":
                    out += [self._t(b, ctx) for b in self._binding_nodes(d.child_by_field_name("name"))]
            return out
        n = decl.child_by_field_name("name")
        return [self._t(n, ctx)] if n is not None else []

    # ------------------------------------------------------------- variables

    def _declarator(self, node: Node, scan: _Scan, ctx: _Ctx, cond: bool) -> None:
        name = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if name is None:
            return
        for b in self._binding_nodes(name):
            self._declare(b, scan, ctx)
        # const x = require("y") / const {a, b: c} = require("y") / require("y").z
        if value is not None:
            self._require_binding(node, name, value, scan, ctx, cond)

        if value is not None and self._boundary(value, ctx) is not None:
            return  # function/class symbol instead of a variable
        hint = self._type_text(node.child_by_field_name("type"), ctx)
        kw = node.parent.children[0].type if node.parent is not None else ""
        if name.type == "identifier":
            v = self._var(self._t(name, ctx), value, node, "ANNOTATED" if hint else "ASSIGN", scan, ctx)
            v.type_hint = hint
            v.is_constant = kw == "const"
            scan.variables.append(v)
        elif name.type in ("object_pattern", "array_pattern"):
            self._destructure_vars(
                name, self._source_text(value, ctx), node, "UNPACK", scan, ctx, kw == "const"
            )

    def _require_binding(
        self, node: Node, name: Node, value: Node, scan: _Scan, ctx: _Ctx, cond: bool
    ) -> None:
        member: Optional[str] = None
        call = value
        if value.type == "member_expression":
            obj = value.child_by_field_name("object")
            prop = value.child_by_field_name("property")
            if obj is None or prop is None:
                return
            call, member = obj, self._t(prop, ctx)
        spec = self._require_spec(call, ctx)
        if spec is None:
            return
        ctx.handled_requires.add((call.start_byte, call.end_byte))
        names: list[str] = []
        aliases: dict[str, str] = {}
        alias: Optional[str] = None
        if member is not None:
            names.append(member)
            if name.type == "identifier" and self._t(name, ctx) != member:
                aliases[member] = self._t(name, ctx)
        elif name.type == "identifier":
            alias = self._t(name, ctx)
        elif name.type == "object_pattern":
            for p in name.named_children:
                if p.type == "shorthand_property_identifier_pattern":
                    names.append(self._t(p, ctx))
                elif p.type == "pair_pattern":
                    k = p.child_by_field_name("key")
                    v = p.child_by_field_name("value")
                    if k is not None:
                        names.append(self._t(k, ctx))
                        if v is not None and v.type == "identifier":
                            aliases[self._t(k, ctx)] = self._t(v, ctx)
        self._add_import(ctx, scan, node, spec, names, aliases, alias, False, cond, kind="require")

    def _require_spec(self, call: Node, ctx: _Ctx) -> Optional[str]:
        if call.type != "call_expression":
            return None
        fn = call.child_by_field_name("function")
        args = call.child_by_field_name("arguments")
        if fn is None or args is None or fn.type != "identifier" or self._t(fn, ctx) != "require":
            return None
        first = args.named_children[0] if args.named_children else None
        return self._static_string(first, ctx)

    def _static_string(self, n: Optional[Node], ctx: _Ctx) -> Optional[str]:
        """Value of a string literal or a template literal without substitutions."""
        if n is None:
            return None
        if n.type == "string":
            return self._string_value(n, ctx)
        if n.type == "template_string" and not any(c.type == "template_substitution" for c in n.children):
            return self._string_value(n, ctx)
        return None

    def _var(
        self, name: str, value: Optional[Node], stmt: Node, kind: str, scan: _Scan, ctx: _Ctx
    ) -> VariableInfo:
        return VariableInfo(
            name=name,
            value=self._cap(self._t(value, ctx)) if value is not None else None,
            scope=scan.scope,
            start_line=stmt.start_point.row + 1,
            end_line=stmt.end_point.row + 1,
            kind=kind,
            is_constant=False,
            defined_in=scan.owner,
        )

    def _this_assignment(self, node: Node, scan: _Scan, ctx: _Ctx, this_ok: bool) -> None:
        if not this_ok or scan.this_kind is None:
            return
        left = node.child_by_field_name("left")
        if left is None or left.type != "member_expression":
            return
        obj = left.child_by_field_name("object")
        prop = left.child_by_field_name("property")
        if obj is None or obj.type != "this" or prop is None:
            return
        kind = "AUGMENTED" if node.type == "augmented_assignment_expression" else "ASSIGN"
        v = self._var(self._t(prop, ctx), node.child_by_field_name("right"), node, kind, scan, ctx)
        v.scope = scan.this_kind
        scan.instance_attrs.append(v)

    # ----------------------------------------------------------------- calls

    def _call(self, node: Node, scan: _Scan, ctx: _Ctx, this_ok: bool, cond: bool, shadow: tuple = ()) -> None:
        is_new = node.type == "new_expression"
        fn = node.child_by_field_name("constructor" if is_new else "function")
        args = node.child_by_field_name("arguments")
        if fn is None:
            return
        if node.parent is not None and node.parent.type == "decorator":
            return      # decorator application = metadata (see `decorators`), not a call edge

        # TypeScript parses `await x.y<T>(a)` as a call whose callee is `await x.y`. Unwrap it so
        # the call keeps its name and receiver, and remember that it is awaited.
        awaited_callee = False
        if fn.type == "await_expression":
            inner = [c for c in fn.named_children if c.type != "comment"]
            if inner:
                fn, awaited_callee = inner[-1], True

        if not is_new:
            if fn.type == "import":                       # dynamic import("x")
                first = args.named_children[0] if args is not None and args.named_children else None
                spec = self._static_string(first, ctx)
                if spec is not None:
                    self._add_import(ctx, scan, node, spec, [], {}, None, False, True, kind="dynamic")
                return
            spec = self._require_spec(node, ctx)
            if spec is not None:
                if (node.start_byte, node.end_byte) not in ctx.handled_requires:
                    self._add_import(ctx, scan, node, spec, [], {}, None, False, cond, kind="require")
                return

        called: Optional[str] = None
        receiver: Optional[str] = None
        kind = "DYNAMIC"
        is_self = False
        is_super = False
        if fn.type == "identifier":
            called, kind = self._t(fn, ctx), "NAME"
        elif fn.type == "super":
            called, kind, is_super = "super", "NAME", True
        elif fn.type == "member_expression":
            obj = fn.child_by_field_name("object")
            prop = fn.child_by_field_name("property")
            if prop is not None:
                called, kind = self._t(prop, ctx), "ATTRIBUTE"
                receiver = self._t(obj, ctx) if obj is not None else None
                is_self = obj is not None and obj.type == "this" and this_ok
                is_super = obj is not None and obj.type == "super"
        if called == "createElement":                     # React.createElement(...) renders
            scan.jsx = True

        if args is None:
            arg_count = 0
        elif args.type == "arguments":
            arg_count = sum(1 for c in args.named_children if c.type != "comment")
        else:
            arg_count = 1                                 # tagged template literal

        parent = node.parent
        scan.calls.append(
            CallInfo(
                called_name=called,
                receiver=receiver,
                start_line=node.start_point.row + 1,
                end_line=node.end_point.row + 1,
                column=node.start_point.column,
                callee_expr=self._cap(_WS.sub(" ", self._t(fn, ctx)), 200),
                call_kind=kind,
                arg_count=arg_count,
                arguments=self._arguments(args, ctx),
                keyword_names=[],
                is_await=awaited_callee or (parent is not None and parent.type == "await_expression"),
                is_self_call=is_self,
                is_super_call=is_super,
                is_constructor=is_new,
                lambda_params=list(shadow),
            )
        )

    def _arguments(self, args: Optional[Node], ctx: _Ctx) -> list[str]:
        """Source text of each argument; inline functions become "<anonymous@LINE:COL>"."""
        if args is None:
            return []
        if args.type != "arguments":                      # tagged template literal
            return [self._cap(_WS.sub(" ", self._t(args, ctx)), self.max_argument_length)]
        out: list[str] = []
        for c in args.named_children:
            if c.type == "comment":
                continue
            if c.type in _FUNC_EXPRS:
                own = c.child_by_field_name("name")
                if own is not None:
                    out.append(self._t(own, ctx))
                else:
                    out.append(f"<anonymous@{c.start_point.row + 1}:{c.start_point.column + 1}>")
            else:
                out.append(self._cap(_WS.sub(" ", self._t(c, ctx)), self.max_argument_length))
        return out

    def _jsx(self, node: Node, scan: _Scan, ctx: _Ctx, shadow: tuple = ()) -> None:
        """`<Card title="x" {...rest}>` -> component usage (intrinsic tags like <div> skipped)."""
        name = node.child_by_field_name("name")
        if name is None:
            return
        if name.type == "identifier":
            text = self._t(name, ctx)
            if not text[:1].isupper():
                return
            called, receiver = text, None
        elif name.type in ("member_expression", "nested_identifier"):
            text = _WS.sub("", self._t(name, ctx))
            receiver, _, called = text.rpartition(".")
            receiver = receiver or None
        else:                                              # namespace_name (<svg:rect>) etc.
            return
        props: list[str] = []
        for c in node.named_children:
            if c.type == "jsx_attribute":
                key = c.named_children[0] if c.named_children else None
                if key is not None:
                    props.append(self._t(key, ctx))
            elif c.type == "jsx_expression":              # {...spread}
                props.append("...")
        scan.calls.append(
            CallInfo(
                called_name=called,
                receiver=receiver,
                start_line=node.start_point.row + 1,
                end_line=node.end_point.row + 1,
                column=node.start_point.column,
                callee_expr=text,
                call_kind="JSX",
                lambda_params=list(shadow),
                arg_count=len(props),
                keyword_names=props,
            )
        )

    def _thrown(self, node: Node, ctx: _Ctx) -> str:
        expr = next((c for c in node.named_children if c.type != "comment"), None)
        if expr is None:
            return "<unknown>"
        if expr.type == "new_expression":
            ctor = expr.child_by_field_name("constructor")
            return self._t(ctor, ctx) if ctor is not None else "<unknown>"
        return self._cap(self._t(expr, ctx), 80)

    # ==================================================================
    # SYMBOL BUILDING
    # ==================================================================

    def _build(self, decl: _Decl, ctx: _Ctx, parent: Optional[str]) -> SymbolInfo:
        top_level = parent is None and decl.owner is None
        owner = decl.owner or parent
        qualified = f"{owner}.{decl.name}" if owner else decl.name
        symbol_id, def_index = self._claim_id(ctx, qualified)
        sym = self._build_kind(decl, ctx, qualified, owner)
        self._finish(sym, decl, ctx, symbol_id, def_index, top_level)
        return sym

    def _build_kind(self, decl: _Decl, ctx: _Ctx, qualified: str, owner: Optional[str]) -> SymbolInfo:
        if decl.kind == "class":
            return self._build_class(decl, ctx, qualified, owner)
        return self._build_function(decl, ctx, qualified, owner, parent_is_class=False)

    def _visit_extra(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        """Hook for language-specific statements (TypeScript type aliases, ...)."""

    def _claim_id(self, ctx: _Ctx, qualified: str) -> tuple[str, int]:
        index = ctx.seen_ids.get(qualified, 0)
        ctx.seen_ids[qualified] = index + 1
        base = f"{ctx.rel_path}::{qualified}"
        return (base if index == 0 else f"{base}#{index}"), index

    def _finish(
        self, sym: SymbolInfo, decl: _Decl, ctx: _Ctx, symbol_id: str, def_index: int,
        top_level: bool,
    ) -> None:
        node = decl.node
        start_node = decl.outer
        wrapper = start_node.parent
        if wrapper is not None and wrapper.type == "export_statement":
            start_node = wrapper
        start_byte = start_node.start_byte
        sib = decl.node.prev_sibling if decl.node.type == "method_definition" else None
        while sib is not None and sib.type == "decorator":
            start_byte = min(start_byte, sib.start_byte)
            sib = sib.prev_sibling
        text = ctx.src[start_byte:node.end_byte if decl.outer is decl.node else decl.outer.end_byte]
        text_s = text.decode("utf-8", "replace")

        sym.symbol_id = symbol_id
        sym.definition_index = def_index
        sym.start_line = decl.outer.start_point.row + 1
        sym.end_line = decl.outer.end_point.row + 1
        sym.decorated_start_line = ctx.src.count(b"\n", 0, start_byte) + 1
        sym.body_hash = self._hash(text_s)
        sym.source = text_s if self.include_source else None
        sym.docstring = self._jsdoc(start_node, ctx)

        if top_level:
            public = ctx.export_map.get(decl.name)
            if public is not None or "default_export" in decl.tags:
                sym.tags.append("exported")
                # `export default class Account {}` is exported twice (as "Account" and as
                # "default"); the default marker comes from the default -> local map.
                if (public == "default" or "default_export" in decl.tags
                        or ctx.export_targets.get("default") == decl.name):
                    sym.tags.append("default_export")
                sym.visibility = "public"
            elif not ctx.exports_opaque and "anonymous" not in decl.tags:
                sym.tags.append("module_local")      # not exported; visibility stays None
        sym.tags = list(dict.fromkeys(sym.tags))

    # ----------------------------------------------------------------- class

    def _build_class(
        self, decl: _Decl, ctx: _Ctx, qualified: str, owner: Optional[str]
    ) -> SymbolInfo:
        node = decl.node
        bases, interfaces, keywords = self._heritage(node, ctx)
        body = node.child_by_field_name("body")
        members: list[_Decl] = []
        scan = _Scan(scope="CLASS", owner=qualified)
        roots: list[Node] = [c for c in node.children if c.type == "decorator"]
        fields: list[VariableInfo] = []

        for m in (body.named_children if body is not None else []):
            if m.type in self._method_member_types:
                members.append(self._method_decl(m, ctx))
            elif m.type in ("field_definition", "public_field_definition"):
                name_node = m.child_by_field_name("name") or m.child_by_field_name("property")
                value = m.child_by_field_name("value")
                if name_node is None:
                    continue
                name = self._t(name_node, ctx)
                static = any(c.type == "static" for c in m.children)
                if value is not None and value.type in _FUNC_EXPRS:
                    tags = ["field_function"] + (["arrow"] if value.type == "arrow_function" else [])
                    members.append(_Decl(value, name, "method", m, tags=tags, is_static=static))
                else:
                    v = self._var(name, value, m, "ANNOTATED", scan, ctx)
                    v.type_hint = self._type_text(m.child_by_field_name("type"), ctx)
                    v.is_final = any(c.type == "readonly" for c in m.children)
                    v.is_optional = any(c.type == "?" for c in m.children)
                    if v.type_hint is None:
                        v.kind = "ASSIGN"
                    v.scope = "CLASS" if static else "INSTANCE"
                    fields.append(v)
                    if value is not None:
                        roots.append(value)
            elif m.type in ("class_static_block", "decorator"):
                roots.append(m)

        self._scan(roots, scan, ctx, this_ok=False)

        tags = list(decl.tags)
        if any(_REACT_BASE.search(b) for b in bases):
            tags += ["react_component", "class_component"]

        sym = SymbolInfo(
            name=decl.name,
            symbol_type="CLASS",
            start_line=0,
            end_line=0,
            qualified_name=qualified,
            parent_name=owner,
            decorators=[self._cap(self._t(d, ctx).lstrip("@"), 200) for d in self._class_decorators(node)],
            base_classes=bases,
            interfaces=interfaces,
            class_keywords=keywords,
            variables=[v for v in fields if v.scope == "CLASS"],
            calls=sorted(scan.calls, key=lambda c: (c.start_line, c.column)),
            complexity=scan.complexity,
            free_names=sorted(scan.loads - scan.declared),
            signature=self._signature(node, body, ctx),
            tags=tags,
        )
        self._classify_free(sym, ctx)
        for m in members:
            sym.children.append(self._build_member(m, ctx, qualified))
        for d in scan.decls:
            sym.children.append(self._build(d, ctx, qualified))

        seen: set[str] = set()
        attrs: list[VariableInfo] = []
        for v in fields + [a for c in sym.children for a in c.instance_attributes]:
            if v.scope == "INSTANCE" and v.name not in seen:
                seen.add(v.name)
                attrs.append(v)
        sym.instance_attributes = attrs
        return sym

    def _classify_free(self, sym: SymbolInfo, ctx: _Ctx) -> None:
        """Fill sym.free_name_kinds for every entry of sym.free_names."""
        kinds: dict[str, str] = {}
        for name in sym.free_names:
            kind = "BUILTIN" if name in _JS_GLOBALS else "UNRESOLVED"
            for scope_kind, names in reversed(ctx.chain):      # innermost enclosing scope first
                if name in names:
                    if scope_kind == "module":
                        kind = "IMPORT" if name in ctx.import_names else "MODULE"
                    else:
                        kind = "CAPTURED"
                    break
            kinds[name] = kind
        sym.free_name_kinds = kinds

    def _class_decorators(self, node: Node) -> list[Node]:
        out: list[Node] = []
        wrapper = node.parent
        if wrapper is not None and wrapper.type == "export_statement":   # @Dec export class X
            out += [c for c in wrapper.children if c.type == "decorator"]
        return out + [c for c in node.children if c.type == "decorator"]

    def _heritage(self, node: Node, ctx: _Ctx) -> tuple[list[str], list[str], dict[str, str]]:
        """(extended types, implemented interfaces, raw clause text). JS has no `implements`."""
        for c in node.children:
            if c.type == "class_heritage":
                expr = next((n for n in c.named_children if n.type != "comment"), None)
                if expr is not None:
                    text = self._cap(_WS.sub(" ", self._t(expr, ctx)), 200)
                    return [text], [], {"extends": text}
        return [], [], {}

    def _method_decl(self, m: Node, ctx: _Ctx) -> _Decl:
        name_node = m.child_by_field_name("name")
        name = self._t(name_node, ctx) if name_node is not None else "<anonymous>"
        tokens = {c.type for c in m.children if not c.is_named}
        tags = []
        if "get" in tokens:
            tags.append("property")
        if "set" in tokens:
            tags.append("property_setter")
        if name == "constructor":
            tags.append("constructor")
        return _Decl(m, name, "method", m, tags=tags, is_static="static" in tokens)

    def _build_member(self, decl: _Decl, ctx: _Ctx, class_q: str) -> SymbolInfo:
        qualified = f"{class_q}.{decl.name}"
        symbol_id, def_index = self._claim_id(ctx, qualified)
        sym = self._build_function(decl, ctx, qualified, class_q, parent_is_class=True)
        self._finish(sym, decl, ctx, symbol_id, def_index, top_level=False)
        if decl.name.startswith("#"):
            sym.visibility = "private"
            sym.tags.append("private")
        else:
            sym.visibility = "public"
        if decl.is_static:
            sym.tags += ["static"]
        sym.tags = list(dict.fromkeys(sym.tags))
        return sym

    # -------------------------------------------------------------- function

    def _build_function(
        self, decl: _Decl, ctx: _Ctx, qualified: str, owner: Optional[str],
        parent_is_class: bool,
    ) -> SymbolInfo:
        node = decl.node
        is_method = decl.kind == "method"
        tokens = {c.type for c in node.children if not c.is_named}
        tags = list(decl.tags)
        if "async" in tokens:
            tags.append("async")
        if node.type in ("generator_function_declaration", "generator_function") or "*" in tokens:
            tags.append("generator")
        if not is_method and owner is not None and not decl.owner:
            tags.append("nested")

        if is_method:
            this_kind = "CLASS" if decl.is_static else "INSTANCE"
        elif decl.this_kind is not None:
            this_kind = decl.this_kind
        elif decl.node.type != "arrow_function" and decl.name[:1].isupper():
            this_kind = "INSTANCE"
        else:
            this_kind = None

        body = node.child_by_field_name("body")
        scan = _Scan(scope="LOCAL", owner=qualified, this_kind=this_kind)
        param_node = node.child_by_field_name("parameters") or node.child_by_field_name("parameter")
        for b in self._param_bindings(node):
            self._declare(b, scan, ctx)
        if node.type != "arrow_function":
            scan.declared.add("arguments")
        # parameters are scanned too, so default-value calls/reads are not lost
        self._scan([n for n in (param_node, body) if n is not None], scan, ctx,
                   this_ok=this_kind is not None)

        # React facts (purely syntactic: JSX rendered, hook-named function / calls)
        if scan.jsx and (decl.name[:1].isupper() or decl.name == "default") and not is_method:
            tags.append("react_component")
        if _HOOK.match(decl.name):
            tags.append("react_hook")
        if any(
            c.call_kind != "JSX" and c.called_name and _HOOK.match(c.called_name)
            and c.receiver in (None, "React")
            for c in scan.calls
        ):
            tags.append("uses_hooks")

        sym = SymbolInfo(
            name=decl.name,
            symbol_type="METHOD" if is_method else "FUNCTION",
            start_line=0,
            end_line=0,
            qualified_name=qualified,
            parent_name=owner,
            parameters=self._params(node, ctx),
            return_type=self._type_text(node.child_by_field_name("return_type"), ctx),
            decorators=[
                self._cap(self._t(d, ctx).lstrip("@"), 200)
                for d in self._leading_decorators(node)
            ],
            variables=scan.variables,
            calls=sorted(scan.calls, key=lambda c: (c.start_line, c.column)),
            tags=tags,
            complexity=scan.complexity,
            raises=list(dict.fromkeys(scan.raises)),
            handled_exceptions=list(dict.fromkeys(scan.handled)),
            instance_attributes=scan.instance_attrs,
            accessed_attributes=sorted(scan.attrs),
            free_names=sorted(scan.loads - scan.declared),
            signature=self._signature(decl.outer, body, ctx),
        )
        self._classify_free(sym, ctx)
        # Names written here but bound in an enclosing scope (closure / module state).
        for name in sorted(scan.assigned - scan.declared):
            owner_kind = "module"
            for kind, names in reversed(ctx.chain):
                if name in names:
                    owner_kind = kind
                    break
            (sym.global_declarations if owner_kind == "module" else sym.nonlocal_declarations).append(name)
        ctx.chain.append(("function", scan.declared))
        for d in scan.decls:
            sym.children.append(self._build(d, ctx, qualified))
        ctx.chain.pop()
        return sym

    def _leading_decorators(self, node: Node) -> list[Node]:
        out: list[Node] = []
        sib = node.prev_sibling
        while sib is not None and sib.type == "decorator":
            out.insert(0, sib)
            sib = sib.prev_sibling
        return out

    def _params(self, node: Node, ctx: _Ctx) -> list[ParameterInfo]:
        pn = node.child_by_field_name("parameters")
        if pn is not None:
            items = list(pn.named_children)
        else:
            single = node.child_by_field_name("parameter")
            items = [single] if single is not None else []
        params: list[ParameterInfo] = []
        for p in items:
            if p.type == "comment":
                continue
            hint = default = None
            inner = p
            if p.type in ("required_parameter", "optional_parameter"):
                inner = p.child_by_field_name("pattern") or p
                hint = self._type_text(p.child_by_field_name("type"), ctx)
                d = p.child_by_field_name("value")
                default = self._cap(self._t(d, ctx)) if d is not None else None
            elif p.type == "assignment_pattern":
                inner = p.child_by_field_name("left") or p
                d = p.child_by_field_name("right")
                default = self._cap(self._t(d, ctx)) if d is not None else None
            if inner.type == "this" or (inner.type == "identifier" and self._t(inner, ctx) == "this"):
                continue                       # TypeScript `this: T` pseudo-parameter, not a real one
            kind = "POSITIONAL_OR_KEYWORD"
            if inner.type == "rest_pattern":
                kind = "VAR_POSITIONAL"
                inner = inner.named_children[0] if inner.named_children else inner
            fields = (
                self._pattern_params(inner, ctx)
                if inner.type in ("object_pattern", "array_pattern") else []
            )
            name = self._cap(_WS.sub(" ", self._t(inner, ctx)), 80)
            params.append(ParameterInfo(
                name=name, type_hint=hint, default_value=default, kind=kind, fields=fields,
                is_optional=p.type == "optional_parameter",
            ))
        return params

    # ==================================================================
    # HELPERS
    # ==================================================================

    # ---------------------------------------------------- name tracking

    def _declare(self, b: Node, scan: _Scan, ctx: _Ctx) -> None:
        scan.declared.add(self._t(b, ctx))
        scan.skip.add(b.start_byte)

    def _declare_or_assign(self, b: Node, loop: Node, scan: _Scan, ctx: _Ctx) -> None:
        if loop.child_by_field_name("kind") is not None:      # for (const x of ...)
            self._declare(b, scan, ctx)
        else:                                                  # for (x of ...)
            scan.assigned.add(self._t(b, ctx))
            scan.skip.add(b.start_byte)

    def _record_assignment(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        left = node.child_by_field_name("left")
        augmented = node.type == "augmented_assignment_expression"
        for b in self._binding_nodes(left):
            name = self._t(b, ctx)
            scan.assigned.add(name)
            if augmented:                  # x += 1 reads and writes
                scan.loads.add(name)
            scan.skip.add(b.start_byte)

    def _record_update(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        arg = node.child_by_field_name("argument")
        if arg is not None and arg.type == "identifier":      # x++ reads and writes
            name = self._t(arg, ctx)
            scan.assigned.add(name)
            scan.loads.add(name)
            scan.skip.add(arg.start_byte)

    def _record_load(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        if node.start_byte in scan.skip:
            return
        name = self._t(node, ctx)
        parent = node.parent
        if parent is not None:
            if parent.type in ("jsx_opening_element", "jsx_closing_element",
                               "jsx_self_closing_element") and name[:1].islower():
                return                                         # <div> is not a variable
            if parent.type == "export_specifier" and parent.child_by_field_name("alias") == node:
                return
        scan.loads.add(name)

    def _param_bindings(self, node: Node) -> list[Node]:
        pn = node.child_by_field_name("parameters")
        if pn is not None:
            items = list(pn.named_children)
        else:
            single = node.child_by_field_name("parameter")
            items = [single] if single is not None else []
        out: list[Node] = []
        for p in items:
            inner = p
            if p.type in ("required_parameter", "optional_parameter"):
                inner = p.child_by_field_name("pattern") or p
            out += self._binding_nodes(inner)
        return out

    # ------------------------------------------------------ destructuring

    def _pattern_items(self, pat: Node, ctx: _Ctx) -> list[tuple]:
        """(key, binding_node, default_node, sub_pattern, is_rest, access_suffix)"""
        items: list[tuple] = []
        if pat.type == "object_pattern":
            for c in pat.named_children:
                t = c.type
                if t == "shorthand_property_identifier_pattern":
                    n = self._t(c, ctx)
                    items.append((n, c, None, None, False, f".{n}"))
                elif t == "object_assignment_pattern":
                    left = c.child_by_field_name("left")
                    right = c.child_by_field_name("right")
                    if left is not None:
                        n = self._t(left, ctx)
                        items.append((n, left, right, None, False, f".{n}"))
                elif t == "pair_pattern":
                    k = c.child_by_field_name("key")
                    v = c.child_by_field_name("value")
                    if k is None or v is None:
                        continue
                    key = self._t(k, ctx).strip("'\"")
                    default = None
                    if v.type == "assignment_pattern":
                        default = v.child_by_field_name("right")
                        v = v.child_by_field_name("left")
                    acc = f".{key}" if re.fullmatch(r"[A-Za-z_$][\w$]*", key) else f"[{self._t(k, ctx)}]"
                    if v is not None and v.type in ("object_pattern", "array_pattern"):
                        items.append((key, None, default, v, False, acc))
                    elif v is not None:
                        items.append((key, v, default, None, False, acc))
                elif t == "rest_pattern" and c.named_children:
                    inner = c.named_children[0]
                    items.append((self._t(inner, ctx), inner, None, None, True, ""))
        elif pat.type == "array_pattern":
            idx = 0
            for c in pat.children:
                if c.type in ("[", "]"):
                    continue
                if c.type == ",":
                    idx += 1
                    continue
                if not c.is_named or c.type == "comment":
                    continue
                target, default = c, None
                if target.type == "assignment_pattern":
                    default = target.child_by_field_name("right")
                    target = target.child_by_field_name("left") or target
                if target.type == "rest_pattern" and target.named_children:
                    inner = target.named_children[0]
                    items.append((self._t(inner, ctx), inner, None, None, True, f"[{idx}:]"))
                elif target.type in ("object_pattern", "array_pattern"):
                    items.append((f"[{idx}]", None, default, target, False, f"[{idx}]"))
                else:
                    items.append((self._t(target, ctx), target, default, None, False, f"[{idx}]"))
        return items

    def _pattern_params(self, pat: Node, ctx: _Ctx) -> list[ParameterInfo]:
        out: list[ParameterInfo] = []
        is_obj = pat.type == "object_pattern"
        for key, bnode, default, sub, rest, _acc in self._pattern_items(pat, ctx):
            name = key if (is_obj or bnode is None) else self._t(bnode, ctx)
            out.append(ParameterInfo(
                name=name,
                default_value=self._cap(self._t(default, ctx)) if default is not None else None,
                kind="VAR_POSITIONAL" if rest else "POSITIONAL_OR_KEYWORD",
                fields=self._pattern_params(sub, ctx) if sub is not None else [],
            ))
        return out

    def _destructure_vars(
        self, pat: Node, src: str, stmt: Node, kind: str, scan: _Scan, ctx: _Ctx, const_flag: bool
    ) -> None:
        for _key, bnode, default, sub, rest, acc in self._pattern_items(pat, ctx):
            path = f"{src}{acc} (rest)" if rest else f"{src}{acc}"
            if sub is not None:
                self._destructure_vars(sub, path, stmt, kind, scan, ctx, const_flag)
            elif bnode is not None:
                v = self._var(self._t(bnode, ctx), None, stmt, kind, scan, ctx)
                v.source = path
                v.default_value = self._cap(self._t(default, ctx)) if default is not None else None
                v.is_constant = const_flag
                scan.variables.append(v)

    def _loop_vars(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is None:
            return
        src = f"each({self._cap(_WS.sub(' ', self._t(right, ctx)), 100)})" if right is not None else ""
        for b in self._binding_nodes(left):
            self._declare_or_assign(b, node, scan, ctx)
        if left.type in ("object_pattern", "array_pattern"):
            self._destructure_vars(left, src, node, "LOOP", scan, ctx, False)
            return
        for b in self._binding_nodes(left):
            v = self._var(self._t(b, ctx), None, node, "LOOP", scan, ctx)
            v.source = src
            scan.variables.append(v)

    def _source_text(self, value: Optional[Node], ctx: _Ctx) -> str:
        if value is None:
            return ""
        text = self._cap(_WS.sub(" ", self._t(value, ctx)), 100)
        return text if value.type in ("identifier", "member_expression", "this") else f"({text})"

    def _binding_nodes(self, n: Optional[Node]) -> list[Node]:
        if n is None:
            return []
        t = n.type
        if t in ("identifier", "shorthand_property_identifier_pattern"):
            return [n]
        if t == "pair_pattern":
            return self._binding_nodes(n.child_by_field_name("value"))
        if t in ("assignment_pattern", "object_assignment_pattern"):
            return self._binding_nodes(n.child_by_field_name("left"))
        if t in ("rest_pattern", "object_pattern", "array_pattern"):
            out: list[Node] = []
            for c in n.named_children:
                out += self._binding_nodes(c)
            return out
        return []

    def _signature(self, start: Node, body: Optional[Node], ctx: _Ctx) -> str:
        end = body.start_byte if body is not None else start.end_byte
        text = ctx.src[start.start_byte:max(end, start.start_byte)].decode("utf-8", "replace")
        return self._cap(_WS.sub(" ", text).strip().rstrip(";").strip(), 300)

    def _jsdoc(self, target: Node, ctx: _Ctx) -> Optional[str]:
        prev = target.prev_sibling
        if prev is None or prev.type != "comment":
            return None
        text = self._t(prev, ctx)
        if not text.startswith("/**") or prev.end_point.row < target.start_point.row - 1:
            return None
        return self._clean_doc(text)

    def _module_doc(self, root: Node, ctx: "_Ctx") -> Optional[str]:
        first = root.children[0] if root.children else None
        if first is None or first.type != "comment":
            return None
        text = self._t(first, ctx)               # from the ORIGINAL source: the tree may come from a masked copy
        if not text.startswith("/**"):
            return None
        nxt = first.next_sibling
        detached = nxt is None or nxt.start_point.row > first.end_point.row + 1
        if detached or re.search(r"@(file|module|fileoverview)\b", text):
            return self._clean_doc(text)
        return None

    def _clean_doc(self, text: str) -> Optional[str]:
        body = text[3:-2] if text.endswith("*/") else text[3:]
        lines = [re.sub(r"^\s*\*?\s?", "", ln) for ln in _LINE_SPLIT.split(body)]
        doc = "\n".join(lines).strip()
        if len(doc) > self.max_docstring_length:
            doc = doc[: self.max_docstring_length] + "…"
        return doc or None

    def _module_name(self, rel_path: str) -> Optional[str]:
        stem = posixpath.splitext(rel_path)[0]
        if stem.endswith("/index"):
            stem = stem[: -len("/index")]
        return stem or None

    def _first_error(self, root: Node) -> Optional[Node]:
        stack = [root]
        while stack:
            n = stack.pop()
            if n.is_error or n.is_missing:
                return n
            stack.extend(reversed([c for c in n.children if c.has_error or c.is_missing]))
        return None

    def _type_text(self, n: Optional[Node], ctx: _Ctx) -> Optional[str]:
        if n is None:
            return None
        text = self._t(n, ctx).strip()
        if text.startswith(":"):
            text = text[1:].strip()
        return self._cap(_WS.sub(" ", text), 300) or None

    def _string_value(self, n: Optional[Node], ctx: _Ctx) -> str:
        if n is None:
            return ""
        text = self._t(n, ctx)
        return text[1:-1] if len(text) >= 2 and text[0] in "'\"`" else text

    def _t(self, n: Optional[Node], ctx: _Ctx) -> str:
        if n is None:
            return ""
        return ctx.src[n.start_byte:n.end_byte].decode("utf-8", "replace")

    def _cap(self, text: Optional[str], limit: Optional[int] = None) -> str:
        text = text or ""
        cap = limit or self.max_value_length
        return text if not cap or len(text) <= cap else text[:cap] + "…"

    @staticmethod
    def _hash(text: str) -> str:
        import hashlib
        return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()