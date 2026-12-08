"""
Cross-language facts of Python source (ast, second pass after the Python extractor): embedded SQL and explicit ORM mappings. See sql_strings.py for what counts
as a SQL string (database-call arguments, SQL-named variables, `text("...")`), and docs/17 section 8 for the contract.

ORM (explicit evidence only):
  SQLAlchemy declarative  `__tablename__ = "t"` in a class; `x = Column("col", ...)` / `Column(String, name="col")` / `mapped_column(...)` (an undeclared column name is the
                          attribute name: marked implicit)
  SQLAlchemy Core         `Table("t", metadata, Column("c", ...), ...)`
  Django                  `class Meta: db_table = "t"`; `models.XField(db_column="c")` and plain field assignments of that model
  Peewee                  `class Meta: table_name = "t"`
A table whose name comes from convention alone (Django's `app_model`) is NOT mapped: there is no explicit evidence in the source.
"""
from __future__ import annotations

import ast
import io
import re
import tokenize
from typing import Optional

from app.services.parser.extractors.web_common import clip
from app.services.parser.models.parser_models import FileInfo, ReferenceInfo, SymbolInfo

from . import sql_strings
from .sql_strings import DB_CALLS, SQL_NAME, Literal

_FORMAT_TABLE = re.compile(r"\b(from|join|into|update|table)\s+(%s|\{\w*\})", re.I)
_FIELD_CALLS = {"Column", "mapped_column"}


