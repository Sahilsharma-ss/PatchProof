"""
Cross-language facts of JavaScript / TypeScript source (.js .jsx .mjs .cjs .ts .tsx .mts .cts), read with tree-sitter after the language's own extractor.

References (kinds in app/resolution/cross), always from a STATIC argument; anything else is kept as a dynamic reference:
  JS_DOM_ID            `X.getElementById("id")`
  JS_DOM_QUERY         `X.querySelector[All]("sel")`, `.closest("sel")`, `.matches("sel")`; jQuery `$("sel")` / `jQuery("sel")` (qualifier `jquery`)
  JS_CLASSLIST         `X.classList.add|remove|toggle|contains|replace("a", ...)`, `X.className = "a b"` (qualifier = operation), jQuery addClass / removeClass /
                       toggleClass / hasClass. One reference per class name.
  JS_CSS_MODULE_CLASS  `styles.box` / `styles["box-1"]` where `styles` is bound by `import styles from "./x.module.css"` (or require); attributes: module, binding
  JS_STYLE_IMPORT      `import "./x.css"`, `import styles from "./x.module.css"`, `require("./x.css")`
  EMBEDDED_SQL_*       a SQL string (see sql_strings.py) and entities SQL_EMBEDDED_QUERY
  ORM_TABLE_MAPPING / ORM_COLUMN_MAPPING   TypeORM `@Entity("t")` / `@Entity({name})` / `@Column({name})`, sequelize-typescript `@Table({tableName})`, Sequelize
                       `sequelize.define("t", {...})` and `Model.init({...}, {tableName})` (explicit names only; an undeclared column name is the field name, marked implicit)

Entities: JSX_ELEMENT for every DOM element (lower-case tag) of JSX/TSX: tag, id, classes, static attributes, nested like the markup (component elements are
transparent: their children belong to the nearest DOM ancestor). An id or class written as an expression is not guessed: the element is marked dynamic_class / dynamic_id.
Limits: at most JSX_LIMIT elements per file; `eval`, `innerHTML` and framework templating are invisible.
"""
from __future__ import annotations

import bisect
from pathlib import Path
from typing import Optional

import tree_sitter_javascript as _tsjs
import tree_sitter_typescript as _tsts
from tree_sitter import Language, Node, Parser

from app.services.parser.extractors.web_common import clip
from app.services.parser.models.parser_models import FileInfo, ReferenceInfo, SymbolInfo

from . import sql_strings
from .sql_strings import DB_CALLS, SQL_NAME, Literal

JSX_LIMIT = 3000
MAX_DEPTH = 350
STYLE_EXT = (".css", ".scss", ".sass", ".less", ".styl", ".pcss")
_PARSERS: dict[str, Parser] = {}
_CLASSLIST_OPS = {"add", "remove", "toggle", "contains", "replace"}
_QUERY_METHODS = {"queryselector", "queryselectorall", "closest", "matches"}
_JQ_CLASS = {"addclass": "add", "removeclass": "remove", "toggleclass": "toggle", "hasclass": "contains"}
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "`": "`", "0": "\0"}


def _parser(kind: str) -> Parser:
    p = _PARSERS.get(kind)
    if p is None:
        lang = {"js": _tsjs.language, "ts": _tsts.language_typescript, "tsx": _tsts.language_tsx}[kind]
        p = _PARSERS[kind] = Parser(Language(lang()))
    return p


