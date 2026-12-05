"""
TypeScript extractor (tree-sitter). Handles .ts .tsx .mts .cts (and .d.ts).

Subclasses JavaScriptExtractor, so everything documented there applies (imports,
exports, calls, closures, destructuring, free names, ...). This file adds what
TypeScript has on top of JavaScript:

  * interface   -> symbol_type "INTERFACE"; `extends` list in base_classes; property
                   signatures in `variables` (scope INSTANCE), method signatures as children.
  * enum        -> symbol_type "ENUM"; members in `variables` (scope CLASS, is_constant).
  * namespace / `declare module` -> symbol_type "NAMESPACE" with children.
  * type alias  -> symbol_type "TYPE_ALIAS": signature = the complete declaration text,
                   class_keywords["type"] = the aliased type expression, ["type_parameters"];
                   tags describe its shape (union, mapped, conditional, generic, ...).
  * abstract classes and members -> tag "abstract", modifiers ["abstract"].
  * overload signatures / `declare function` -> FUNCTION symbols tagged "overload" / "declare"
    (the implementation is a separate symbol; ids get #1, #2 like Python overloads).
  * class heritage: base_classes = [extended class] + implemented interfaces (type
    arguments stripped); class_keywords["extends"/"implements"] keep the full text.
  * accessibility (public/private/protected), readonly, override, static, abstract:
    `visibility` + `modifiers` on members; readonly fields get is_final.
  * constructor parameter properties (`constructor(private a: A)`) become instance
    attributes.
  * `import type`, `import x = require()`, `export =`.
  * Parameter/return/field types are kept as source text (type_hint / return_type).
    Optionality (`x?: T`) is explicit: ParameterInfo.is_optional, VariableInfo.is_optional,
    and the tag "optional" on optional methods.
    Decorators are metadata (`decorators`), never entries in `calls`.

.tsx files use the TSX grammar, everything else the plain TypeScript grammar.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Optional

import tree_sitter_typescript as _tsts
from tree_sitter import Language, Node

from app.services.parser.extractors.javascript_extractor import (
    _WS,
    JavaScriptExtractor,
    _Ctx,
    _Decl,
    _Scan,
)
from app.services.parser.models.parser_models import SymbolInfo, VariableInfo

_ACCESS = ("public", "private", "protected")
_MODIFIER_TOKENS = ("static", "abstract", "readonly", "async", "declare", "accessor", "get", "set")


class TypeScriptExtractor(JavaScriptExtractor):
    language = "typescript"
    extensions = (".ts", ".tsx", ".mts", ".cts")
    resolve_extensions = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".json")

    _declaring_types = JavaScriptExtractor._declaring_types | {
        "abstract_class_declaration", "enum_declaration", "internal_module",
        "module", "function_signature",
    }
    _method_member_types = ("method_definition", "abstract_method_signature", "method_signature")

    # ------------------------------------------------------------ grammar

    def _language_for(self, path: Path) -> Language:
        cache = self.__dict__.setdefault("_ts_languages", {})
        key = "tsx" if path.suffix.lower() == ".tsx" else "ts"
        if key not in cache:
            raw = _tsts.language_tsx() if key == "tsx" else _tsts.language_typescript()
            cache[key] = Language(raw)
        return cache[key]

    # Variance annotations (TypeScript 4.7): `interface Box<out T>`, `<in T>`, `<in out T>`. tree-sitter-typescript
    # 0.23.2 does not know them and reports a syntax error, which loses exact resolution in the whole file.
    # The candidate pattern is simple and linear. Whether a candidate really follows `<` or `,` (comments and
    # whitespace may sit in between: `<\n  /** @ts-ignore */\n  out T`) is decided by a bounded backward scan,
    # not by a regex with nested quantifiers (those backtrack catastrophically on hostile input).
    _VARIANCE = re.compile(rb"(?<![\w$])(in\s+out|out\s+in|in|out)(?=\s+[A-Za-z_$])")

    @staticmethod
    def _follows_type_param_separator(src: bytes, pos: int) -> bool:
        i = pos
        for _ in range(64):                                     # at most 64 whitespace/comment hops
            while i > 0 and src[i - 1:i] in b" \t\r\n":
                i -= 1
            if i == 0:
                return False
            if src[i - 2:i] == b"*/":                           # block comment: jump to its start
                start = src.rfind(b"/*", max(0, i - 2000), i - 2)
                if start < 0:
                    return False
                i = start
                continue
            window = max(0, i - 2000)                           # every scan is bounded: no quadratic behaviour
            line_start = src.rfind(b"\n", window, i) + 1 if src.rfind(b"\n", window, i) >= 0 else window
            comment = src.find(b"//", line_start, i)            # line comment ending right before here
            if comment >= 0:
                i = comment
                continue
            return src[i - 1:i] in (b"<", b",")
        return False

    def _variance_spans(self, src: bytes) -> list[tuple[int, int]]:
        return [(m.start(), m.end()) for m in self._VARIANCE.finditer(src)
                if self._follows_type_param_separator(src, m.start())]

    def _blank_variance(self, src: bytes) -> bytes:
        return self._blank_spans(src, self._variance_spans(src))

    def _masked_variants(self, src: bytes, path: Path):
        variance = [(a, b, "variance") for a, b in self._variance_spans(src)]
        amp = [(a, b, "amp") for a, b in self._ampersand_spans(src)] if path.suffix.lower() == ".tsx" else []
        candidates = [spans for spans in (variance, amp, variance + amp) if spans]    # JSX text only exists in .tsx
        if not (variance and amp):
            candidates = candidates[:1]                          # one kind only: the combined variant would be a duplicate
        return [(self._blank_spans(src, [(a, b) for a, b, _ in spans]), spans) for spans in candidates]

    def _module_name(self, rel_path: str) -> Optional[str]:
        stem = posixpath.splitext(rel_path)[0]
        if stem.endswith(".d"):                       # foo.d.ts -> foo
            stem = stem[:-2]
        if stem.endswith("/index"):
            stem = stem[: -len("/index")]
        return stem or None

    # ------------------------------------------------- declarations (hooks)

    def _boundary_core(self, node: Node, ctx: _Ctx) -> Optional[_Decl]:
        decl = super()._boundary_core(node, ctx)
        if decl is None:
            t = node.type
            name = node.child_by_field_name("name")
            if name is None:
                return None
            text = self._t(name, ctx)
            if t == "abstract_class_declaration":
                decl = _Decl(node, text, "class", node, tags=["abstract"])
            elif t == "interface_declaration":
                decl = _Decl(node, text, "interface", node)
            elif t == "enum_declaration":
                decl = _Decl(node, text, "enum", node)
            elif t in ("internal_module", "module"):
                decl = _Decl(node, text.strip("'\""), "namespace", node)
            elif t == "function_signature":
                decl = _Decl(node, text, "function", node, tags=["overload"])
            elif t == "type_alias_declaration":
                decl = _Decl(node, text, "type_alias", node)
        if decl is not None and node.parent is not None and node.parent.type == "ambient_declaration":
            decl.tags.append("declare")
        return decl

    def _build_kind(self, decl: _Decl, ctx: _Ctx, qualified: str, owner: Optional[str]) -> SymbolInfo:
        if decl.kind == "interface":
            sym = self._build_interface(decl, ctx, qualified, owner)
        elif decl.kind == "enum":
            sym = self._build_enum(decl, ctx, qualified, owner)
        elif decl.kind == "namespace":
            sym = self._build_namespace(decl, ctx, qualified, owner)
        elif decl.kind == "type_alias":
            sym = self._build_type_alias(decl, ctx, qualified, owner)
        else:
            sym = super()._build_kind(decl, ctx, qualified, owner)
        sym.modifiers = [m for m in ("abstract", "declare") if m in decl.tags]
        tparams = decl.node.child_by_field_name("type_parameters")
        if tparams is not None:
            sym.class_keywords.setdefault("type_parameters", self._cap(_WS.sub(" ", self._t(tparams, ctx)), 300))
            sym.type_parameters = [
                self._cap(_WS.sub(" ", self._t(c, ctx)), 120)
                for c in tparams.named_children if c.type == "type_parameter"
            ]
            if "generic" not in sym.tags:
                sym.tags.append("generic")
        return sym

    # ------------------------------------------------------------ type aliases

    _TYPE_TAGS = {
        "conditional_type": "conditional", "infer_type": "infer", "mapped_type_clause": "mapped",
        "template_literal_type": "template_literal", "index_type_query": "keyof",
        "lookup_type": "indexed_access", "type_query": "typeof",
    }
    _TOP_TYPE_TAGS = {
        "union_type": "union", "intersection_type": "intersection", "object_type": "object",
        "function_type": "function_type", "tuple_type": "tuple", "literal_type": "literal",
    }
    _TYPE_TEXT_CAP = 4000

    def _build_type_alias(self, decl: _Decl, ctx: _Ctx, qualified: str, owner: Optional[str]) -> SymbolInfo:
        node = decl.node
        value = node.child_by_field_name("value")
        keywords: dict[str, str] = {}
        if value is not None:
            keywords["type"] = self._cap(_WS.sub(" ", self._t(value, ctx)).strip(), self._TYPE_TEXT_CAP)
        return SymbolInfo(
            name=decl.name,
            symbol_type="TYPE_ALIAS",
            start_line=0,
            end_line=0,
            qualified_name=qualified,
            parent_name=owner,
            class_keywords=keywords,
            signature=self._cap(_WS.sub(" ", self._t(node, ctx)).strip().rstrip(";").strip(), self._TYPE_TEXT_CAP),
            tags=list(decl.tags) + self._type_kinds(value),
        )

    def _type_kinds(self, value: Optional[Node]) -> list[str]:
        """Shape tags from the type expression: union, mapped, conditional, keyof, ..."""
        if value is None:
            return []
        tags: list[str] = []
        top = self._TOP_TYPE_TAGS.get(value.type)
        if top:
            tags.append(top)
        stack, seen = [value], 0
        while stack and seen < 3000:
            n = stack.pop()
            seen += 1
            tag = self._TYPE_TAGS.get(n.type)
            if tag and tag not in tags:
                tags.append(tag)
            stack.extend(n.children)
        return tags

    # --------------------------------------------------------------- heritage

    def _heritage(self, node: Node, ctx: _Ctx) -> tuple[list[str], list[str], dict[str, str]]:
        bases: list[str] = []
        interfaces: list[str] = []
        keywords: dict[str, str] = {}
        for heritage in node.children:
            if heritage.type != "class_heritage":
                continue
            for clause in heritage.named_children:
                if clause.type == "extends_clause":
                    value = clause.child_by_field_name("value")
                    if value is not None:
                        bases.append(self._cap(_WS.sub(" ", self._t(value, ctx)), 200))
                        full = _WS.sub(" ", self._t(clause, ctx)).strip()
                        keywords["extends"] = self._cap(full.removeprefix("extends").strip(), 200)
                elif clause.type == "implements_clause":
                    types = [c for c in clause.named_children if c.type != "comment"]
                    interfaces += [self._type_name(c, ctx) for c in types]
                    keywords["implements"] = ", ".join(
                        self._cap(_WS.sub(" ", self._t(c, ctx)), 120) for c in types
                    )
        return bases, interfaces, keywords

    def _type_name(self, n: Node, ctx: _Ctx) -> str:
        if n.type == "generic_type":
            nm = n.child_by_field_name("name")
            if nm is not None:
                return self._t(nm, ctx)
        return self._cap(_WS.sub(" ", self._t(n, ctx)), 200)

    # ---------------------------------------------------------------- members

    def _method_decl(self, m: Node, ctx: _Ctx) -> _Decl:
        decl = super()._method_decl(m, ctx)
        if m.type == "abstract_method_signature":
            decl.tags.append("abstract")
        elif m.type == "method_signature":
            decl.tags.append("overload")
        return decl

    def _build_member(self, decl: _Decl, ctx: _Ctx, class_q: str) -> SymbolInfo:
        sym = super()._build_member(decl, ctx, class_q)
        src = decl.outer
        modifiers: list[str] = []
        for c in src.children:
            if c.type == "accessibility_modifier":
                modifiers.append(self._t(c, ctx))
            elif c.type == "override_modifier":
                modifiers.append("override")
            elif not c.is_named and c.type in _MODIFIER_TOKENS:
                modifiers.append(c.type)
        sym.modifiers = modifiers
        if any(c.type == "?" for c in src.children):
            sym.tags.append("optional")
        for m in modifiers:
            if m in _ACCESS:
                sym.visibility = m
                if m != "public":
                    sym.tags.append(m)
            elif m in ("abstract", "override", "readonly"):
                sym.tags.append(m)
        if decl.name == "constructor":
            sym.instance_attributes += self._parameter_properties(decl.node, sym.qualified_name, ctx)
        tparams = decl.node.child_by_field_name("type_parameters")
        if tparams is not None:
            sym.type_parameters = [
                self._cap(_WS.sub(" ", self._t(c, ctx)), 120)
                for c in tparams.named_children if c.type == "type_parameter"
            ]
            sym.tags.append("generic")
        sym.tags = list(dict.fromkeys(sym.tags))
        return sym

    def _parameter_properties(self, ctor: Node, qualified: str, ctx: _Ctx) -> list[VariableInfo]:
        """constructor(private readonly a: A) declares an instance attribute `a`."""
        out: list[VariableInfo] = []
        params = ctor.child_by_field_name("parameters")
        for p in (params.named_children if params is not None else []):
            if p.type not in ("required_parameter", "optional_parameter"):
                continue
            has_access = any(c.type == "accessibility_modifier" for c in p.children)
            readonly = any(c.type == "readonly" for c in p.children)
            pattern = p.child_by_field_name("pattern")
            if not (has_access or readonly) or pattern is None or pattern.type != "identifier":
                continue
            hint = self._type_text(p.child_by_field_name("type"), ctx)
            out.append(VariableInfo(
                name=self._t(pattern, ctx),
                type_hint=hint,
                scope="INSTANCE",
                start_line=p.start_point.row + 1,
                end_line=p.end_point.row + 1,
                kind="ANNOTATED" if hint else "ASSIGN",
                is_final=readonly,
                is_optional=p.type == "optional_parameter",
                defined_in=qualified,
            ))
        return out

    # -------------------------------------------------- interface / enum / ns

    def _build_interface(self, decl: _Decl, ctx: _Ctx, qualified: str, owner: Optional[str]) -> SymbolInfo:
        node = decl.node
        body = node.child_by_field_name("body")
        bases: list[str] = []
        keywords: dict[str, str] = {}
        for c in node.children:
            if c.type == "extends_type_clause":
                types = [t for t in c.named_children if t.type != "comment"]
                bases = [self._type_name(t, ctx) for t in types]
                keywords["extends"] = ", ".join(self._cap(_WS.sub(" ", self._t(t, ctx)), 120) for t in types)

        scan = _Scan(scope="CLASS", owner=qualified)
        variables: list[VariableInfo] = []
        members: list[_Decl] = []
        for m in (body.named_children if body is not None else []):
            name_node = m.child_by_field_name("name")
            if name_node is None:
                continue                                   # call/construct/index signatures
            name = self._t(name_node, ctx).strip("'\"")
            if m.type == "property_signature":
                hint = self._type_text(m.child_by_field_name("type"), ctx)
                v = self._var(name, None, m, "ANNOTATED" if hint else "ASSIGN", scan, ctx)
                v.type_hint = hint
                v.scope = "INSTANCE"
                v.is_final = any(c.type == "readonly" for c in m.children)
                v.is_optional = any(c.type == "?" for c in m.children)
                variables.append(v)
            elif m.type == "method_signature":
                members.append(_Decl(m, name, "method", m, tags=["signature"]))

        sym = SymbolInfo(
            name=decl.name,
            symbol_type="INTERFACE",
            start_line=0,
            end_line=0,
            qualified_name=qualified,
            parent_name=owner,
            base_classes=bases,
            class_keywords=keywords,
            variables=variables,
            signature=self._signature(node, body, ctx),
            tags=list(decl.tags),
        )
        for md in members:
            sym.children.append(self._build_member(md, ctx, qualified))
        return sym

    def _build_enum(self, decl: _Decl, ctx: _Ctx, qualified: str, owner: Optional[str]) -> SymbolInfo:
        node = decl.node
        body = node.child_by_field_name("body")
        scan = _Scan(scope="CLASS", owner=qualified)
        variables: list[VariableInfo] = []
        for m in (body.named_children if body is not None else []):
            if m.type == "enum_assignment":
                name_node, value = m.child_by_field_name("name"), m.child_by_field_name("value")
            elif m.type in ("property_identifier", "string"):
                name_node, value = m, None
            else:
                continue
            if name_node is None:
                continue
            v = self._var(self._t(name_node, ctx).strip("'\""), value, m, "ASSIGN", scan, ctx)
            v.is_constant = True
            variables.append(v)
        tags = list(decl.tags)
        if any(c.type == "const" for c in node.children):
            tags.append("const_enum")
        return SymbolInfo(
            name=decl.name,
            symbol_type="ENUM",
            start_line=0,
            end_line=0,
            qualified_name=qualified,
            parent_name=owner,
            variables=variables,
            signature=self._signature(node, body, ctx),
            tags=tags,
        )

    def _build_namespace(self, decl: _Decl, ctx: _Ctx, qualified: str, owner: Optional[str]) -> SymbolInfo:
        node = decl.node
        body = node.child_by_field_name("body")
        scan = _Scan(scope="GLOBAL", owner=qualified)
        if body is not None:
            self._scan(list(body.children), scan, ctx, this_ok=False)
        sym = SymbolInfo(
            name=decl.name,
            symbol_type="NAMESPACE",
            start_line=0,
            end_line=0,
            qualified_name=qualified,
            parent_name=owner,
            variables=scan.variables,
            calls=sorted(scan.calls, key=lambda c: (c.start_line, c.column)),
            complexity=scan.complexity,
            free_names=sorted(scan.loads - scan.declared),
            signature=self._signature(node, body, ctx),
            tags=list(decl.tags),
        )
        self._classify_free(sym, ctx)
        ctx.chain.append(("namespace", scan.declared))
        for d in scan.decls:
            sym.children.append(self._build(d, ctx, qualified))
        ctx.chain.pop()
        return sym

    # ---------------------------------------------------------------- imports

    def _esm_import(self, node: Node, ctx: _Ctx, scan: _Scan, cond: bool) -> None:
        clause = next((c for c in node.named_children if c.type == "import_require_clause"), None)
        if clause is None:
            super()._esm_import(node, ctx, scan, cond)
            return
        source = clause.child_by_field_name("source")          # import x = require("y")
        ident = next((c for c in clause.named_children if c.type == "identifier"), None)
        if source is not None:
            self._add_import(
                ctx, scan, node, self._string_value(source, ctx), [], {},
                self._t(ident, ctx) if ident is not None else None, False, cond, kind="require",
            )

    def _declared_names(self, decl: Node, ctx: _Ctx) -> list[str]:
        """`export declare function f(): void;` wraps the declaration in an ambient_declaration node."""
        if decl.type == "ambient_declaration":
            inner = next((c for c in decl.named_children if c.type != "comment"), None)
            return self._declared_names(inner, ctx) if inner is not None else []
        return super()._declared_names(decl, ctx)

    def _collect_exports(self, root: Node, ctx: _Ctx) -> tuple[list[str], dict[str, str], bool]:
        public, locals_map, opaque = super()._collect_exports(root, ctx)
        for node in root.named_children:                       # export = Foo;
            if node.type == "export_statement" and any(c.type == "=" for c in node.children):
                value = next((c for c in node.named_children if c.type == "identifier"), None)
                if "=" not in public:
                    public.append("=")
                if value is not None:
                    locals_map.setdefault(self._t(value, ctx), "=")
                    ctx.export_targets.setdefault("=", self._t(value, ctx))
                else:
                    opaque = True
        return public, locals_map, opaque