class PyFacts:
    def __init__(self, info: FileInfo, source: str):
        self.info, self.source = info, source
        self.lines = source.split("\n")
        self.starts = [0]
        for i, ch in enumerate(source):
            if ch == "\n":
                self.starts.append(i + 1)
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
            if a <= line <= b and s.symbol_type in ("FUNCTION", "METHOD", "CLASS"):
                if best is None or (b - a) < (best[1] - best[0]):
                    best = (a, b, s)
        return best[2].symbol_id if best else None

    def class_symbol(self, name: str, line: int) -> Optional[SymbolInfo]:
        for a, b, s in self.spans:
            if s.symbol_type == "CLASS" and s.name == name and a <= line <= b:
                return s
        return None

    def char(self, line: int, byte_col: int) -> int:
        text = self.lines[line - 1] if 0 < line <= len(self.lines) else ""
        return self.starts[line - 1] + len(text.encode("utf-8")[:byte_col].decode("utf-8", errors="replace"))

    def ref(self, kind: str, name: str, node: ast.AST, *, qualifier: Optional[str] = None, dynamic: bool = False, owner: Optional[str] = None, **attrs) -> None:
        line = getattr(node, "lineno", 0)
        self.info.references.append(ReferenceInfo(
            kind=kind, name=name, start_line=line, end_line=getattr(node, "end_lineno", line) or line, column=getattr(node, "col_offset", 0),
            owner=owner if owner is not None else self.owner_at(line), qualifier=qualifier, dynamic=dynamic,
            attributes={k: v for k, v in attrs.items() if v not in (None, [], {}, "")}))

    # ------------------------------------------------------------------ string values
    def literal(self, node: ast.AST, depth: int = 0) -> Optional[Literal]:
        line, col = getattr(node, "lineno", 0), getattr(node, "col_offset", 0)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            seg = ast.get_source_segment(self.source, node) or ""
            start, exact = self._value_start(seg, node, line, col)
            return Literal(node.value, start, exact, line=line, col=col)
        if isinstance(node, ast.JoinedStr):
            frags = tuple(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
            if any(isinstance(v, ast.FormattedValue) for v in node.values):
                return Literal("".join(frags), self.char(line, col), False, True, frags, line, col)
            return Literal("".join(frags), self.char(line, col), False, line=line, col=col)
        if isinstance(node, ast.BinOp) and depth < 8:
            if isinstance(node.op, ast.Add):
                parts = [self.literal(node.left, depth + 1), self.literal(node.right, depth + 1)]
                frags: list[str] = []
                dyn = False
                for p in parts:
                    if p is None:
                        dyn = True
                    else:
                        frags += list(p.fragments) if p.dynamic else [p.value]
                        dyn = dyn or p.dynamic
                if frags:
                    return Literal("".join(frags), self.char(line, col), False, dyn, tuple(frags) if dyn else (), line, col)
                return None
            if isinstance(node.op, ast.Mod):
                left = self.literal(node.left, depth + 1)
                if left is not None and not left.dynamic:
                    if _FORMAT_TABLE.search(left.value):
                        return Literal(left.value, left.offset, False, True, tuple(_FORMAT_TABLE.split(left.value)[::3]), line, col)
                    return Literal(left.value, left.offset, False, False, (), line, col)
            return None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format" and depth < 6:
            base = self.literal(node.func.value, depth + 1)
            if base is not None and not base.dynamic:
                frags = tuple(f for f in re.split(r"\{[^}]*\}", base.value) if f)
                return Literal(base.value, base.offset, False, True, frags, line, col)
            return None
        if isinstance(node, ast.Name) and depth == 0 and node.id in self.consts:
            c = self.consts[node.id]
            return Literal(c.value, c.offset, c.exact, c.dynamic, c.fragments, c.line, c.col)
        return None

    def _value_start(self, seg: str, node: ast.Constant, line: int, col: int) -> tuple[int, bool]:
        """(character offset of the value in the file, whether the source text of the value IS the value)."""
        try:
            toks = [t for t in tokenize.generate_tokens(io.StringIO(seg).readline) if t.type not in (tokenize.NEWLINE, tokenize.NL, tokenize.ENDMARKER, tokenize.COMMENT)]
        except (tokenize.TokenError, IndentationError, SyntaxError):
            return self.char(line, col), False
        if len(toks) != 1 or toks[0].type != tokenize.STRING:
            return self.char(line, col), False
        raw = toks[0].string
        i = 0
        while i < len(raw) and raw[i] not in "\"'":
            i += 1
        prefix = raw[:i].lower()
        q = 3 if raw[i:i + 3] in ('"""', "'''") else 1
        body = raw[i + q: len(raw) - q]
        exact = ("\\" not in body) or "r" in prefix
        return self.char(line, col) + i + q, exact and body == node.value

    # ------------------------------------------------------------------ driver
    def run(self, tree: ast.AST) -> None:
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                lit = self.literal(n.value) if isinstance(n.value, (ast.Constant, ast.JoinedStr, ast.BinOp)) else None
                name = n.targets[0].id
                if lit is not None and not lit.dynamic and name not in self.consts:
                    self.consts[name] = lit
        for n in ast.walk(tree):
            if isinstance(n, ast.Call):
                self.call(n)
            elif isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and SQL_NAME.search(n.targets[0].id) \
                    and isinstance(n.value, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                self.name_context(n.targets[0].id, n.value)
            elif isinstance(n, ast.ClassDef):
                self.orm_class(n)
        self.info.symbols.extend(self.sql_syms)

    def name_context(self, name: str, value: ast.AST) -> None:
        lit = self.literal(value)
        if lit is None or lit.offset in self.analysed:
            return
        self.analysed.add(lit.offset)
        sym = sql_strings.analyze(self.info, self.source, lit, owner_parent=None, context=f"name:{name}", label=name)
        if sym is not None:
            self.sql_syms.append(sym)

    def call(self, n: ast.Call) -> None:
        f = n.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
        if name is None:
            return
        if name.lower() in DB_CALLS and n.args:
            lit = self.literal(n.args[0])
            if lit is not None and lit.offset not in self.analysed:
                self.analysed.add(lit.offset)
                sym = sql_strings.analyze(self.info, self.source, lit, owner_parent=None, context=f"call:{name}", label=name, caller=name)
                if sym is not None:
                    self.sql_syms.append(sym)
        if name == "Table" and len(n.args) >= 2:                         # SQLAlchemy Core
            t = self.literal(n.args[0])
            if t is not None and not t.dynamic:
                self.ref("ORM_TABLE_MAPPING", t.value, n.args[0], qualifier="sqlalchemy_core", explicit=True, orm="sqlalchemy_core", model=t.value)
                for a in n.args[2:]:
                    if isinstance(a, ast.Call) and isinstance(a.func, (ast.Name, ast.Attribute)) and (a.func.id if isinstance(a.func, ast.Name) else a.func.attr) == "Column" and a.args:
                        c = self.literal(a.args[0])
                        if c is not None and not c.dynamic:
                            self.ref("ORM_COLUMN_MAPPING", c.value, a.args[0], qualifier="sqlalchemy_core", field=c.value, explicit=True, table=t.value,
                                     table_explicit=True, orm="sqlalchemy_core", model=t.value)

    # ------------------------------------------------------------------ ORM
    def orm_class(self, c: ast.ClassDef) -> None:
        table: Optional[str] = None
        orm = None
        anchor: Optional[ast.AST] = None
        for b in c.body:
            if isinstance(b, ast.Assign) and len(b.targets) == 1 and isinstance(b.targets[0], ast.Name) and b.targets[0].id == "__tablename__":
                lit = self.literal(b.value)
                if lit is not None and not lit.dynamic:
                    table, orm, anchor = lit.value, "sqlalchemy", b.value
            elif isinstance(b, ast.ClassDef) and b.name == "Meta":
                for m in b.body:
                    if isinstance(m, ast.Assign) and len(m.targets) == 1 and isinstance(m.targets[0], ast.Name) and m.targets[0].id in ("db_table", "table_name"):
                        lit = self.literal(m.value)
                        if lit is not None and not lit.dynamic:
                            table, orm, anchor = lit.value, ("django" if m.targets[0].id == "db_table" else "peewee"), m.value
        if table is None or anchor is None:
            return
        sym = self.class_symbol(c.name, c.lineno)
        owner = sym.symbol_id if sym is not None else None
        self.ref("ORM_TABLE_MAPPING", table, anchor, qualifier=orm, owner=owner, explicit=True, orm=orm, model=c.name)
        for b in c.body:
            target = value = None
            if isinstance(b, ast.Assign) and len(b.targets) == 1 and isinstance(b.targets[0], ast.Name):
                target, value = b.targets[0].id, b.value
            elif isinstance(b, ast.AnnAssign) and isinstance(b.target, ast.Name):
                target, value = b.target.id, b.value
            if target is None or not isinstance(value, ast.Call) or target.startswith("__"):
                continue
            fn = value.func.attr if isinstance(value.func, ast.Attribute) else value.func.id if isinstance(value.func, ast.Name) else ""
            is_field = fn in _FIELD_CALLS or fn.endswith("Field") or fn in ("ForeignKey", "OneToOneField", "ManyToManyField")
            if not is_field or fn == "ManyToManyField":
                continue
            col = None
            for kw in value.keywords:
                if kw.arg in ("name", "db_column", "column_name"):
                    lit = self.literal(kw.value)
                    col = lit.value if lit is not None and not lit.dynamic else None
            if col is None and fn in _FIELD_CALLS and value.args:
                lit = self.literal(value.args[0])
                col = lit.value if lit is not None and not lit.dynamic else None
            self.ref("ORM_COLUMN_MAPPING", col or target, value, qualifier=orm, owner=owner, field=target, explicit=bool(col) or None, table=table,
                     table_explicit=True, orm=orm, model=c.name)


def extract(info: FileInfo, source: str) -> None:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return
    try:
        PyFacts(info, source).run(tree)
    except Exception as exc:                                       # noqa: BLE001 - never break the file's own extraction
        info.attributes["crosslang_error"] = f"{type(exc).__name__}: {exc}"[:200]