def kind_for(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext in (".tsx",):
        return "tsx"
    if ext in (".ts", ".mts", ".cts"):
        return "ts"
    return "js"


class JsFacts:
    def __init__(self, info: FileInfo, source: str):
        self.info, self.source = info, source
        self.data = source.encode("utf-8", errors="replace")
        self.ascii = len(self.data) == len(source)
        self.line_starts = [0] + [i + 1 for i, ch in enumerate(source) if ch == "\n"]
        self.rel = info.relative_path
        self.style_bindings: dict[str, str] = {}
        self.consts: dict[str, Literal] = {}
        self.analysed: set[int] = set()
        self.jsx_count = 0
        self.spans = self._spans()
        self.sql_syms: list[SymbolInfo] = []
        self.top_jsx: list[SymbolInfo] = []

    # ------------------------------------------------------------------ positions and owners
    def char(self, byte: int) -> int:
        return byte if self.ascii else len(self.data[:byte].decode("utf-8", errors="replace"))

    def pos(self, node: Node) -> tuple[int, int]:
        return node.start_point.row + 1, node.start_point.column

    def text(self, node: Node) -> str:
        return self.data[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    def _spans(self) -> list[tuple[int, int, SymbolInfo]]:
        out: list[tuple[int, int, SymbolInfo]] = []

        def walk(syms):
            for s in syms:
                out.append((s.start_line, s.end_line, s))
                walk(s.children)

        walk(self.info.symbols)
        return out

    def owner_at(self, line: int) -> Optional[str]:
        best = None
        for a, b, s in self.spans:
            if a <= line <= b and s.symbol_type in ("FUNCTION", "METHOD", "CLASS"):
                if best is None or (b - a) < (best[1] - best[0]):
                    best = (a, b, s)
        return best[2].symbol_id if best else None

    def class_symbol(self, name: str, line: int) -> Optional[SymbolInfo]:
        for a, b, s in self.spans:
            if s.symbol_type == "CLASS" and s.name == name and a <= line <= b + 1:
                return s
        return next((s for _, _, s in self.spans if s.symbol_type == "CLASS" and s.name == name), None)

    def ref(self, kind: str, name: str, node: Node, *, qualifier: Optional[str] = None, dynamic: bool = False, owner: Optional[str] = None, **attrs) -> None:
        line, col = self.pos(node)
        self.info.references.append(ReferenceInfo(
            kind=kind, name=name, start_line=line, end_line=node.end_point.row + 1, column=col,
            owner=owner if owner is not None else self.owner_at(line), qualifier=qualifier, dynamic=dynamic,
            attributes={k: v for k, v in attrs.items() if v not in (None, [], {}, "")}))

    # ------------------------------------------------------------------ string values
    def literal(self, node: Node, depth: int = 0) -> Optional[Literal]:
        """The static or partly static string an expression denotes: a quoted string, a template, a `+` concatenation, a constant of this file."""
        t = node.type
        line, col = self.pos(node)
        if t == "string":
            frags = [c for c in node.children if c.type in ("string_fragment", "escape_sequence")]
            exact = not any(c.type == "escape_sequence" for c in node.children)
            value = "".join(self.text(c) if c.type == "string_fragment" else _unescape(self.text(c)) for c in frags)
            start = node.start_byte + 1
            return Literal(value, self.char(start), exact, line=line, col=col)
        if t == "template_string":
            subs = [c for c in node.children if c.type == "template_substitution"]
            parts = [c for c in node.children if c.type in ("string_fragment", "escape_sequence")]
            exact = not any(c.type == "escape_sequence" for c in parts)
            value = "".join(self.text(c) if c.type == "string_fragment" else _unescape(self.text(c)) for c in parts)
            if subs:
                return Literal(value, self.char(node.start_byte + 1), False, True, tuple(self.text(c) for c in parts if c.type == "string_fragment"), line, col)
            return Literal(value, self.char(node.start_byte + 1), exact, line=line, col=col)
        if t == "binary_expression" and any(c.type == "+" for c in node.children) and depth < 8:
            frags: list[str] = []
            dynamic = False
            for c in node.children:
                if c.type == "+":
                    continue
                sub = self.literal(c, depth + 1)
                if sub is None:
                    dynamic = True
                else:
                    frags += list(sub.fragments) if sub.dynamic else [sub.value]
                    dynamic = dynamic or sub.dynamic
            if frags:
                return Literal("".join(frags), self.char(node.start_byte), False, True, tuple(frags), line, col) if dynamic else \
                    Literal("".join(frags), self.char(node.start_byte), False, False, (), line, col)
            return None
        if t == "parenthesized_expression" and node.named_child_count == 1:
            return self.literal(node.named_children[0], depth + 1)
        if t == "identifier" and depth == 0 and self.text(node) in self.consts:
            c = self.consts[self.text(node)]
            return Literal(c.value, c.offset, c.exact, c.dynamic, c.fragments, c.line, c.col)
        if t == "as_expression" or t == "satisfies_expression" or t == "non_null_expression":
            inner = node.named_children[0] if node.named_children else None
            return self.literal(inner, depth + 1) if inner is not None else None
        return None

    # ------------------------------------------------------------------ driver
    def run(self, kind: str) -> None:
        tree = _parser(kind).parse(self.data)
        root = tree.root_node
        self.prepass(root)
        self.walk(root, None, 0)
        self.info.symbols.extend(self.sql_syms)
        self.info.symbols.extend(self.top_jsx)

    def prepass(self, root: Node) -> None:
        """Style-module bindings, and file-level string constants (`const SQL = "select ..."`)."""
        stack = [root]
        seen: dict[str, int] = {}
        while stack:
            n = stack.pop()
            if n.type == "import_statement":
                self.style_import(n)
            elif n.type == "variable_declarator":
                nm = n.child_by_field_name("name")
                val = n.child_by_field_name("value")
                if nm is not None and val is not None and nm.type == "identifier":
                    name = self.text(nm)
                    if val.type == "call_expression":
                        self.require_style(val, name)
                    lit = self.literal(val) if val.type in ("string", "template_string", "binary_expression") else None
                    seen[name] = seen.get(name, 0) + 1
                    if lit is not None and seen[name] == 1:
                        self.consts[name] = lit
                    elif seen[name] > 1:
                        self.consts.pop(name, None)
            if n.type not in ("string", "template_string"):
                stack.extend(reversed(n.children))

    # ------------------------------------------------------------------ style imports
    def style_import(self, n: Node) -> None:
        src = n.child_by_field_name("source")
        if src is None:
            return
        lit = self.literal(src)
        if lit is None or not lit.value.lower().endswith(STYLE_EXT):
            return
        binding = None
        named: list[str] = []
        clause = next((c for c in n.children if c.type == "import_clause"), None)
        if clause is not None:
            for c in clause.children:
                if c.type == "identifier":
                    binding = self.text(c)
                elif c.type == "namespace_import":
                    ident = next((x for x in c.children if x.type == "identifier"), None)
                    binding = self.text(ident) if ident is not None else None
                elif c.type == "named_imports":
                    named = [self.text(x.child_by_field_name("name") or x) for x in c.children if x.type == "import_specifier"]
        is_module = ".module." in lit.value.lower()
        if binding and (is_module or lit.value.lower().endswith(".css") or True):
            self.style_bindings[binding] = lit.value
        self.ref("JS_STYLE_IMPORT", lit.value, src, qualifier="import", dynamic=False, binding=binding, module=is_module or None,
                 side_effect=(clause is None) or None, named=named or None)

    def require_style(self, call: Node, binding: str) -> None:
        fn = call.child_by_field_name("function")
        args = call.child_by_field_name("arguments")
        if fn is None or args is None or self.text(fn) != "require" or not args.named_children:
            return
        lit = self.literal(args.named_children[0])
        if lit is not None and not lit.dynamic and lit.value.lower().endswith(STYLE_EXT):
            self.style_bindings[binding] = lit.value
            self.ref("JS_STYLE_IMPORT", lit.value, args.named_children[0], qualifier="require", binding=binding,
                     module=(".module." in lit.value.lower()) or None)

    # ------------------------------------------------------------------ the walk
    def walk(self, n: Node, jsx_parent: Optional[SymbolInfo], depth: int) -> None:
        if depth > MAX_DEPTH:
            return
        t = n.type
        if t == "call_expression":
            self.call(n)
        elif t == "assignment_expression":
            self.assignment(n)
        elif t == "member_expression":
            self.member(n)
        elif t == "subscript_expression":
            self.subscript(n)
        elif t == "variable_declarator":
            self.declarator(n)
        elif t == "expression_statement" and n.child_count == 1 and n.children[0].type == "call_expression":
            pass
        if t in ("class_declaration", "class", "abstract_class_declaration"):
            self.orm_class(n)
        if t in ("jsx_element", "jsx_self_closing_element"):
            jsx_parent = self.jsx(n, jsx_parent, depth)
            return
        for c in n.children:
            self.walk(c, jsx_parent, depth + 1)

    # ------------------------------------------------------------------ calls
    def call(self, n: Node) -> None:
        fn = n.child_by_field_name("function")
        args = n.child_by_field_name("arguments")
        if fn is None or args is None:
            return
        argn = args.named_children
        name = None
        recv: Optional[Node] = None
        if fn.type == "member_expression":
            prop = fn.child_by_field_name("property")
            recv = fn.child_by_field_name("object")
            name = self.text(prop) if prop is not None else None
        elif fn.type == "identifier":
            name = self.text(fn)
        if name is None:
            return
        low = name.lower()
        first = argn[0] if argn else None
        if fn.type == "member_expression" and low == "getelementbyid" and first is not None:
            self.dom_ref("JS_DOM_ID", first, qualifier="getElementById")
        elif fn.type == "member_expression" and low in _QUERY_METHODS and first is not None:
            self.dom_ref("JS_DOM_QUERY", first, qualifier=name)
        elif fn.type == "identifier" and name in ("$", "jQuery") and first is not None:
            lit = self.literal(first)
            if lit is not None and (lit.dynamic or _selector_like(lit.value)):
                self.dom_ref("JS_DOM_QUERY", first, qualifier="jquery", library="jquery")
        elif fn.type == "member_expression" and low in _CLASSLIST_OPS and recv is not None and recv.type == "member_expression" \
                and self.text(recv.child_by_field_name("property") or recv) == "classList":
            for a in (argn if low != "replace" else argn[:2]):
                self.class_ref(a, low)
        elif fn.type == "member_expression" and low in _JQ_CLASS and first is not None:
            self.class_ref(first, _JQ_CLASS[low], library="jquery")
        elif fn.type == "member_expression" and low == "setattribute" and len(argn) >= 2:
            k = self.literal(argn[0])
            if k is not None and not k.dynamic and k.value == "class":
                self.class_ref(argn[1], "setAttribute")
        elif fn.type == "identifier" and name == "require" and first is not None and n.parent is not None and n.parent.type != "variable_declarator":
            lit = self.literal(first)
            if lit is not None and not lit.dynamic and lit.value.lower().endswith(STYLE_EXT):
                self.ref("JS_STYLE_IMPORT", lit.value, first, qualifier="require", side_effect=True)
        if low in DB_CALLS and first is not None:
            self.sql_arg(first, name)
        if fn.type == "member_expression" and low in ("define",) and len(argn) >= 2:
            self.sequelize_define(n, argn)
        if fn.type == "member_expression" and low == "init" and len(argn) >= 2 and argn[1].type == "object":
            self.sequelize_init(n, fn, argn)

    def dom_ref(self, kind: str, arg: Node, **attrs) -> None:
        lit = self.literal(arg)
        if lit is None:
            self.ref(kind, clip(self.text(arg), 120), arg, dynamic=True, why="not_a_string", **attrs)
        elif lit.dynamic:
            self.ref(kind, clip("".join(lit.fragments) or self.text(arg), 120), arg, dynamic=True, why="interpolated", **attrs)
        else:
            self.ref(kind, lit.value, arg, **attrs)

    def class_ref(self, arg: Node, op: str, **attrs) -> None:
        lit = self.literal(arg)
        if lit is None or lit.dynamic:
            self.ref("JS_CLASSLIST", clip(self.text(arg), 80), arg, qualifier=op, dynamic=True, **attrs)
            return
        for tok in lit.value.split():
            self.ref("JS_CLASSLIST", tok, arg, qualifier=op, **attrs)

    def assignment(self, n: Node) -> None:
        left, right = n.child_by_field_name("left"), n.child_by_field_name("right")
        if left is None or right is None or left.type != "member_expression":
            return
        prop = left.child_by_field_name("property")
        if prop is not None and self.text(prop) == "className":
            self.class_ref(right, "className")

    # ------------------------------------------------------------------ CSS modules
    def member(self, n: Node) -> None:
        obj, prop = n.child_by_field_name("object"), n.child_by_field_name("property")
        if obj is not None and prop is not None and obj.type == "identifier" and self.text(obj) in self.style_bindings:
            b = self.text(obj)
            self.ref("JS_CSS_MODULE_CLASS", self.text(prop), prop, qualifier=b, module=self.style_bindings[b], binding=b)

    def subscript(self, n: Node) -> None:
        obj, idx = n.child_by_field_name("object"), n.child_by_field_name("index")
        if obj is not None and idx is not None and obj.type == "identifier" and self.text(obj) in self.style_bindings:
            lit = self.literal(idx)
            b = self.text(obj)
            if lit is not None and not lit.dynamic:
                self.ref("JS_CSS_MODULE_CLASS", lit.value, idx, qualifier=b, module=self.style_bindings[b], binding=b)
            else:
                self.ref("JS_CSS_MODULE_CLASS", clip(self.text(idx), 60), idx, qualifier=b, dynamic=True, module=self.style_bindings[b], binding=b)

    # ------------------------------------------------------------------ embedded SQL
    def sql_arg(self, arg: Node, caller: str) -> None:
        lit = self.literal(arg)
        if lit is None or lit.offset in self.analysed:
            return
        self.analysed.add(lit.offset)
        sym = sql_strings.analyze(self.info, self.source, lit, owner_parent=None, context=f"call:{caller}", label=caller, caller=caller)
        if sym is not None:
            owner = self.owner_at(lit.line)
            self.sql_syms.append(sym)

    def declarator(self, n: Node) -> None:
        nm, val = n.child_by_field_name("name"), n.child_by_field_name("value")
        if nm is None or val is None or nm.type != "identifier" or not SQL_NAME.search(self.text(nm)):
            return
        if val.type not in ("string", "template_string", "binary_expression"):
            return
        lit = self.literal(val)
        if lit is None or lit.offset in self.analysed:
            return
        self.analysed.add(lit.offset)
        sym = sql_strings.analyze(self.info, self.source, lit, owner_parent=None, context=f"name:{self.text(nm)}", label=self.text(nm))
        if sym is not None:
            self.sql_syms.append(sym)

    # ------------------------------------------------------------------ ORM (TypeORM decorators)
    def orm_class(self, n: Node) -> None:
        name_node = n.child_by_field_name("name")
        cname = self.text(name_node) if name_node is not None else None
        decos = [c for c in n.children if c.type == "decorator"]
        if n.parent is not None and n.parent.type in ("export_statement",):
            decos += [c for c in n.parent.children if c.type == "decorator"]
        entity = next((d for d in decos if _decorator_name(self, d) in ("Entity", "Table")), None)
        if entity is None or cname is None:
            return
        table, explicit = self._decorator_table(entity)
        sym = self.class_symbol(cname, n.start_point.row + 1)
        owner = sym.symbol_id if sym is not None else None
        orm = "sequelize-typescript" if _decorator_name(self, entity) == "Table" else "typeorm"
        self.ref("ORM_TABLE_MAPPING", table or cname, entity, qualifier=orm, owner=owner, explicit=explicit or None,
                 implicit_name=(not explicit) or None, alternatives=_alternatives(cname) if not explicit else None, orm=orm, model=cname)
        body = n.child_by_field_name("body")
        if body is None:
            return
        for member in body.children:
            if member.type not in ("public_field_definition", "field_definition", "property_signature"):
                continue
            cdeco = [c for c in member.children if c.type == "decorator"]
            col = next((d for d in cdeco if _decorator_name(self, d) in ("Column", "PrimaryColumn", "PrimaryGeneratedColumn", "CreateDateColumn", "UpdateDateColumn",
                                                                           "DeleteDateColumn", "VersionColumn", "JoinColumn")), None)
            if col is None:
                continue
            fld = member.child_by_field_name("name")
            fname = self.text(fld) if fld is not None else None
            if not fname:
                continue
            cname_explicit = self._decorator_option(col, "name") or (self._decorator_first_string(col) if _decorator_name(self, col) == "JoinColumn" else None)
            self.ref("ORM_COLUMN_MAPPING", cname_explicit or fname, col, qualifier=orm, owner=owner, field=fname, explicit=bool(cname_explicit) or None,
                     table=table or cname, table_explicit=explicit or None, orm=orm, model=cname)

    def _decorator_table(self, d: Node) -> tuple[Optional[str], bool]:
        v = self._decorator_first_string(d) or self._decorator_option(d, "name") or self._decorator_option(d, "tableName")
        return (v, True) if v else (None, False)

    def _decorator_args(self, d: Node) -> list[Node]:
        call = next((c for c in d.children if c.type == "call_expression"), None)
        args = call.child_by_field_name("arguments") if call is not None else None
        return list(args.named_children) if args is not None else []

    def _decorator_first_string(self, d: Node) -> Optional[str]:
        for a in self._decorator_args(d):
            lit = self.literal(a) if a.type in ("string", "template_string") else None
            if lit is not None and not lit.dynamic:
                return lit.value
        return None

    def _decorator_option(self, d: Node, key: str) -> Optional[str]:
        for a in self._decorator_args(d):
            if a.type != "object":
                continue
            for pair in a.children:
                if pair.type == "pair":
                    k = pair.child_by_field_name("key")
                    v = pair.child_by_field_name("value")
                    if k is not None and v is not None and self.text(k).strip("\"'") == key:
                        lit = self.literal(v)
                        if lit is not None and not lit.dynamic:
                            return lit.value
        return None

    # ------------------------------------------------------------------ Sequelize
    def sequelize_define(self, n: Node, argn: list[Node]) -> None:
        lit = self.literal(argn[0]) if argn[0].type in ("string", "template_string") else None
        if lit is None or lit.dynamic or argn[1].type != "object":
            return
        self.ref("ORM_TABLE_MAPPING", lit.value, argn[0], qualifier="sequelize", explicit=True, orm="sequelize", model=lit.value)
        self._sequelize_columns(argn[1], lit.value, "sequelize")

    def sequelize_init(self, n: Node, fn: Node, argn: list[Node]) -> None:
        opts = argn[2] if len(argn) > 2 and argn[2].type == "object" else None
        if opts is None:
            return
        table = None
        for pair in opts.children:
            if pair.type == "pair":
                k, v = pair.child_by_field_name("key"), pair.child_by_field_name("value")
                if k is not None and v is not None and self.text(k).strip("\"'") == "tableName":
                    lit = self.literal(v)
                    table = lit.value if lit is not None and not lit.dynamic else None
                    anchor = v
        if table is None:
            return
        model = self.text(fn.child_by_field_name("object") or fn)
        sym = self.class_symbol(model, n.start_point.row + 1)
        self.ref("ORM_TABLE_MAPPING", table, anchor, qualifier="sequelize", owner=sym.symbol_id if sym else None, explicit=True, orm="sequelize", model=model)
        self._sequelize_columns(argn[0], table, "sequelize", owner=sym.symbol_id if sym else None) if argn[0].type == "object" else None

    def _sequelize_columns(self, obj: Node, table: str, orm: str, owner: Optional[str] = None) -> None:
        for pair in obj.children:
            if pair.type != "pair":
                continue
            k, v = pair.child_by_field_name("key"), pair.child_by_field_name("value")
            if k is None or v is None:
                continue
            fname = self.text(k).strip("\"'")
            col = None
            if v.type == "object":
                for p2 in v.children:
                    if p2.type == "pair":
                        k2, v2 = p2.child_by_field_name("key"), p2.child_by_field_name("value")
                        if k2 is not None and v2 is not None and self.text(k2).strip("\"'") in ("field", "columnName"):
                            lit = self.literal(v2)
                            col = lit.value if lit is not None and not lit.dynamic else None
            self.ref("ORM_COLUMN_MAPPING", col or fname, k, qualifier=orm, owner=owner, field=fname, explicit=bool(col) or None, table=table, table_explicit=True,
                     orm=orm, model=table)

    def _module_classes_in(self, node: Node) -> list[dict]:
        """`styles.box`, `styles["box-1"]` inside a className expression: the CSS-module classes the element uses."""
        out: list[dict] = []
        stack = [node]
        while stack:
            n = stack.pop()
            if n.type == "member_expression":
                obj, prop = n.child_by_field_name("object"), n.child_by_field_name("property")
                if obj is not None and prop is not None and obj.type == "identifier" and self.text(obj) in self.style_bindings:
                    out.append({"module": self.style_bindings[self.text(obj)], "name": self.text(prop)})
                    continue
            elif n.type == "subscript_expression":
                obj, idx = n.child_by_field_name("object"), n.child_by_field_name("index")
                if obj is not None and idx is not None and obj.type == "identifier" and self.text(obj) in self.style_bindings:
                    lit = self.literal(idx)
                    if lit is not None and not lit.dynamic:
                        out.append({"module": self.style_bindings[self.text(obj)], "name": lit.value})
                        continue
            stack.extend(n.children)
        return out

    # ------------------------------------------------------------------ JSX
    def jsx(self, n: Node, parent: Optional[SymbolInfo], depth: int) -> Optional[SymbolInfo]:
        opening = n if n.type == "jsx_self_closing_element" else next((c for c in n.children if c.type == "jsx_opening_element"), None)
        if opening is None:
            for c in n.children:
                self.walk(c, parent, depth + 1)
            return parent
        name_node = next((c for c in opening.children if c.type in ("identifier", "member_expression", "nested_identifier", "jsx_namespace_name")), None)
        tag = self.text(name_node) if name_node is not None else ""
        attrs, id_, classes, dyn_class, dyn_id, module_classes = self.jsx_attributes(opening)
        sym: Optional[SymbolInfo] = None
        is_dom = bool(tag) and tag[0].islower() and "." not in tag
        if is_dom and self.jsx_count < JSX_LIMIT:
            self.jsx_count += 1
            line, col = self.pos(n)
            base = parent.qualified_name if parent is not None else "jsx:"
            qn = f"{base}/{tag}@{line}:{col}"
            label = tag + (f"#{id_}" if id_ else "") + "".join(f".{c}" for c in classes[:4])
            sym = SymbolInfo(name=clip(label, 255), symbol_type="JSX_ELEMENT", start_line=line, end_line=n.end_point.row + 1, qualified_name=qn,
                             parent_name=parent.qualified_name if parent is not None else None, symbol_id=f"{self.rel}::{qn}",
                             attributes={k: v for k, v in dict(tag=tag, id=id_, classes=classes, attrs=attrs, column=col, end_column=n.end_point.column,
                                                              dynamic_class=dyn_class or None, dynamic_id=dyn_id or None, module_classes=module_classes or None,
                                                              jsx=True).items()
                                         if v not in (None, [], {}, "", False)})
            (parent.children if parent is not None else self.top_jsx).append(sym)
        elif is_dom:
            self.info.attributes["jsx_truncated"] = True
        nxt = sym if sym is not None else parent
        for c in n.children:
            if c is opening:
                for a in opening.children:
                    if a.type == "jsx_attribute":
                        for ch in a.children:
                            self.walk(ch, nxt, depth + 1)
                continue
            self.walk(c, nxt, depth + 1)
        return parent

    def jsx_attributes(self, opening: Node) -> tuple[dict, Optional[str], list[str], bool, bool, list]:
        attrs: dict[str, str] = {}
        module_classes: list[dict] = []
        id_ = None
        classes: list[str] = []
        dyn_class = dyn_id = False
        for a in opening.children:
            if a.type != "jsx_attribute":
                continue
            nm = next((c for c in a.children if c.type in ("property_identifier", "jsx_namespace_name")), None)
            if nm is None:
                continue
            name = self.text(nm)
            val = next((c for c in a.children if c.type in ("string", "jsx_expression")), None)
            static: Optional[str] = None
            if val is not None:
                node = val
                if val.type == "jsx_expression":
                    inner = val.named_children[0] if val.named_children else None
                    node = inner if inner is not None and inner.type in ("string", "template_string") else None
                lit = self.literal(node) if node is not None else None
                if lit is not None and not lit.dynamic:
                    static = lit.value
            elif a.child_count == 1:
                static = ""
            if name in ("className", "class"):
                if static is not None:
                    classes.extend(x for x in static.split() if x not in classes)
                else:
                    dyn_class = True
                    module_classes.extend(self._module_classes_in(val))
            elif name == "id":
                if static is not None:
                    id_ = static
                else:
                    dyn_id = True
            elif static is not None and len(attrs) < 40 and not name.startswith("on"):
                attrs[name.lower() if name not in ("htmlFor",) else "for"] = clip(static, 200)
        if id_:
            attrs["id"] = id_
        if classes:
            attrs["class"] = " ".join(classes)
        return attrs, id_, classes, dyn_class, dyn_id, module_classes


def _module_classes_placeholder() -> None:           # (kept for readability of the file layout)
    return None


def _unescape(raw: str) -> str:
    if raw.startswith("\\") and len(raw) == 2:
        return _ESCAPES.get(raw[1], raw[1])
    return raw


def _selector_like(v: str) -> bool:
    v = v.strip()
    return bool(v) and (v[0] in "#.[:*" or v.replace("-", "").replace("_", "").replace(" ", "").replace(">", "").isalnum() and len(v) < 40)


def _decorator_name(f: JsFacts, d: Node) -> str:
    call = next((c for c in d.children if c.type == "call_expression"), None)
    node = call.child_by_field_name("function") if call is not None else next((c for c in d.children if c.type == "identifier"), None)
    return f.text(node) if node is not None else ""


def _alternatives(cls: str) -> list[str]:
    snake = "".join(("_" + c.lower() if c.isupper() and i else c.lower()) for i, c in enumerate(cls))
    return [x for x in dict.fromkeys([cls, snake, snake + "s", cls.lower()]) if x]


def extract(info: FileInfo, source: str) -> None:
    """Add this file's cross-language facts to `info` (called by the parser manager after the language's own extractor)."""
    try:
        JsFacts(info, source).run(kind_for(info.relative_path or info.file_path))
    except Exception as exc:                                       # noqa: BLE001 - never break the file's own extraction
        info.attributes["crosslang_error"] = f"{type(exc).__name__}: {exc}"[:200]
