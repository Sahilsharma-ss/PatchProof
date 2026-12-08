"""Positions, identifier helpers and the entity/reference builders shared by the SQL extraction modules."""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlglot import exp

from app.services.parser.extractors.web_common import clip
from app.services.parser.models.parser_models import FileInfo, ReferenceInfo, SymbolInfo

from .dialects import DialectChoice
from .splitter import Statement


def meta_range(node: exp.Expression | None) -> Optional[tuple[int, int]]:
    """(start, end exclusive) character offsets of an identifier within its statement text, from sqlglot's token metadata."""
    if node is None:
        return None
    m = node.meta if isinstance(node, exp.Expression) else None
    if not m and isinstance(node, exp.Expression) and node.this is not None and isinstance(node.this, exp.Expression):
        m = node.this.meta
    if m and "start" in m and "end" in m:
        return m["start"], m["end"] + 1
    return None


def ident_of(node: Any) -> tuple[Optional[str], bool]:
    """(text, quoted) of an Identifier, or of the identifier a Column/Table/Var/Literal wraps."""
    if node is None:
        return None, False
    if isinstance(node, exp.Identifier):
        return node.name, bool(node.args.get("quoted"))
    if isinstance(node, (exp.Column, exp.Table)):
        return ident_of(node.args.get("this"))
    if isinstance(node, (exp.Var, exp.Literal)):
        return node.name, False
    if isinstance(node, str):
        return node, False
    return None, False


def qname(t: exp.Expression | None) -> dict:
    """The parts of a table-like name as written: {"name", "quoted", "schema", "schema_quoted", "database"}."""
    if t is None:
        return {}
    name, quoted = ident_of(t.args.get("this"))
    schema, squoted = ident_of(t.args.get("db"))
    database, _ = ident_of(t.args.get("catalog"))
    out = {"name": name, "quoted": quoted or None, "schema": schema, "schema_quoted": squoted or None, "database": database}
    return {k: v for k, v in out.items() if v not in (None, False)}


@dataclass
class Entity:
    sym: SymbolInfo
    stmt: Optional[Statement] = None


class Ctx:
    """One file's extraction state."""

    def __init__(self, source: str, rel: str, info: FileInfo, dialect: DialectChoice):
        self.source, self.rel, self.info, self.dialect = source, rel, info, dialect
        self.d = dialect.dialect
        self.sg = dialect.sqlglot
        self.starts = [0]
        for i, ch in enumerate(source):
            if ch == "\n":
                self.starts.append(i + 1)
        self.top: list[SymbolInfo] = []
        self.counter = 0
        self.dml_budget = 5000
        # Embedded SQL (a query inside Python / JavaScript / Java): references get the kinds of the cross-language resolver, a kind mapped to None is not
        # emitted, and a string whose source differs from its value (escapes) reports one position for all of its references.
        self.kind_map: dict[str, Optional[str]] = {}
        self.fixed_pos: Optional[tuple[int, int]] = None

    # ------------------------------------------------------------------ positions
    def pos(self, offset: int) -> tuple[int, int]:
        line = bisect.bisect_right(self.starts, offset) - 1
        return line + 1, len(self.source[self.starts[line]:offset].encode("utf-8", errors="replace"))

    def abs_range(self, st: Statement, rng: Optional[tuple[int, int]]) -> tuple[int, int]:
        if rng is None:
            return st.start, st.start
        return st.start + rng[0], st.start + rng[1]

    # ------------------------------------------------------------------ entities
    def entity(self, stype: str, name: str, st: Statement, parent: Optional[SymbolInfo], label: str, attrs: dict, *,
               start: Optional[int] = None, end: Optional[int] = None, tags: Optional[list] = None,
               signature: Optional[str] = None) -> SymbolInfo:
        s0 = st.start if start is None else start
        e0 = st.end if end is None else end
        sl, sc = self.pos(s0)
        el, ec = self.pos(max(s0, e0))
        base = parent.qualified_name if parent is not None else ""
        qn = f"{base}/{label}@{sl}:{sc}"
        sym = SymbolInfo(name=clip(name or label, 255), symbol_type=stype, start_line=sl, end_line=el, qualified_name=qn,
                         parent_name=parent.qualified_name if parent is not None else None, symbol_id=f"{self.rel}::{qn}",
                         tags=tags or [], signature=signature,
                         attributes={k: v for k, v in dict(attrs, column=sc, end_column=ec).items() if v not in (None, [], {}, "")})
        if parent is None:
            sym.attributes["stmt_index"] = st.index
            self.top.append(sym)
        else:
            parent.children.append(sym)
        return sym

    # ------------------------------------------------------------------ references
    def ref(self, kind: str, name: str, st: Statement, node: Any, owner: Optional[SymbolInfo], *, qualifier: Optional[str] = None,
            dynamic: bool = False, offset: Optional[int] = None, **attributes: Any) -> None:
        if not name and not dynamic:
            return
        if kind in self.kind_map:
            kind = self.kind_map[kind]
            if kind is None:
                return
        rng = meta_range(node)
        off = st.start if (rng is None and offset is None) else (offset if offset is not None else st.start + rng[0])
        line, col = self.fixed_pos if self.fixed_pos is not None else self.pos(off)
        self.info.references.append(ReferenceInfo(
            kind=kind, name=name, start_line=line, end_line=line, column=col, owner=owner.symbol_id if owner is not None else None,
            qualifier=qualifier, dynamic=dynamic, attributes={k: v for k, v in attributes.items() if v not in (None, [], {}, "")}))

    def table_ref(self, st: Statement, t: exp.Expression, owner: Optional[SymbolInfo], role: str, **extra) -> dict:
        parts = qname(t)
        if parts.get("name"):
            self.ref("SQL_TABLE_REF", parts["name"], st, t.args.get("this"), owner, qualifier=role,
                     schema=parts.get("schema"), database=parts.get("database"), quoted=parts.get("quoted"),
                     schema_quoted=parts.get("schema_quoted"), alias=(t.alias or None), **extra)
        return parts
