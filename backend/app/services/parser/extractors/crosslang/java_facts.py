"""
Cross-language facts of Java source (tree-sitter, second pass after the Java extractor): embedded SQL and explicit JPA mappings.

SQL: string arguments of JDBC / Spring / JPA calls (prepareStatement, createNativeQuery, queryForObject, query, update, execute, ...), text blocks, `+` concatenation
(dynamic), SQL-named variables, `@Query(value = "...", nativeQuery = true)` and `@NamedNativeQuery(query = "...")`. JPQL (`@Query("select u from User u")`, `createQuery`) names
entities, not tables, and is NOT treated as SQL.

JPA: `@Entity` + `@Table(name = "t")` (explicit table); `@Entity` alone maps by the implementation's naming strategy, which the source does not say: the mapping is
recorded as implicit with the plausible names (class name, snake_case). `@Column(name = "c")`, `@JoinColumn(name = "c")` and `@Id` fields give column mappings (the field name when no
name is written: implicit).
"""
from __future__ import annotations

import re
from typing import Optional

import tree_sitter_java as _tsj
from tree_sitter import Language, Node, Parser

from app.services.parser.extractors.web_common import clip
from app.services.parser.models.parser_models import FileInfo, ReferenceInfo, SymbolInfo

from . import sql_strings
from .sql_strings import DB_CALLS, SQL_NAME, Literal

_PARSER: Optional[Parser] = None
_ESC = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "b": "\b", "f": "\f", "0": "\0"}


def _parser() -> Parser:
    global _PARSER
    if _PARSER is None:
        _PARSER = Parser(Language(_tsj.language()))
    return _PARSER


