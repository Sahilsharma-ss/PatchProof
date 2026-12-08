"""
Java extractor (tree-sitter). Handles .java.

Reports syntactic facts only; cross-file resolution belongs to
dependency_resolver.py. Output is the common FileInfo / SymbolInfo model.

Conventions specific to Java (so the resolver knows what it gets):
  * FileInfo.module_name        "<package>.<PrimaryType>" (the public top-level type,
                                else the first type, else the file stem).
  * FileInfo.exports            names of public top-level types.
  * FileInfo.global_variables   always empty (Java has no globals; static fields live
                                on their class as SymbolInfo.variables).
  * FileInfo.module_calls       always empty (no top-level code). Static initializers
                                and field initializers are scanned into the owning
                                class's `calls`.
  * FileInfo.has_main_guard     True if a `public static void main(String[])` exists.
  * ImportInfo                  mirrors Python's "from pkg import name":
        import a.b.C;           module="a.b", imported_names=["C"]
        import a.b.*;           module="a.b", imported_names=["*"], is_star=True
        import static a.b.C.m;  module="a.b.C", imported_names=["m"]
        import static a.b.C.*;  module="a.b.C", imported_names=["*"], is_star=True
      resolved_module == module. candidate_modules lists every dotted prefix with at
      least two segments, longest first (so nested-class imports like a.b.Outer.Inner
      try a.b.Outer.Inner, then a.b.Outer, then a.b).
      Static imports are not distinguishable from normal ones in ImportInfo; the
      imported name tells you (lower-case member vs. upper-case type).
  * SymbolInfo.symbol_type      CLASS (classes + records), INTERFACE (interfaces +
                                annotation types), ENUM, METHOD (methods AND
                                constructors; constructors carry the "constructor" tag
                                and are named after their class).
  * SymbolInfo.tags             kind: interface, enum, record, annotation_type,
                                constructor, compact_constructor, annotation_element;
                                modifiers: static, abstract, final, synchronized,
                                native, default, sealed, non_sealed;
                                other: override, nested, local, varargs, exported
                                (public top-level type), entrypoint (main method).
  * SymbolInfo.visibility       public | protected | private | package. Interface
                                members, enum constants and annotation elements are
                                implicitly public; enum constructors implicitly private;
                                local classes have None.
  * SymbolInfo.decorators       annotations without the leading "@".
  * SymbolInfo.base_classes     simple/qualified type names with generics stripped
                                (superclass first, then implemented/extended interfaces).
                                class_keywords keeps the full text under "extends",
                                "implements" and "permits".
  * SymbolInfo.raises           `throws` clause types plus types thrown with `throw`.
  * SymbolInfo.handled_exceptions  every type named in a catch clause.
  * Calls                       method calls, `new Foo()` (is_constructor=True),
                                this(...)/super(...) (called_name "this"/"super"),
                                enum-constant constructor calls, and method references
                                (`Foo::bar` -> called_name "bar", callee_expr "Foo::bar";
                                `Foo::new` -> constructor call).
  * Lambdas and anonymous classes are scanned inline: their calls belong to the
    enclosing method. Local classes/records/enums/interfaces become child symbols
    tagged "local".
  * accessed_attributes         fields touched via `this.x` or by bare name (when the
                                name is a field of an enclosing class and not shadowed).
  * free_names / free_name_kinds
        CAPTURED    local of an enclosing method (local classes only)
        IMPORT      simple name brought in by an import
        MODULE      type declared in this file
        BUILTIN     java.lang type / common java.lang annotation
        UNRESOLVED  anything else (same-package types, wildcard imports, inherited
                    fields, ...) - the resolver decides.
  * Syntax errors do not stop extraction: tree-sitter recovers, the partial result is
    returned and FileInfo.parse_error is set to the first error location.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import tree_sitter_java as _tsjava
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

_TYPE_DECLS = {
    "class_declaration", "interface_declaration", "enum_declaration",
    "record_declaration", "annotation_type_declaration",
}
_METHOD_DECLS = {
    "method_declaration", "constructor_declaration",
    "compact_constructor_declaration", "annotation_type_element_declaration",
}
_FIELD_DECLS = {"field_declaration", "constant_declaration"}
_BRANCH_TYPES = {
    "if_statement", "for_statement", "enhanced_for_statement", "while_statement",
    "do_statement", "catch_clause", "ternary_expression",
}
_ANNOTATIONS = {"annotation", "marker_annotation"}
_COMMENTS = {"line_comment", "block_comment"}
_SYMBOL_TYPE = {
    "class_declaration": "CLASS",
    "record_declaration": "CLASS",
    "interface_declaration": "INTERFACE",
    "annotation_type_declaration": "INTERFACE",
    "enum_declaration": "ENUM",
}
_KIND_TAG = {
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "record",
    "annotation_type_declaration": "annotation_type",
}
# (parent node type) -> field holding a *declared/referenced member name*, which is
# not a variable read.
_NAME_FIELDS = {
    "method_invocation": "name",
    "field_access": "field",
    "method_declaration": "name",
    "constructor_declaration": "name",
    "compact_constructor_declaration": "name",
    "annotation_type_element_declaration": "name",
    "variable_declarator": "name",
    "formal_parameter": "name",
    "catch_formal_parameter": "name",
    "enhanced_for_statement": "name",
    "resource": "name",
    "enum_constant": "name",
    "element_value_pair": "key",
    "instanceof_expression": "name",
}
_JAVA_LANG = frozenset({
    "Object", "String", "StringBuilder", "StringBuffer", "CharSequence", "Class",
    "System", "Math", "StrictMath", "Integer", "Long", "Short", "Byte", "Character",
    "Boolean", "Double", "Float", "Number", "Void", "Enum", "Record", "Iterable",
    "Comparable", "Runnable", "Thread", "ThreadLocal", "Process", "ProcessBuilder",
    "Runtime", "AutoCloseable", "Cloneable", "Throwable", "Exception",
    "RuntimeException", "Error", "AssertionError", "ArithmeticException",
    "ArrayIndexOutOfBoundsException", "ClassCastException",
    "IllegalArgumentException", "IllegalStateException",
    "IndexOutOfBoundsException", "NullPointerException", "NumberFormatException",
    "UnsupportedOperationException", "InterruptedException",
    "CloneNotSupportedException", "ClassNotFoundException", "StackOverflowError",
    "OutOfMemoryError", "SecurityException", "StackWalker", "Appendable",
    "Override", "Deprecated", "SuppressWarnings", "FunctionalInterface",
    "SafeVarargs",
})
_ROOT_PACKAGES = frozenset({"java", "javax", "jakarta", "org", "com", "net", "io"})
_WS = re.compile(r"\s+")
_LINE_SPLIT = re.compile(r"\r\n|\r|\n")
_GENERICS = re.compile(r"<[^<>]*>")
_IMPORT = re.compile(r"import\s+(static\s+)?([\w$.\s]+?)\s*(\.\s*\*)?\s*;", re.S)


ANONYMOUS = "<anonymous>"   # pseudo parameter name of CallInfo.lambda_params: the call sits in an anonymous class body


@dataclass
class _Scan:
    scope: str
    owner: Optional[str] = None
    type_name: str = ""
    variables: list[VariableInfo] = field(default_factory=list)
    instance_attrs: list[VariableInfo] = field(default_factory=list)
    calls: list[CallInfo] = field(default_factory=list)
    raises: list[str] = field(default_factory=list)
    handled: list[str] = field(default_factory=list)
    decls: list[Node] = field(default_factory=list)       # local type declarations
    attrs: set[str] = field(default_factory=set)
    complexity: int = 1
    declared: set[str] = field(default_factory=set)        # names bound in this scope
    loads: set[str] = field(default_factory=set)           # names / types read
    skip: set[int] = field(default_factory=set)            # declaration identifiers (start byte)


@dataclass
class _Ctx:
    rel_path: str
    src: bytes
    imports: list[ImportInfo] = field(default_factory=list)
    import_names: set[str] = field(default_factory=set)
    file_types: set[str] = field(default_factory=set)
    seen_ids: dict[str, int] = field(default_factory=dict)
    # Stacks describing the classes currently being built (innermost last).
    class_fields: list[dict] = field(default_factory=list)   # name -> (scope, type)
    outer_tparams: list[set] = field(default_factory=list)
    captured: list[set] = field(default_factory=list)        # locals of enclosing methods


class JavaExtractor(BaseExtractor):
    language = "java"
    extensions = (".java",)

    def __init__(
        self,
        repo_root: str | Path | None = None,
        include_source: bool = False,
        max_value_length: int = 300,
        max_docstring_length: int = 4000,
        max_file_bytes: int = 5_000_000,
        raise_on_error: bool = False,
    ) -> None:
        super().__init__(repo_root, max_file_bytes, raise_on_error)
        self.include_source = include_source
        self.max_value_length = max_value_length
        self.max_docstring_length = max_docstring_length
        self._lang = Language(_tsjava.language())

    # ==================================================================
    # ENTRY POINT
    # ==================================================================

    def extract_source(
        self, source: str, file_path: str | Path = "<string>", encoding: str = "utf-8"
    ) -> FileInfo:
        path = Path(file_path)
        info = self._new_file_info(path, source, encoding)
        ctx = _Ctx(rel_path=info.relative_path, src=source.encode("utf-8", "replace"))

        try:
            tree = Parser(self._lang).parse(ctx.src)
        except Exception as exc:  # grammar/ABI problems, etc.
            if self.raise_on_error:
                raise
            info.parse_error = f"{type(exc).__name__}: {exc}"
            return info

        root = tree.root_node
        if root.has_error:
            bad = self._first_error(root)
            info.parse_error = (
                f"SyntaxError: unexpected syntax near line {bad.start_point.row + 1}"
                if bad is not None else "SyntaxError"
            )

        info.docstring = self._module_doc(root)
        ctx.file_types = self._collect_type_names(root, ctx)

        package: Optional[str] = None
        top_types: list[Node] = []
        for child in root.named_children:
            if child.type == "package_declaration":
                package = _WS.sub("", self._t(child, ctx)).removeprefix("package").rstrip(";") or None
            elif child.type == "import_declaration":
                self._import(child, ctx)
            elif child.type in _TYPE_DECLS:
                top_types.append(child)

        for node in top_types:
            info.symbols.append(self._build_type(node, ctx, None, False, top_level=True))

        info.package_name = package
        info.imports = sorted(ctx.imports, key=lambda i: i.start_line)
        info.exports = [s.name for s in info.symbols if s.visibility == "public"]
        info.has_main_guard = any(self._has_entrypoint(s) for s in info.symbols)
        info.module_name = self._module_name(package, path, info.symbols)
        return info

    # ==================================================================
    # IMPORTS / MODULE
    # ==================================================================

    def _import(self, node: Node, ctx: _Ctx) -> None:
        m = _IMPORT.fullmatch(self._t(node, ctx).strip())
        if m is None:
            return
        qualified = _WS.sub("", m.group(2))
        star = m.group(3) is not None
        if star:
            module, names = qualified, ["*"]
        elif "." in qualified:
            module, last = qualified.rsplit(".", 1)
            names = [last]
            ctx.import_names.add(last)
        else:
            module, names = qualified, [qualified]
            ctx.import_names.add(qualified)
        parts = qualified.split(".")
        candidates = [".".join(parts[:i]) for i in range(len(parts), 1, -1)]
        ctx.imports.append(ImportInfo(
            module=module,
            imported_names=names,
            is_star=star,
            is_static=bool(m.group(1)),
            resolved_module=module,
            candidate_modules=candidates or [qualified],
            scope="MODULE",
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
        ))

    def _module_name(self, package: Optional[str], path: Path, symbols: list[SymbolInfo]) -> str:
        primary = next((s.name for s in symbols if s.visibility == "public"), None)
        if primary is None:
            stem = path.stem
            primary = stem if not stem.startswith("<") else (symbols[0].name if symbols else stem)
        return f"{package}.{primary}" if package else primary

    def _collect_type_names(self, root: Node, ctx: _Ctx) -> set[str]:
        names: set[str] = set()
        stack = [root]
        while stack:
            n = stack.pop()
            if n.type in _TYPE_DECLS:
                nm = n.child_by_field_name("name")
                if nm is not None:
                    names.add(self._t(nm, ctx))
            stack.extend(n.children)
        return names

    def _has_entrypoint(self, sym: SymbolInfo) -> bool:
        return "entrypoint" in sym.tags or any(self._has_entrypoint(c) for c in sym.children)

    # ==================================================================
    # TYPE DECLARATIONS
    # ==================================================================

    def _build_type(
        self, node: Node, ctx: _Ctx, parent_q: Optional[str], parent_is_iface: bool,
        top_level: bool = False, local: bool = False,
    ) -> SymbolInfo:
        t = node.type
        name_node = node.child_by_field_name("name")
        name = self._t(name_node, ctx) if name_node is not None else "<anonymous>"
        qualified = f"{parent_q}.{name}" if parent_q else name
        symbol_id, def_index = self._claim_id(ctx, qualified)

        mods, annos = self._mods(node, ctx)
        body = node.child_by_field_name("body")
        is_iface = t in ("interface_declaration", "annotation_type_declaration")
        members = self._members(body)

        # ---- member name table (needed before any method body is scanned)
        fields_map: dict[str, tuple[str, Optional[str]]] = {}
        for m in members:
            if m.type in _FIELD_DECLS:
                fmods, _ = self._mods(m, ctx)
                scope = "CLASS" if (is_iface or "static" in fmods) else "INSTANCE"
                hint = self._type_text(m.child_by_field_name("type"), ctx)
                for d in self._declarators(m):
                    dn = d.child_by_field_name("name")
                    if dn is not None:
                        fields_map[self._t(dn, ctx)] = (scope, hint)
            elif m.type == "enum_constant":
                cn = m.child_by_field_name("name")
                if cn is not None:
                    fields_map[self._t(cn, ctx)] = ("CLASS", name)
        components = node.child_by_field_name("parameters") if t == "record_declaration" else None
        if components is not None:
            for p in self._params_from(components, ctx):
                fields_map[p.name] = ("INSTANCE", p.type_hint)

        ctx.class_fields.append(fields_map)
        ctx.outer_tparams.append(self._type_param_names(node, ctx))

        # ---- class-level scan: heritage, annotations, field initializers, init blocks
        scan = _Scan(scope="CLASS", owner=qualified, type_name=name)
        if name_node is not None:
            scan.skip.add(name_node.start_byte)
        roots: list[Node] = [
            c for c in node.children
            if c.type not in _COMMENTS and not (name_node is not None and c == name_node)
            and not (body is not None and c == body)
        ]
        static_vars: list[VariableInfo] = []
        instance_vars: list[VariableInfo] = []
        for m in members:
            if m.type in _FIELD_DECLS:
                roots.append(m)
                fmods, _ = self._mods(m, ctx)
                scope = "CLASS" if (is_iface or "static" in fmods) else "INSTANCE"
                final = "final" in fmods or is_iface
                hint = self._type_text(m.child_by_field_name("type"), ctx)
                for d in self._declarators(m):
                    dn = d.child_by_field_name("name")
                    if dn is None:
                        continue
                    v = VariableInfo(
                        name=self._t(dn, ctx),
                        value=self._value_text(d.child_by_field_name("value"), ctx),
                        type_hint=self._with_dims(hint, d, ctx),
                        scope=scope,
                        start_line=m.start_point.row + 1,
                        end_line=m.end_point.row + 1,
                        kind="ANNOTATED",
                        is_constant=final and scope == "CLASS",
                        is_final=final,
                        defined_in=qualified,
                        is_private="private" in fmods,
                    )
                    (static_vars if scope == "CLASS" else instance_vars).append(v)
            elif m.type == "enum_constant":
                roots.append(m)
                cn = m.child_by_field_name("name")
                if cn is not None:
                    static_vars.append(VariableInfo(
                        name=self._t(cn, ctx),
                        value=self._value_text(m.child_by_field_name("arguments"), ctx),
                        type_hint=name,
                        scope="CLASS",
                        start_line=m.start_point.row + 1,
                        end_line=m.end_point.row + 1,
                        kind="ASSIGN",
                        is_constant=True,
                        is_final=True,
                        defined_in=qualified,
                    ))
            elif m.type in ("static_initializer", "block"):
                roots.append(m)
        if components is not None:
            for p in self._params_from(components, ctx):
                instance_vars.append(VariableInfo(
                    name=p.name, type_hint=p.type_hint, scope="INSTANCE",
                    start_line=node.start_point.row + 1, end_line=node.start_point.row + 1,
                    kind="ANNOTATED", is_final=True, defined_in=qualified, is_private=True,
                ))
        self._scan(roots, scan, ctx)

        # ---- heritage
        bases, interfaces, keywords = self._heritage(node, ctx)

        # ---- tags / visibility
        tags: list[str] = []
        kind_tag = _KIND_TAG.get(t)
        if kind_tag:
            tags.append(kind_tag)
        for kw in ("abstract", "final", "static", "sealed", "non-sealed"):
            if kw in mods:
                tags.append(kw.replace("-", "_"))
        if local:
            tags.append("local")
        elif not top_level:
            tags.append("nested")
        visibility = self._visibility(mods, implicit_public=parent_is_iface and not local)
        if local:
            visibility = None
        if top_level and visibility == "public":
            tags.append("exported")

        sym = SymbolInfo(
            name=name,
            symbol_type=_SYMBOL_TYPE[t],
            start_line=0,
            end_line=0,
            qualified_name=qualified,
            parent_name=parent_q,
            parameters=self._params_from(components, ctx) if components is not None else [],
            decorators=[self._cap(_WS.sub(" ", self._t(a, ctx)).lstrip("@"), 200) for a in annos],
            base_classes=bases,
            interfaces=interfaces,
            class_keywords=keywords,
            type_parameters=self._type_param_list(node, ctx),
            variables=static_vars + scan.variables,                    # + locals of initializer blocks
            calls=sorted(scan.calls, key=lambda c: (c.start_line, c.column)),
            tags=tags,
            visibility=visibility,
            modifiers=mods,
            complexity=scan.complexity,
            signature=self._signature(node, body, ctx),
        )

        # ---- children: members first (source order), then local types
        in_enum = t == "enum_declaration"
        for m in members:
            if m.type in _TYPE_DECLS:
                sym.children.append(self._build_type(m, ctx, qualified, is_iface))
            elif m.type in _METHOD_DECLS:
                sym.children.append(self._build_method(m, ctx, qualified, name, is_iface, in_enum))
        ctx.captured.append(scan.declared)
        for d in scan.decls:
            sym.children.append(self._build_type(d, ctx, qualified, False, local=True))
        ctx.captured.pop()

        sym.free_names, sym.free_name_kinds = self._free(scan, ctx)
        sym.accessed_attributes = sorted(scan.attrs)

        seen: set[str] = set()
        attrs: list[VariableInfo] = []
        # Only this class's own methods contribute; nested classes/enums/records keep theirs.
        for v in instance_vars + [
            a for c in sym.children if c.symbol_type == "METHOD" for a in c.instance_attributes
        ]:
            if v.scope == "INSTANCE" and v.name not in seen:
                seen.add(v.name)
                attrs.append(v)
        sym.instance_attributes = attrs

        ctx.class_fields.pop()
        ctx.outer_tparams.pop()
        self._finish(sym, node, ctx, symbol_id, def_index)
        return sym

    def _members(self, body: Optional[Node]) -> list[Node]:
        if body is None:
            return []
        out: list[Node] = []
        for c in body.named_children:
            if c.type in _COMMENTS:
                continue
            if c.type == "enum_body_declarations":
                out += [x for x in c.named_children if x.type not in _COMMENTS]
            else:
                out.append(c)
        return out

    def _heritage(self, node: Node, ctx: _Ctx) -> tuple[list[str], list[str], dict[str, str]]:
        """(extended types, implemented interfaces, raw clause text)."""
        bases: list[str] = []
        interfaces: list[str] = []
        keywords: dict[str, str] = {}
        for c in node.children:
            if c.type == "superclass":
                items = [n for n in c.named_children if n.type not in _COMMENTS]
                label = "extends"
            elif c.type == "extends_interfaces":
                items, label = self._type_list(c), "extends"
            elif c.type == "super_interfaces":
                items, label = self._type_list(c), "implements"
            elif c.type == "permits":
                items, label = self._type_list(c), "permits"
            else:
                continue
            if not items:
                continue
            texts = [self._cap(_WS.sub(" ", self._t(i, ctx)), 200) for i in items]
            keywords[label] = ", ".join(texts)
            if label == "implements":
                interfaces += [self._strip_generics(x) for x in texts]
            elif label != "permits":
                bases += [self._strip_generics(x) for x in texts]    # extends (class or interface)
        return bases, interfaces, keywords

    def _type_list(self, n: Node) -> list[Node]:
        tl = next((c for c in n.named_children if c.type == "type_list"), n)
        return [c for c in tl.named_children if c.type not in _COMMENTS]

    # ==================================================================
    # METHODS / CONSTRUCTORS
    # ==================================================================

    def _build_method(
        self, node: Node, ctx: _Ctx, class_q: str, class_name: str,
        in_iface: bool, in_enum: bool,
    ) -> SymbolInfo:
        t = node.type
        is_ctor = t in ("constructor_declaration", "compact_constructor_declaration")
        name_node = node.child_by_field_name("name")
        name = self._t(name_node, ctx) if name_node is not None else class_name
        qualified = f"{class_q}.{name}"
        symbol_id, def_index = self._claim_id(ctx, qualified)

        mods, annos = self._mods(node, ctx)
        body = node.child_by_field_name("body")
        decorators = [self._cap(_WS.sub(" ", self._t(a, ctx)).lstrip("@"), 200) for a in annos]
        params = self._params_from(node.child_by_field_name("parameters"), ctx)

        # ---- scan everything except the method's own name
        scan = _Scan(scope="LOCAL", owner=qualified, type_name=class_name)
        if name_node is not None:
            scan.skip.add(name_node.start_byte)
        roots = [
            c for c in node.children
            if c.type not in _COMMENTS and not (name_node is not None and c == name_node)
        ]
        self._scan(roots, scan, ctx)

        # ---- raises: declared `throws` first, then thrown in the body
        declared_throws: list[str] = []
        for c in node.children:
            if c.type == "throws":
                declared_throws += [
                    self._strip_generics(_WS.sub(" ", self._t(n, ctx)))
                    for n in c.named_children if n.type not in _COMMENTS
                ]

        # ---- tags / visibility
        tags: list[str] = []
        if is_ctor:
            tags.append("constructor")
        if t == "compact_constructor_declaration":
            tags.append("compact_constructor")
        if t == "annotation_type_element_declaration":
            tags.append("annotation_element")
        for kw in ("static", "abstract", "final", "synchronized", "native", "default"):
            if kw in mods:
                tags.append(kw)
        if in_iface and body is None and t == "method_declaration" and not (
            {"static", "default", "private"} & set(mods)
        ):
            tags.append("abstract")
        if any(d.split("(")[0].split(".")[-1] == "Override" for d in decorators):
            tags.append("override")
        if any(p.kind == "VAR_POSITIONAL" for p in params):
            tags.append("varargs")
        if (
            t == "method_declaration" and name == "main" and "static" in mods
            and len(params) == 1 and (params[0].type_hint or "").startswith("String")
        ):
            tags.append("entrypoint")

        if in_iface or t == "annotation_type_element_declaration":
            visibility = self._visibility(mods, implicit_public=True)
        elif in_enum and is_ctor:
            visibility = self._visibility(mods, implicit_private=True)
        else:
            visibility = self._visibility(mods)

        ret = None if is_ctor else self._with_dims(
            self._type_text(node.child_by_field_name("type"), ctx), node, ctx
        )

        sym = SymbolInfo(
            name=name,
            symbol_type="METHOD",
            start_line=0,
            end_line=0,
            qualified_name=qualified,
            parent_name=class_q,
            parameters=params,
            return_type=ret,
            decorators=decorators,
            variables=scan.variables,
            calls=sorted(scan.calls, key=lambda c: (c.start_line, c.column)),
            tags=list(dict.fromkeys(tags)),
            visibility=visibility,
            modifiers=mods,
            complexity=scan.complexity,
            raises=list(dict.fromkeys(declared_throws + self._thrown_types(scan))),
            handled_exceptions=list(dict.fromkeys(scan.handled)),
            type_parameters=self._type_param_list(node, ctx),
            instance_attributes=scan.instance_attrs,
            signature=self._signature(node, body, ctx),
        )
        sym.free_names, sym.free_name_kinds = self._free(scan, ctx)
        sym.accessed_attributes = sorted(scan.attrs)

        ctx.captured.append(scan.declared)
        for d in scan.decls:
            sym.children.append(self._build_type(d, ctx, qualified, False, local=True))
        ctx.captured.pop()

        self._finish(sym, node, ctx, symbol_id, def_index)
        return sym

    def _params_from(self, pn: Optional[Node], ctx: _Ctx) -> list[ParameterInfo]:
        if pn is None or pn.type != "formal_parameters":
            return []
        out: list[ParameterInfo] = []
        for p in pn.named_children:
            if p.type == "formal_parameter":
                nm = p.child_by_field_name("name")
                if nm is None:
                    continue
                hint = self._with_dims(self._type_text(p.child_by_field_name("type"), ctx), p, ctx)
                out.append(ParameterInfo(name=self._t(nm, ctx), type_hint=hint))
            elif p.type == "spread_parameter":
                decl = next((c for c in p.named_children if c.type == "variable_declarator"), None)
                tnode = next(
                    (c for c in p.named_children
                     if c.type not in {"modifiers", "variable_declarator"} | _COMMENTS),
                    None,
                )
                nm = decl.child_by_field_name("name") if decl is not None else None
                if nm is None:
                    continue
                hint = self._type_text(tnode, ctx)
                out.append(ParameterInfo(
                    name=self._t(nm, ctx),
                    type_hint=f"{hint}..." if hint else None,
                    kind="VAR_POSITIONAL",
                ))
        return out

    # ==================================================================
    # SCOPE WALKER
    # ==================================================================

    def _scan(self, roots: list[Node], scan: _Scan, ctx: _Ctx) -> None:
        stack = [(n, ()) for n in reversed(roots)]
        while stack:
            node, shadow = stack.pop()
            n_calls = len(scan.calls)
            t = node.type
            if t in _COMMENTS:
                continue

            # complexity
            if t in _BRANCH_TYPES:
                scan.complexity += 1
            elif t == "switch_label":
                if self._t(node, ctx).lstrip().startswith("case"):
                    scan.complexity += 1
            elif t == "binary_expression":
                op = node.child_by_field_name("operator")
                if op is not None and self._t(op, ctx) in ("&&", "||"):
                    scan.complexity += 1

            # local type declarations become child symbols; do not descend
            if t in _TYPE_DECLS:
                nm = node.child_by_field_name("name")
                if nm is not None:
                    scan.declared.add(self._t(nm, ctx))
                scan.decls.append(node)
                continue

            if t in ("scoped_identifier", "scoped_type_identifier"):
                first = re.match(r"[A-Za-z_$][\w$]*", self._t(node, ctx))
                if first is not None and first.group(0)[:1].isupper():
                    scan.loads.add(first.group(0))
                continue

            if t == "method_invocation":
                self._invocation(node, scan, ctx)
            elif t == "object_creation_expression":
                self._creation(node, scan, ctx)
            elif t == "explicit_constructor_invocation":
                self._explicit_ctor(node, scan, ctx)
            elif t == "method_reference":
                self._method_ref(node, scan, ctx)
            elif t == "enum_constant":
                self._enum_constant(node, scan, ctx)
            elif t == "variable_declarator":
                self._declarator(node, scan, ctx)
            elif t == "formal_parameter":
                nm = node.child_by_field_name("name")
                if nm is not None:
                    self._declare(nm, scan, ctx)
            elif t == "spread_parameter":
                decl = next((c for c in node.named_children if c.type == "variable_declarator"), None)
                nm = decl.child_by_field_name("name") if decl is not None else None
                if nm is not None:
                    self._declare(nm, scan, ctx)
                for child in reversed(node.children):
                    if decl is None or child != decl:
                        stack.append((child, shadow))
                continue
            elif t == "catch_formal_parameter":
                self._catch_param(node, scan, ctx)
            elif t == "enhanced_for_statement":
                self._for_each(node, scan, ctx)
            elif t == "resource":
                self._resource(node, scan, ctx)
            elif t == "lambda_expression":
                self._lambda_params(node, scan, ctx)
            elif t == "instanceof_expression":
                nm = node.child_by_field_name("name")
                if nm is not None:
                    self._declare(nm, scan, ctx)
                    scan.variables.append(VariableInfo(
                        name=self._t(nm, ctx), type_hint=self._type_text(node.child_by_field_name("right"), ctx), scope="LOCAL",
                        start_line=node.start_point.row + 1, end_line=node.end_point.row + 1, kind="PATTERN", defined_in=scan.owner))
            elif t in ("type_pattern", "record_pattern_component"):
                ty = next((c for c in node.named_children if c.type != "identifier"), None)
                for c in node.children:
                    if c.type == "identifier":
                        self._declare(c, scan, ctx)
                        if ty is not None:
                            scan.variables.append(VariableInfo(
                                name=self._t(c, ctx), type_hint=self._type_text(ty, ctx), scope="LOCAL",
                                start_line=node.start_point.row + 1, end_line=node.end_point.row + 1, kind="PATTERN", defined_in=scan.owner))
            elif t == "type_parameter":
                first = next((c for c in node.children if c.type == "type_identifier"), None)
                if first is not None:
                    scan.declared.add(self._t(first, ctx))
                    scan.skip.add(first.start_byte)
            elif t == "throw_statement":
                scan.raises.append(self._thrown(node, ctx))
            elif t == "assignment_expression":
                self._assignment(node, scan, ctx)
            elif t == "field_access":
                obj = node.child_by_field_name("object")
                fld = node.child_by_field_name("field")
                if obj is not None and obj.type == "this" and fld is not None:
                    scan.attrs.add(self._t(fld, ctx))
            elif t == "identifier":
                self._record_load(node, scan, ctx)
            elif t == "type_identifier":
                name = self._t(node, ctx)
                if node.start_byte not in scan.skip and name != "var":
                    scan.loads.add(name)

            if shadow and len(scan.calls) > n_calls:       # calls made here sit inside lambda(s) / anonymous class bodies
                for c in scan.calls[n_calls:]:
                    c.lambda_params = list(shadow)
            child_shadow = shadow
            if t == "lambda_expression":
                child_shadow = shadow + tuple(n for n in self._lambda_names(node, ctx) if n not in shadow)
            for child in reversed(node.children):
                if t in ("object_creation_expression", "enum_constant") and child.type == "class_body":
                    stack.append((child, shadow + (ANONYMOUS,)))        # members of an anonymous class are not visible to us
                else:
                    stack.append((child, child_shadow))

    def _lambda_names(self, node: Node, ctx: _Ctx) -> list[str]:
        params = node.child_by_field_name("parameters")
        if params is None:
            return []
        if params.type == "identifier":
            return [self._t(params, ctx)]
        out = []
        for c in params.named_children:
            if c.type == "identifier":
                out.append(self._t(c, ctx))
            elif c.type in ("formal_parameter", "spread_parameter"):
                nm = c.child_by_field_name("name") or next((d.child_by_field_name("name") for d in c.named_children if d.type == "variable_declarator"), None)
                if nm is not None:
                    out.append(self._t(nm, ctx))
        return out

    # ----------------------------------------------------------- bindings

    def _declare(self, ident: Node, scan: _Scan, ctx: _Ctx) -> None:
        scan.declared.add(self._t(ident, ctx))
        scan.skip.add(ident.start_byte)

    def _declarator(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        name = node.child_by_field_name("name")
        if name is None:
            return
        self._declare(name, scan, ctx)
        parent = node.parent
        if parent is None or parent.type != "local_variable_declaration":
            return
        hint = self._with_dims(self._type_text(parent.child_by_field_name("type"), ctx), node, ctx)
        mods, _ = self._mods(parent, ctx)
        is_var = hint == "var"
        scan.variables.append(VariableInfo(
            name=self._t(name, ctx),
            value=self._value_text(node.child_by_field_name("value"), ctx),
            type_hint=None if is_var else hint,
            scope="LOCAL",
            start_line=parent.start_point.row + 1,
            end_line=parent.end_point.row + 1,
            kind="ASSIGN" if is_var else "ANNOTATED",
            is_constant="final" in mods,
            is_final="final" in mods,
            defined_in=scan.owner,
        ))

    def _catch_param(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        nm = node.child_by_field_name("name")
        ctype = next((c for c in node.named_children if c.type == "catch_type"), None)
        types = [
            self._strip_generics(_WS.sub(" ", self._t(c, ctx)))
            for c in (ctype.named_children if ctype is not None else [])
            if c.type not in _COMMENTS
        ]
        scan.handled += types
        if nm is not None:
            self._declare(nm, scan, ctx)
            scan.variables.append(VariableInfo(
                name=self._t(nm, ctx),
                type_hint=" | ".join(types) or None,
                scope="LOCAL",
                start_line=node.start_point.row + 1,
                end_line=node.end_point.row + 1,
                kind="EXCEPT",
                defined_in=scan.owner,
            ))

    def _for_each(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        nm = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if nm is None:
            return
        self._declare(nm, scan, ctx)
        hint = self._with_dims(self._type_text(node.child_by_field_name("type"), ctx), node, ctx)
        src = f"each({self._cap(_WS.sub(' ', self._t(value, ctx)), 100)})" if value is not None else None
        scan.variables.append(VariableInfo(
            name=self._t(nm, ctx),
            type_hint=None if hint == "var" else hint,
            scope="LOCAL",
            start_line=node.start_point.row + 1,
            end_line=node.start_point.row + 1,
            kind="LOOP",
            defined_in=scan.owner,
            source=src,
        ))

    def _resource(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        nm = node.child_by_field_name("name")
        if nm is None:
            return
        self._declare(nm, scan, ctx)
        hint = self._type_text(node.child_by_field_name("type"), ctx)
        scan.variables.append(VariableInfo(
            name=self._t(nm, ctx),
            value=self._value_text(node.child_by_field_name("value"), ctx),
            type_hint=None if hint == "var" else hint,
            scope="LOCAL",
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            kind="WITH",
            defined_in=scan.owner,
        ))

    def _lambda_params(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        params = node.child_by_field_name("parameters")
        if params is None:
            return
        if params.type == "identifier":
            self._declare(params, scan, ctx)
        elif params.type == "inferred_parameters":
            for c in params.named_children:
                if c.type == "identifier":
                    self._declare(c, scan, ctx)
        elif params.type == "formal_parameters":                   # explicitly typed: `(Repo y) -> ...`
            for c in params.named_children:
                if c.type != "formal_parameter":
                    continue
                nm = c.child_by_field_name("name")
                hint = self._type_text(c.child_by_field_name("type"), ctx)
                if nm is not None and hint and hint != "var":
                    scan.variables.append(VariableInfo(
                        name=self._t(nm, ctx), type_hint=hint, scope="LOCAL", start_line=c.start_point.row + 1,
                        end_line=c.end_point.row + 1, kind="LAMBDA_PARAM", defined_in=scan.owner))

    def _assignment(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        op = node.child_by_field_name("operator")
        if left is None:
            return
        augmented = op is not None and self._t(op, ctx) != "="
        fields: dict = {}
        for d in ctx.class_fields:
            fields.update(d)

        name: Optional[str] = None
        if left.type == "field_access":
            obj = left.child_by_field_name("object")
            fld = left.child_by_field_name("field")
            if obj is not None and obj.type == "this" and fld is not None:
                name = self._t(fld, ctx)
        elif left.type == "identifier":
            ident = self._t(left, ctx)
            if ident not in scan.declared and ident in fields:
                name = ident
                scan.skip.add(left.start_byte)       # a field write, not a free-name read
            elif ident in scan.declared and not augmented:
                scan.skip.add(left.start_byte)       # plain local write
        if name is None:
            return
        scan.attrs.add(name)
        scope, hint = fields.get(name, ("INSTANCE", None))
        scan.instance_attrs.append(VariableInfo(
            name=name,
            value=self._value_text(right, ctx),
            type_hint=hint,
            scope=scope,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            kind="AUGMENTED" if augmented else "ASSIGN",
            defined_in=scan.owner,
        ))

    def _record_load(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        if node.start_byte in scan.skip:
            return
        parent = node.parent
        if parent is not None:
            pt = parent.type
            nf = _NAME_FIELDS.get(pt)
            if nf is not None and parent.child_by_field_name(nf) == node:
                return
            if pt in ("labeled_statement", "break_statement", "continue_statement"):
                return
            if pt == "method_reference" and node != parent.children[0]:
                return
        scan.loads.add(self._t(node, ctx))

    # -------------------------------------------------------------- calls

    def _arguments_text(self, args: Optional[Node], ctx: _Ctx) -> list[str]:
        """Source text of each argument (capped), so a resolver can read literal and simple argument types."""
        if args is None:
            return []
        return [self._cap(_WS.sub(" ", self._t(c, ctx)), 80) for c in args.named_children if c.type not in _COMMENTS][:12]

    def _arg_count(self, args: Optional[Node]) -> int:
        if args is None:
            return 0
        return sum(1 for c in args.named_children if c.type not in _COMMENTS)

    def _invocation(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        name = node.child_by_field_name("name")
        obj = node.child_by_field_name("object")
        if name is None:
            return
        called = self._t(name, ctx)
        receiver = self._cap(_WS.sub(" ", self._t(obj, ctx)), 200) if obj is not None else None
        scan.calls.append(CallInfo(
            called_name=called,
            receiver=receiver,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            column=node.start_point.column,
            callee_expr=self._cap(f"{receiver}.{called}" if receiver else called, 200),
            call_kind="ATTRIBUTE" if obj is not None else "NAME",
            arg_count=self._arg_count(node.child_by_field_name("arguments")),
            arguments=self._arguments_text(node.child_by_field_name("arguments"), ctx),
            is_self_call=obj is not None and obj.type == "this",
            is_super_call=obj is not None and obj.type == "super",
        ))

    def _creation(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        typ = node.child_by_field_name("type")
        if typ is None:
            return
        outer: Optional[Node] = None
        for c in node.children:                      # `outer.new Inner()`
            if c.type == "new":
                break
            if c.is_named and c.type not in _COMMENTS:
                outer = c
        full = self._strip_generics(_WS.sub(" ", self._t(typ, ctx)))
        if outer is not None:
            receiver, called = self._cap(_WS.sub(" ", self._t(outer, ctx)), 200), full
        elif "." in full:
            receiver, called = full.rsplit(".", 1)
        else:
            receiver, called = None, full
        scan.calls.append(CallInfo(
            called_name=called,
            receiver=receiver,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            column=node.start_point.column,
            callee_expr=self._cap(full, 200),
            call_kind="ATTRIBUTE" if receiver else "NAME",
            arg_count=self._arg_count(node.child_by_field_name("arguments")),
            arguments=self._arguments_text(node.child_by_field_name("arguments"), ctx),
            is_constructor=True,
        ))

    def _explicit_ctor(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        ctor = node.child_by_field_name("constructor")
        word = ctor.type if ctor is not None else next(
            (c.type for c in node.children if c.type in ("this", "super")), None
        )
        if word is None:
            return
        scan.calls.append(CallInfo(
            called_name=word,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            column=node.start_point.column,
            callee_expr=word,
            call_kind="NAME",
            arg_count=self._arg_count(node.child_by_field_name("arguments")),
            arguments=self._arguments_text(node.child_by_field_name("arguments"), ctx),
            is_self_call=word == "this",
            is_super_call=word == "super",
        ))

    def _enum_constant(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        if not scan.type_name:
            return
        nm = node.child_by_field_name("name")
        if nm is not None:
            scan.skip.add(nm.start_byte)
        scan.calls.append(CallInfo(
            called_name=scan.type_name,
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            column=node.start_point.column,
            callee_expr=scan.type_name,
            call_kind="NAME",
            arg_count=self._arg_count(node.child_by_field_name("arguments")),
            arguments=self._arguments_text(node.child_by_field_name("arguments"), ctx),
            is_constructor=True,
        ))

    def _method_ref(self, node: Node, scan: _Scan, ctx: _Ctx) -> None:
        kids = [c for c in node.children if c.type not in _COMMENTS]
        if len(kids) < 3:
            return
        first, last = kids[0], kids[-1]
        text = self._cap(_WS.sub(" ", self._t(node, ctx)), 200)
        base = dict(
            start_line=node.start_point.row + 1,
            end_line=node.end_point.row + 1,
            column=node.start_point.column,
            callee_expr=text,
        )
        if last.type == "new":
            scan.calls.append(CallInfo(
                called_name=self._strip_generics(_WS.sub(" ", self._t(first, ctx))),
                call_kind="NAME", is_constructor=True, is_method_ref=True, **base,
            ))
        else:
            scan.calls.append(CallInfo(
                called_name=self._t(last, ctx),
                receiver=self._cap(_WS.sub(" ", self._t(first, ctx)), 200),
                call_kind="ATTRIBUTE",
                is_self_call=first.type == "this",
                is_super_call=first.type == "super",
                is_method_ref=True,
                **base,
            ))

    @staticmethod
    def _thrown_types(scan: _Scan) -> list[str]:
        """
        What the body throws, as type names. `throw e;` names a variable: when `e` is a caught
        exception, use its type(s); any other non-type expression (`throw build();`) is dropped
        rather than reported as if it were an exception class.
        """
        caught = {v.name: v.type_hint for v in scan.variables if v.kind == "EXCEPT" and v.type_hint}
        out: list[str] = []
        for r in scan.raises:
            if r in caught:
                out += [t.strip() for t in caught[r].split("|")]
            elif re.fullmatch(r"[A-Z][\w.]*", r):
                out.append(r)
        return out

    def _thrown(self, node: Node, ctx: _Ctx) -> str:
        expr = next((c for c in node.named_children if c.type not in _COMMENTS), None)
        if expr is None:
            return "<unknown>"
        if expr.type == "object_creation_expression":
            typ = expr.child_by_field_name("type")
            if typ is not None:
                return self._strip_generics(_WS.sub(" ", self._t(typ, ctx)))
        return self._cap(self._t(expr, ctx), 80)

    # ----------------------------------------------------- free names

    def _free(self, scan: _Scan, ctx: _Ctx) -> tuple[list[str], dict[str, str]]:
        fields: dict = {}
        for d in ctx.class_fields:
            fields.update(d)
        tparams: set[str] = set().union(*ctx.outer_tparams) if ctx.outer_tparams else set()
        captured: set[str] = set().union(*ctx.captured) if ctx.captured else set()
        names: list[str] = []
        kinds: dict[str, str] = {}
        for name in sorted(scan.loads):
            if name in scan.declared or name in tparams:
                continue
            if name in fields:
                scan.attrs.add(name)
                continue
            if name in captured:
                kind = "CAPTURED"
            elif name in ctx.import_names:
                kind = "IMPORT"
            elif name in ctx.file_types:
                kind = "MODULE"
            elif name in _JAVA_LANG:
                kind = "BUILTIN"
            elif name in _ROOT_PACKAGES:
                continue                       # root of a fully qualified name
            else:
                kind = "UNRESOLVED"
            names.append(name)
            kinds[name] = kind
        return names, kinds

    # ==================================================================
    # SHARED SYMBOL FIELDS
    # ==================================================================

    def _claim_id(self, ctx: _Ctx, qualified: str) -> tuple[str, int]:
        index = ctx.seen_ids.get(qualified, 0)
        ctx.seen_ids[qualified] = index + 1
        base = f"{ctx.rel_path}::{qualified}"
        return (base if index == 0 else f"{base}#{index}"), index

    def _finish(
        self, sym: SymbolInfo, node: Node, ctx: _Ctx, symbol_id: str, def_index: int
    ) -> None:
        sig_start = self._sig_start(node)
        text = ctx.src[node.start_byte:node.end_byte].decode("utf-8", "replace")
        sym.symbol_id = symbol_id
        sym.definition_index = def_index
        sym.start_line = sig_start.start_point.row + 1
        sym.end_line = node.end_point.row + 1
        sym.decorated_start_line = node.start_point.row + 1
        sym.body_hash = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
        sym.source = text if self.include_source else None
        sym.docstring = self._javadoc(node, ctx)
        sym.tags = list(dict.fromkeys(sym.tags))

    def _sig_start(self, node: Node) -> Node:
        """First node of the declaration proper (after any annotations)."""
        m = next((c for c in node.children if c.type == "modifiers"), None)
        if m is None:
            return node
        for c in m.children:
            if c.type not in _ANNOTATIONS and c.type not in _COMMENTS:
                return c
        return m.next_sibling or m

    def _signature(self, node: Node, body: Optional[Node], ctx: _Ctx) -> str:
        start = self._sig_start(node).start_byte
        end = body.start_byte if body is not None else node.end_byte
        text = ctx.src[start:max(end, start)].decode("utf-8", "replace")
        return self._cap(_WS.sub(" ", text).strip().rstrip(";").strip(), 300)

    def _mods(self, node: Node, ctx: _Ctx) -> tuple[list[str], list[Node]]:
        """(modifier keywords as written, annotation nodes)."""
        m = next((c for c in node.children if c.type == "modifiers"), None)
        keywords: list[str] = []
        annos: list[Node] = []
        if m is not None:
            for c in m.children:
                if c.type in _ANNOTATIONS:
                    annos.append(c)
                elif c.type not in _COMMENTS:
                    keywords.append(self._t(c, ctx))
        return keywords, annos

    @staticmethod
    def _visibility(
        mods: list[str], implicit_public: bool = False, implicit_private: bool = False
    ) -> str:
        for v in ("public", "protected", "private"):
            if v in mods:
                return v
        if implicit_public:
            return "public"
        if implicit_private:
            return "private"
        return "package"

    def _type_param_list(self, node: Node, ctx: _Ctx) -> list[str]:
        """Type parameters with their bounds as written, e.g. ["T extends Comparable<T>", "ID"]."""
        tp = node.child_by_field_name("type_parameters")
        if tp is None:
            return []
        return [self._cap(_WS.sub(" ", self._t(p, ctx)), 120)
                for p in tp.named_children if p.type == "type_parameter"]

    def _type_param_names(self, node: Node, ctx: _Ctx) -> set[str]:
        tp = node.child_by_field_name("type_parameters")
        out: set[str] = set()
        if tp is not None:
            for p in tp.named_children:
                if p.type == "type_parameter":
                    first = next((c for c in p.children if c.type == "type_identifier"), None)
                    if first is not None:
                        out.add(self._t(first, ctx))
        return out

    def _declarators(self, decl: Node) -> list[Node]:
        return [c for c in decl.named_children if c.type == "variable_declarator"]

    # ==================================================================
    # DOCS / TEXT HELPERS
    # ==================================================================

    def _javadoc(self, target: Node, ctx: _Ctx) -> Optional[str]:
        prev = target.prev_sibling
        if prev is None or prev.type != "block_comment":
            return None
        text = self._t(prev, ctx)
        if not text.startswith("/**") or prev.end_point.row < target.start_point.row - 1:
            return None
        return self._clean_doc(text)

    def _module_doc(self, root: Node) -> Optional[str]:
        first = root.children[0] if root.children else None
        if first is None or first.type != "block_comment":
            return None
        text = first.text.decode("utf-8", "replace")
        if not text.startswith("/**"):
            return None
        nxt = first.next_sibling
        detached = nxt is None or nxt.start_point.row > first.end_point.row + 1
        if detached or nxt.type == "package_declaration" or re.search(r"@(file|module)\b", text):
            return self._clean_doc(text)
        return None

    def _clean_doc(self, text: str) -> Optional[str]:
        body = text[3:-2] if text.endswith("*/") else text[3:]
        lines = [re.sub(r"^\s*\*?\s?", "", ln) for ln in _LINE_SPLIT.split(body)]
        doc = "\n".join(lines).strip()
        if len(doc) > self.max_docstring_length:
            doc = doc[: self.max_docstring_length] + "…"
        return doc or None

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
        return self._cap(_WS.sub(" ", self._t(n, ctx)).strip(), 300) or None

    def _with_dims(self, hint: Optional[str], owner: Node, ctx: _Ctx) -> Optional[str]:
        """Append C-style array dimensions (`int a[]`) to a type text."""
        dims = owner.child_by_field_name("dimensions")
        if hint is not None and dims is not None:
            return hint + _WS.sub("", self._t(dims, ctx))
        return hint

    def _value_text(self, n: Optional[Node], ctx: _Ctx) -> Optional[str]:
        if n is None:
            return None
        return self._cap(_WS.sub(" ", self._t(n, ctx)))

    @staticmethod
    def _strip_generics(text: str) -> str:
        prev = None
        while prev != text:
            prev, text = text, _GENERICS.sub("", text)
        return text.strip()

    def _t(self, n: Optional[Node], ctx: _Ctx) -> str:
        if n is None:
            return ""
        return ctx.src[n.start_byte:n.end_byte].decode("utf-8", "replace")

    def _cap(self, text: Optional[str], limit: Optional[int] = None) -> str:
        text = text or ""
        cap = limit or self.max_value_length
        return text if not cap or len(text) <= cap else text[:cap] + "…"