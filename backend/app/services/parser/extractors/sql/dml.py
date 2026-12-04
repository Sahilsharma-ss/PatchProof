"""
Queries and data-modification statements: scope analysis and bound references.

For every SELECT / INSERT / UPDATE / DELETE / MERGE the extractor reports, as references owned by the statement (or by the view, function, trigger or
policy that contains it):

  SQL_TABLE_REF     each BASE table named (qualifier = role: from, join, subquery_from, insert, update, delete, merge_target, merge_using, truncate ...)
  SQL_COLUMN_REF    each column of a base table, BOUND to the table it belongs to whenever the syntax decides it:
                      `a.id`  -> the source called `a` in the innermost scope that has one (alias or table name), outer scopes next
                      `id`    -> the only base table in scope (bound = sole_table), or, when several sources are in scope, the list of candidate
                                 tables (the resolver decides from the schema); a column of a CTE or derived table is NOT reported (it is not a
                                 table column) and neither is a select alias used in ORDER BY / GROUP BY / HAVING
  SQL_FUNCTION_REF  each call of a function the parser library does not know (possibly user-defined)

CTE names shadow tables of the same name; subqueries see the sources of their enclosing queries. Scopes are the syntactic ones of the standard; no
schema knowledge is used here (that is resolution). Dynamic SQL (EXECUTE 'text', string concatenation) is never parsed: it is recorded as a dynamic
reference.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from sqlglot import exp

from app.services.parser.extractors.web_common import clip
from app.services.parser.models.parser_models import SymbolInfo

from .builder import Ctx, ident_of, meta_range, qname
from .dialects import fold
from .splitter import Statement

_CLAUSES = ((exp.Where, "where"), (exp.Join, "join_on"), (exp.Group, "group_by"), (exp.Having, "having"), (exp.Order, "order_by"),
            (exp.Qualify, "qualify"), (exp.Window, "window"), (exp.Limit, "limit"))
_ALIAS_CLAUSES = (exp.Group, exp.Having, exp.Order, exp.Qualify)
_PSEUDO_TABLES = {"excluded", "new", "old", "inserted", "deleted"}
_SETOPS = tuple(c for c in (getattr(exp, n, None) for n in ("SetOperation", "Union", "Intersect", "Except")) if c is not None)


@dataclass
class Source:
    alias: str
    kind: str                                    # table | derived | function
    parts: dict = field(default_factory=dict)    # table: qname parts


class Scope:
    def __init__(self, parent: "Optional[Scope]" = None):
        self.parent = parent
        self.sources: dict[str, Source] = {}
        self.ctes: dict[str, bool] = {}
        self.select_aliases: set[str] = set()

    def find(self, key: str) -> Optional[Source]:
        s: Optional[Scope] = self
        while s is not None:
            if key in s.sources:
                return s.sources[key]
            s = s.parent
        return None

    def has_cte(self, key: str) -> bool:
        s: Optional[Scope] = self
        while s is not None:
            if key in s.ctes:
                return True
            s = s.parent
        return False


def _from(node: exp.Expression):
    return node.args.get("from_") or node.args.get("from")


class Analyzer:
    """Analyses one statement (or one embedded expression) and emits its references."""

    def __init__(self, x: Ctx, st: Statement, owner: Optional[SymbolInfo], *, offset: int = 0, specials: Optional[dict] = None,
                 body: bool = False):
        self.x, self.st, self.owner = x, st, owner
        self.offset = offset                      # added to every character offset: the expression is a sub-text of the statement
        self.specials = specials or {}            # pseudo-table name (NEW/OLD) -> table parts, for trigger bodies
        self.body = body
        self.tables: list[dict] = []
        self.joins: list[dict] = []
        self.ctes: list[str] = []
        self.subqueries = 0
        self.aliases: dict[str, str] = {}
        self.columns = 0
        self.uses_new_old = False
        self.ignore: set[str] = set()              # variables and parameters of a routine body: not columns

    # ------------------------------------------------------------------ emitting
    def f(self, name: str, quoted: bool = False) -> str:
        return fold(name, quoted, self.x.d)

    def at(self, node) -> Optional[int]:
        r = meta_range(node)
        return None if r is None else self.st.start + self.offset + r[0]

    def table_ref(self, t: exp.Table, role: str, **extra) -> dict:
        parts = qname(t)
        if parts.get("name"):
            off = self.at(t.args.get("this"))
            self.x.ref("SQL_TABLE_REF", parts["name"], self.st, t.args.get("this"), self.owner, qualifier=role, offset=off,
                       schema=parts.get("schema"), database=parts.get("database"), quoted=parts.get("quoted"),
                       schema_quoted=parts.get("schema_quoted"), alias=(t.alias or None), **extra)
            self.tables.append({"name": parts["name"], **{k: parts[k] for k in ("schema", "database") if k in parts}, "role": role})
            if t.alias:
                self.aliases[t.alias] = parts["name"]
        return parts

    # ------------------------------------------------------------------ queries
    def query(self, node: exp.Expression, parent: Optional[Scope] = None, role: str = "from") -> None:
        if isinstance(node, exp.Subquery):
            self.query(node.this, parent, role)
        elif isinstance(node, _SETOPS):
            self.query(node.this, parent, role)
            self.query(node.expression, parent, role)
        elif isinstance(node, exp.Select):
            self.select(node, parent, role)
        elif isinstance(node, exp.Values):
            return
        else:
            self.walk_columns(node, parent or Scope())

    def select(self, sel: exp.Select, parent: Optional[Scope], role: str) -> Scope:
        scope = Scope(parent)
        with_ = sel.args.get("with_") or sel.args.get("with")
        if with_ is not None:
            for cte in with_.expressions:
                name = cte.alias
                if name:
                    scope.ctes[self.f(name, bool(cte.args.get("alias") and getattr(cte.args["alias"].this, "quoted", False)))] = True
                    self.ctes.append(name)
                    self.query(cte.this, scope, "cte")
        scope.select_aliases = {self.f(e.alias) for e in sel.expressions if e.alias}
        frm = _from(sel)
        done: set[int] = set()
        if frm is not None:
            self.add_source(frm.this, scope, "from", done)
        for j in sel.args.get("joins") or ():
            kind = " ".join(filter(None, [j.args.get("side"), j.args.get("kind")])).lower() or "inner"
            self.add_source(j.this, scope, "join", done, join_type=kind)
        self.collect_laterals(sel, scope, done)
        self.walk_columns(sel, scope, root=sel, skip=done)
        return scope

    def collect_laterals(self, sel: exp.Select, scope: Scope, done: set[int]) -> None:
        for lat in sel.args.get("laterals") or ():
            if isinstance(lat, exp.Lateral) and isinstance(lat.this, (exp.Subquery, exp.Select)):
                self.subqueries += 1
                self.query(lat.this, scope, "subquery_from")
                done.add(id(lat))

    def add_source(self, node: Optional[exp.Expression], scope: Scope, role: str, done: set[int], join_type: Optional[str] = None) -> None:
        if node is None:
            return
        done.add(id(node))
        if isinstance(node, exp.Table):
            this = node.args.get("this")
            if not isinstance(this, exp.Identifier):                   # a table function: generate_series(...), unnest(...)
                alias = node.alias or "<function>"
                scope.sources[self.f(alias)] = Source(alias, "function")
                self.walk_columns(node, scope)
                return
            parts = qname(node)
            key = self.f(node.alias or parts["name"], bool(node.alias is None and parts.get("quoted")))
            if not parts.get("schema") and not parts.get("database") and scope.has_cte(self.f(parts["name"], bool(parts.get("quoted")))):
                scope.sources[key] = Source(node.alias or parts["name"], "derived")
                return
            real_role = ("join" if role == "join" else "from") if scope.parent is None else (
                "subquery_join" if role == "join" else "subquery_from")
            self.table_ref(node, real_role, **({"join_type": join_type} if join_type else {}))
            scope.sources[key] = Source(node.alias or parts["name"], "table", parts)
            if role == "join":
                self.joins.append({k: v for k, v in {"type": join_type, "table": parts["name"], "alias": node.alias or None}.items() if v})
        elif isinstance(node, (exp.Subquery, exp.Select)):
            self.subqueries += 1
            alias = node.alias if isinstance(node, exp.Subquery) else None
            self.query(node, scope, "subquery_from")
            scope.sources[self.f(alias or "<subquery>")] = Source(alias or "<subquery>", "derived")
        elif isinstance(node, exp.Lateral) or isinstance(node, exp.Unnest) or isinstance(node, exp.Values):
            alias = node.alias if hasattr(node, "alias") and node.alias else "<derived>"
            inner = node.this if isinstance(node, exp.Lateral) else None
            if isinstance(inner, (exp.Subquery, exp.Select)):
                self.subqueries += 1
                self.query(inner, scope, "subquery_from")
            scope.sources[self.f(alias)] = Source(alias, "derived")
        else:
            scope.sources[self.f(getattr(node, "alias", "") or "<source>")] = Source("<source>", "function")

    # ------------------------------------------------------------------ columns
    def walk_columns(self, node: exp.Expression, scope: Scope, root: Optional[exp.Expression] = None, skip: Optional[set] = None,
                     role: Optional[str] = None) -> None:
        if not isinstance(node, exp.Expression):
            return
        skip = skip or set()
        root = root if root is not None else node
        stack = [node]
        while stack:
            n = stack.pop()
            if n is not root and (id(n) in skip):
                continue
            if n is not root and isinstance(n, (exp.Select, exp.Subquery) + _SETOPS) and not isinstance(n, exp.Table):
                self.subqueries += 1
                self.query(n, scope, "subquery")
                continue
            if isinstance(n, exp.Column):
                self.column(n, scope, root, role=role)
                continue
            if isinstance(n, exp.Anonymous):
                self.function(n)
            elif isinstance(n, exp.Dot) and isinstance(n.this, exp.Identifier):
                pass
            for ch in n.iter_expressions():
                if n is root and ch is (root.args.get("with_") or root.args.get("with")) and ch is not None:
                    continue                                         # CTE bodies were analysed with their own scope
                if isinstance(ch, (exp.From,)) and n is root:
                    continue
                if n is root and (ch is _from(root) or (isinstance(ch, exp.Join))):
                    # the tables of FROM/JOIN were added as sources; their ON conditions are walked for columns
                    if isinstance(ch, exp.Join):
                        stack.extend(c for c in ch.iter_expressions() if c is not ch.this)
                    continue
                if isinstance(ch, exp.Lateral) and n is root:
                    continue
                stack.append(ch)

    def function(self, n: exp.Anonymous) -> None:
        name = n.name if isinstance(n.this, str) else None
        if not name:
            return
        off = self.token_offset(name)
        self.x.ref("SQL_FUNCTION_REF", name, self.st, None, self.owner, qualifier="call", offset=off, args=len(n.expressions) or None)

    def token_offset(self, name: str) -> Optional[int]:
        low = name.lower()
        for i, t in enumerate(self.st.tokens):
            if t.text.lower() == low and i + 1 < len(self.st.tokens) and self.st.tokens[i + 1].text == "(":
                if t.start >= self.st.start + self.offset:
                    return t.start
        return None

    def clause_of(self, col: exp.Column, root: exp.Expression) -> str:
        p = col.parent
        while p is not None and p is not root:
            for cls, name in _CLAUSES:
                if isinstance(p, cls):
                    return name
            p = p.parent
        return "select"

    def column(self, col: exp.Column, scope: Scope, root: exp.Expression, role: Optional[str] = None) -> None:
        name, quoted = ident_of(col.args.get("this"))
        if not name or isinstance(col.this, exp.Star):
            return
        qualifier, qquoted = ident_of(col.args.get("table"))
        schema, _ = ident_of(col.args.get("db"))
        if qualifier is None and self.ignore and self.f(name, quoted) in self.ignore:
            return
        clause = role or self.clause_of(col, root)
        if qualifier is None and not quoted and self.f(name) in scope.select_aliases:
            p = col.parent
            while p is not None and p is not root:
                if isinstance(p, _ALIAS_CLAUSES):
                    return                                   # an alias of the select list, not a column of a table
                p = p.parent
        off = self.at(col.args.get("this"))
        extra: dict[str, Any] = {}
        if qualifier is not None:
            key = self.f(qualifier, qquoted)
            if key in self.specials and self.specials[key] is None:
                self.uses_new_old = True
                return                                       # NEW / OLD of a trigger function: the table is not known here
            if key in self.specials:
                tparts = self.specials[key]
                extra = dict(table=tparts.get("name"), schema=tparts.get("schema"), bound="pseudo_table", via=qualifier)
            else:
                src = scope.find(key)
                if src is None:
                    extra = dict(table=qualifier, schema=schema, bound="unknown_qualifier", via=qualifier)
                elif src.kind != "table":
                    return                                   # column of a derived relation or a table function
                else:
                    extra = dict(table=src.parts.get("name"), schema=src.parts.get("schema"), database=src.parts.get("database"),
                                 table_quoted=src.parts.get("quoted"), schema_quoted=src.parts.get("schema_quoted"),
                                 bound="alias" if src.alias != src.parts.get("name") else "table", via=qualifier)
        else:
            bases = self.visible_bases(scope)
            derived = self.has_derived(scope)
            if len(bases) == 1 and not derived:
                p = bases[0].parts
                extra = dict(table=p.get("name"), schema=p.get("schema"), database=p.get("database"), table_quoted=p.get("quoted"),
                             schema_quoted=p.get("schema_quoted"), bound="sole_table")
            elif not bases:
                return
            else:
                extra = dict(candidates=[{k: v for k, v in b.parts.items() if k in ("name", "schema", "database", "quoted", "schema_quoted")} for b in bases][:8],
                             bound="candidates", derived_sources=derived or None)
        self.columns += 1
        self.x.ref("SQL_COLUMN_REF", name, self.st, col.args.get("this"), self.owner, qualifier=clause, offset=off,
                   quoted=quoted or None, **extra)

    @staticmethod
    def visible_bases(scope: Scope) -> list[Source]:
        s: Optional[Scope] = scope
        while s is not None:
            bases = [v for v in s.sources.values() if v.kind == "table"]
            if bases or s.sources:
                return bases
            s = s.parent
        return []

    @staticmethod
    def has_derived(scope: Scope) -> int:
        s: Optional[Scope] = scope
        while s is not None:
            if s.sources:
                return sum(1 for v in s.sources.values() if v.kind != "table")
            s = s.parent
        return 0

    # ------------------------------------------------------------------ statements
    def statement(self, e: exp.Expression) -> str:
        """Analyse a DML/query statement; returns its kind."""
        if isinstance(e, (exp.Select, exp.Union, exp.Subquery)):
            self.query(e)
            return "select"
        if isinstance(e, exp.Insert):
            self.insert(e)
            return "insert"
        if isinstance(e, exp.Update):
            self.update(e)
            return "update"
        if isinstance(e, exp.Delete):
            self.delete(e)
            return "delete"
        if isinstance(e, exp.Merge):
            self.merge(e)
            return "merge"
        if isinstance(e, exp.TruncateTable):
            for t in e.expressions:
                if isinstance(t, exp.Table):
                    self.table_ref(t, "truncate")
            return "truncate"
        return "other"

    def target_scope(self, target: exp.Table, extra_sources: list[exp.Expression], role: str, parent: Optional[Scope] = None) -> Scope:
        scope = Scope(parent)
        done: set[int] = set()
        parts = self.table_ref(target, role)
        scope.sources[self.f(target.alias or parts.get("name", "<target>"), False)] = Source(target.alias or parts.get("name", ""), "table", parts)
        for src in extra_sources:
            if not isinstance(src, exp.Expression):
                continue
            if isinstance(src, exp.Join):
                self.add_source(src.this, scope, "join", done, "inner")
            elif isinstance(src, exp.From):
                self.add_source(src.this, scope, "from", done)
            else:
                self.add_source(src, scope, "from", done)
        return scope

    def insert(self, e: exp.Insert) -> None:
        target = e.this
        cols: list[exp.Expression] = []
        if isinstance(target, exp.Schema):
            cols = list(target.expressions)
            target = target.this
        if not isinstance(target, exp.Table):
            return
        parts = self.table_ref(target, "insert")
        scope = Scope()
        scope.sources[self.f(target.alias or parts.get("name", ""))] = Source(target.alias or parts.get("name", ""), "table", parts)
        if parts.get("name"):
            self.specials.setdefault("excluded", parts)              # ON CONFLICT ... DO UPDATE SET x = excluded.x
        for c in cols:
            name, quoted = ident_of(c)
            if name:
                self.x.ref("SQL_COLUMN_REF", name, self.st, c, self.owner, qualifier="insert_column", offset=self.at(c),
                           quoted=quoted or None, table=parts.get("name"), schema=parts.get("schema"), table_quoted=parts.get("quoted"),
                           schema_quoted=parts.get("schema_quoted"), bound="sole_table")
        value = e.args.get("expression")
        if value is not None:
            self.query(value, None, "from") if isinstance(value, (exp.Select, exp.Subquery, exp.Union)) else self.walk_columns(value, scope)
        conflict = e.args.get("conflict")
        if conflict is not None:
            for k in conflict.args.get("conflict_keys") or ():
                for c in ([k] if isinstance(k, exp.Column) else list(k.find_all(exp.Column))):
                    self.column(c, scope, conflict, role="conflict_target")
            for a in conflict.args.get("expressions") or ():
                self.assignment(a, scope, conflict)
        ret = e.args.get("returning")
        if ret is not None:
            self.walk_columns(ret, scope, root=ret, role="returning")

    def assignment(self, a: exp.Expression, scope: Scope, root: exp.Expression) -> None:
        if isinstance(a, exp.EQ) and isinstance(a.this, exp.Column):
            self.column(a.this, scope, root, role="update_set")
            self.walk_columns(a.expression, scope, root=a.expression, role="update_value")
        else:
            self.walk_columns(a, scope, root=a, role="update_value")

    def update(self, e: exp.Update) -> None:
        target = e.this
        if not isinstance(target, exp.Table):
            return
        joins = [*(e.args.get("joins") or []), *(target.args.get("joins") or [])]       # MySQL attaches joins to the target table
        extras = [_from(e), *joins]
        scope = self.target_scope(target, extras, "update")
        for a in e.expressions:
            self.assignment(a, scope, e)
        for key in ("where", "returning"):
            if e.args.get(key) is not None:
                self.walk_columns(e.args[key], scope, root=e.args[key], role=key)
        for j in joins:
            for c in j.iter_expressions():
                if c is not j.this:
                    self.walk_columns(c, scope, root=c, role="join_on")

    def delete(self, e: exp.Delete) -> None:
        target = e.this
        extras = [e.args.get("using"), *(e.args.get("joins") or [])]
        if isinstance(target, exp.From):                      # MySQL: DELETE t FROM t JOIN ...
            target = target.this
        if not isinstance(target, exp.Table):
            return
        using = e.args.get("using")
        usings = [u for u in (using if isinstance(using, list) else [using]) if isinstance(u, exp.Expression)]
        joins = [*(e.args.get("joins") or []), *(target.args.get("joins") or [])]
        scope = self.target_scope(target, [*usings, *joins], "delete")
        for j in joins:
            for c in j.iter_expressions():
                if c is not j.this:
                    self.walk_columns(c, scope, root=c, role="join_on")
        for t in e.args.get("tables") or ():
            if isinstance(t, exp.Table):
                key = self.f(t.name)
                src = scope.find(key)
                if src is None:
                    self.table_ref(t, "delete")
        if e.args.get("where") is not None:
            self.walk_columns(e.args["where"], scope, root=e.args["where"], role="where")
        if e.args.get("returning") is not None:
            self.walk_columns(e.args["returning"], scope, root=e.args["returning"], role="returning")

    def merge(self, e: exp.Merge) -> None:
        target = e.this
        if not isinstance(target, exp.Table):
            return
        scope = Scope()
        parts = self.table_ref(target, "merge_target")
        scope.sources[self.f(target.alias or parts.get("name", ""))] = Source(target.alias or parts.get("name", ""), "table", parts)
        using = e.args.get("using")
        done: set[int] = set()
        if isinstance(using, exp.Table):
            parts2 = self.table_ref(using, "merge_using")
            scope.sources[self.f(using.alias or parts2.get("name", ""))] = Source(using.alias or parts2.get("name", ""), "table", parts2)
        elif using is not None:
            self.add_source(using, scope, "from", done)
        if e.args.get("on") is not None:
            self.walk_columns(e.args["on"], scope, root=e.args["on"], role="merge_on")
        for w in e.args.get("whens").expressions if e.args.get("whens") is not None else ():
            self.walk_columns(w, scope, root=w, role="merge_when")


def statement_attributes(a: Analyzer, e: exp.Expression, kind: str) -> dict:
    return {k: v for k, v in dict(
        kind=kind, tables=a.tables[:30], table_count=len(a.tables), aliases=dict(list(a.aliases.items())[:20]),
        ctes=a.ctes[:20], joins=a.joins[:20], join_count=len(a.joins), subqueries=a.subqueries or None,
        column_refs=a.columns, distinct=bool(e.args.get("distinct")) or None if isinstance(e, exp.Select) else None,
        text=clip(" ".join(e.sql(dialect=a.x.sg or None).split()), 300) if a.x.dml_budget > 0 else None).items()
        if v not in (None, [], {}, "", 0 if k in ("subqueries",) else None)}