class JavaFacts:
    def __init__(self, info: FileInfo, source: str):
        self.info, self.source = info, source
        self.data = source.encode("utf-8", errors="replace")
        self.ascii = len(self.data) == len(source)
        self.consts: dict[str, Literal] = {}
        self.analysed: set[int] = set()
        self.sql_syms: list[SymbolInfo] = []
        self.spans: list[tuple[int, int, SymbolInfo]] = []
        self._flatten(info.symbols)

    def _flatten(self, syms) -> None:
        for s in syms:
            self.spans.append((s.start_line, s.end_line, s))
            self._flatten(s.children)

    def owner_at(self, line: int) -> Optional[str]:
        best = None
        for a, b, s in self.spans:
            if a <= line <= b and s.symbol_type in ("METHOD", "CLASS", "INTERFACE", "ENUM"):
                if best is None or (b - a) < (best[1] - best[0]):
                    best = (a, b, s)
        return best[2].symbol_id if best else None

    def class_symbol(self, name: str) -> Optional[SymbolInfo]:
        return next((s for _, _, s in self.spans if s.symbol_type in ("CLASS", "INTERFACE", "ENUM") and s.name == name), None)

    def text(self, n: Node) -> str:
        return self.data[n.start_byte:n.end_byte].decode("utf-8", errors="replace")

    def char(self, byte: int) -> int:
        return byte if self.ascii else len(self.data[:byte].decode("utf-8", errors="replace"))

    def ref(self, kind: str, name: str, node: Node, *, qualifier: Optional[str] = None, dynamic: bool = False, owner: Optional[str] = None, **attrs) -> None:
        line = node.start_point.row + 1
        self.info.references.append(ReferenceInfo(
            kind=kind, name=name, start_line=line, end_line=node.end_point.row + 1, column=node.start_point.column,
            owner=owner if owner is not None else self.owner_at(line), qualifier=qualifier, dynamic=dynamic,
            attributes={k: v for k, v in attrs.items() if v not in (None, [], {}, "")}))

    # ------------------------------------------------------------------ string values
    def literal(self, n: Node, depth: int = 0) -> Optional[Literal]:
        line, col = n.start_point.row + 1, n.start_point.column
        if n.type == "string_literal":
            raw = self.text(n)
            block = raw.startswith('"""')
            inner = raw[3:-3] if block else raw[1:-1]
            exact = "\\" not in inner and not block
            value = re.sub(r"\\(.)", lambda m: _ESC.get(m.group(1), m.group(1)), inner) if "\\" in inner else inner
            return Literal(value, self.char(n.start_byte + (3 if block else 1)), exact, line=line, col=col)
        if n.type == "binary_expression" and any(c.type == "+" for c in n.children) and depth < 8:
            frags: list[str] = []
            dyn = False
            for c in n.children:
                if c.type == "+":
                    continue
                sub = self.literal(c, depth + 1)
                if sub is None:
                    dyn = True
                else:
                    frags += list(sub.fragments) if sub.dynamic else [sub.value]
                    dyn = dyn or sub.dynamic
            if frags:
                return Literal("".join(frags), self.char(n.start_byte), False, dyn, tuple(frags) if dyn else (), line, col)
            return None
        if n.type == "parenthesized_expression" and n.named_child_count == 1:
            return self.literal(n.named_children[0], depth + 1)
        if n.type == "identifier" and depth == 0 and self.text(n) in self.consts:
            c = self.consts[self.text(n)]
            return Literal(c.value, c.offset, c.exact, c.dynamic, c.fragments, c.line, c.col)
        if n.type == "method_invocation" and depth < 6:
            nm = n.child_by_field_name("name")
            obj = n.child_by_field_name("object")
            if nm is not None and self.text(nm) in ("formatted", "format") and obj is not None:
                base = self.literal(obj if self.text(nm) == "formatted" else (n.child_by_field_name("arguments").named_children[0]
                                                                              if n.child_by_field_name("arguments") and n.child_by_field_name("arguments").named_children else obj), depth + 1)
                if base is not None and not base.dynamic:
                    return Literal(base.value, base.offset, False, True, tuple(f for f in re.split(r"%[-#+ 0,(]*\d*(?:\.\d+)?[a-zA-Z]", base.value) if f), line, col)
        return None

    # ------------------------------------------------------------------ driver
    def run(self) -> None:
        tree = _parser().parse(self.data)
        root = tree.root_node
        stack = [root]
        while stack:                                                    # constants first
            n = stack.pop()
            if n.type == "variable_declarator":
                nm, val = n.child_by_field_name("name"), n.child_by_field_name("value")
                if nm is not None and val is not None and val.type in ("string_literal", "binary_expression"):
                    lit = self.literal(val)
                    if lit is not None and not lit.dynamic and self.text(nm) not in self.consts:
                        self.consts[self.text(nm)] = lit
            if n.type != "string_literal":
                stack.extend(reversed(n.children))
        self.walk(root)
        self.info.symbols.extend(self.sql_syms)

    def walk(self, n: Node) -> None:
        stack = [n]
        while stack:
            x = stack.pop()
            t = x.type
            if t == "method_invocation":
                self.call(x)
            elif t == "variable_declarator":
                self.declarator(x)
            elif t in ("class_declaration", "record_declaration"):
                self.jpa_class(x)
            elif t in ("annotation", "marker_annotation"):
                self.annotation_sql(x)
            if t != "string_literal":
                stack.extend(reversed(x.children))

    def analyse(self, lit: Literal, context: str, label: str, caller: Optional[str] = None) -> None:
        if lit.offset in self.analysed:
            return
        self.analysed.add(lit.offset)
        sym = sql_strings.analyze(self.info, self.source, lit, owner_parent=None, context=context, label=label, caller=caller)
        if sym is not None:
            self.sql_syms.append(sym)

    def call(self, n: Node) -> None:
        nm = n.child_by_field_name("name")
        args = n.child_by_field_name("arguments")
        if nm is None or args is None or not args.named_children:
            return
        name = self.text(nm)
        low = name.lower()
        if low == "createquery":
            return                                                       # JPQL names entities, not tables
        if low in DB_CALLS:
            lit = self.literal(args.named_children[0])
            if lit is not None:
                self.analyse(lit, f"call:{name}", name, name)

    def declarator(self, n: Node) -> None:
        nm, val = n.child_by_field_name("name"), n.child_by_field_name("value")
        if nm is None or val is None or not SQL_NAME.search(self.text(nm)) or val.type not in ("string_literal", "binary_expression"):
            return
        lit = self.literal(val)
        if lit is not None:
            self.analyse(lit, f"name:{self.text(nm)}", self.text(nm))

    # ------------------------------------------------------------------ annotations
    def _annotation_name(self, a: Node) -> str:
        nm = a.child_by_field_name("name")
        return self.text(nm).split(".")[-1] if nm is not None else ""

    def _annotation_pairs(self, a: Node) -> dict[str, Node]:
        out: dict[str, Node] = {}
        args = a.child_by_field_name("arguments")
        if args is None:
            return out
        for c in args.named_children:
            if c.type == "element_value_pair":
                k, v = c.child_by_field_name("key"), c.child_by_field_name("value")
                if k is not None and v is not None:
                    out[self.text(k)] = v
            else:
                out.setdefault("value", c)
        return out

    def annotation_sql(self, a: Node) -> None:
        name = self._annotation_name(a)
        pairs = self._annotation_pairs(a)
        if name == "Query":
            native = pairs.get("nativeQuery")
            if native is None or self.text(native) != "true":
                return                                                   # JPQL
            v = pairs.get("value")
            lit = self.literal(v) if v is not None else None
            if lit is not None:
                self.analyse(lit, "annotation:Query(nativeQuery)", "@Query", "Query")
        elif name == "NamedNativeQuery":
            v = pairs.get("query")
            lit = self.literal(v) if v is not None else None
            if lit is not None:
                self.analyse(lit, "annotation:NamedNativeQuery", "@NamedNativeQuery", "NamedNativeQuery")

    # ------------------------------------------------------------------ JPA
    def _modifiers(self, n: Node) -> list[Node]:
        mods = next((c for c in n.children if c.type == "modifiers"), None)
        return [c for c in mods.children if c.type in ("annotation", "marker_annotation")] if mods is not None else []

    def jpa_class(self, n: Node) -> None:
        anns = self._modifiers(n)
        names = {self._annotation_name(a): a for a in anns}
        if "Entity" not in names:
            return
        nm = n.child_by_field_name("name")
        cname = self.text(nm) if nm is not None else None
        if cname is None:
            return
        sym = self.class_symbol(cname)
        owner = sym.symbol_id if sym is not None else None
        table = None
        schema = None
        anchor = names["Entity"]
        if "Table" in names:
            pairs = self._annotation_pairs(names["Table"])
            if "name" in pairs:
                lit = self.literal(pairs["name"])
                table = lit.value if lit is not None and not lit.dynamic else None
                anchor = names["Table"]
            if "schema" in pairs:
                lit = self.literal(pairs["schema"])
                schema = lit.value if lit is not None and not lit.dynamic else None
        snake = re.sub(r"(?<!^)(?=[A-Z])", "_", cname).lower()
        self.ref("ORM_TABLE_MAPPING", table or cname, anchor, qualifier="jpa", owner=owner, explicit=bool(table) or None, implicit_name=(not table) or None,
                 alternatives=[cname, snake, cname.lower()] if not table else None, schema=schema, orm="jpa", model=cname)
        body = n.child_by_field_name("body")
        if body is None:
            return
        for member in body.children:
            if member.type != "field_declaration":
                continue
            fanns = {self._annotation_name(a): a for a in self._modifiers(member)}
            if not ({"Column", "Id", "JoinColumn", "Basic", "Enumerated", "Lob", "Temporal"} & set(fanns)):
                continue
            decl = next((c for c in member.children if c.type == "variable_declarator"), None)
            fn = decl.child_by_field_name("name") if decl is not None else None
            if fn is None:
                continue
            field = self.text(fn)
            col = None
            for key in ("Column", "JoinColumn"):
                if key in fanns:
                    pairs = self._annotation_pairs(fanns[key])
                    if "name" in pairs:
                        lit = self.literal(pairs["name"])
                        col = lit.value if lit is not None and not lit.dynamic else None
            camel = re.sub(r"(?<!^)(?=[A-Z])", "_", field).lower()
            self.ref("ORM_COLUMN_MAPPING", col or field, member, qualifier="jpa", owner=owner, field=field, explicit=bool(col) or None,
                     alternatives=[field, camel] if not col else None, table=table or cname, table_explicit=bool(table) or None, orm="jpa", model=cname)


def extract(info: FileInfo, source: str) -> None:
    try:
        JavaFacts(info, source).run()
    except Exception as exc:                                       # noqa: BLE001 - never break the file's own extraction
        info.attributes["crosslang_error"] = f"{type(exc).__name__}: {exc}"[:200]
