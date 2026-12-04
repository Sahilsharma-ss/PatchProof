"""
Embedded SQL: a string literal that is a SQL query inside Python, JavaScript/TypeScript or Java source.

A string is treated as SQL only with evidence from its CONTEXT, never from its text alone (prose such as "delete from the list" parses as SQL):
  * it is an argument of a database call: execute, executemany, executescript, query, queryForObject, queryForList, prepareStatement, createNativeQuery,
    createQuery (native only), raw, exec, text (SQLAlchemy), fetch/fetchrow/fetchval/fetchall, run, all/get/each (sqlite3-style, only when it parses), prepare, sql
  * it is assigned to a name that says so (sql, query, stmt, statement, *_sql, *_query)
  * it is the value of a native-query annotation (`@Query(nativeQuery = true)`, `@NamedNativeQuery`)
AND it parses, with a table, as SELECT / INSERT / UPDATE / DELETE / MERGE / WITH.

Result per query: one `SQL_EMBEDDED_QUERY` entity (the statement as written, tables, aliases, joins) and references of kinds EMBEDDED_SQL_TABLE /
EMBEDDED_SQL_COLUMN with the same binding rules as `.sql` files (aliases, CTEs, subqueries). A query built at run time (concatenation, interpolation,
`String.format`, `%` formatting with a name) is one SQL_EMBEDDED_QUERY entity with `dynamic: true` and the static fragments, plus a dynamic reference.
Parameter placeholders (`?`, `$1`, `:name`, `%s`, `%(name)s`, `@p`) are neutralised without changing any offset. A string with escape sequences reports one
position (its start) for all of its references, because its characters no longer line up with the source.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Optional

import sqlglot
from sqlglot import exp

from app.services.parser.extractors.sql import dialects
from app.services.parser.extractors.sql.builder import Ctx
from app.services.parser.extractors.sql.dml import Analyzer, statement_attributes
from app.services.parser.extractors.sql.splitter import Statement, split_with_delimiters, tokenize
from app.services.parser.extractors.web_common import clip
from app.services.parser.models.parser_models import FileInfo, ReferenceInfo, SymbolInfo

logging.getLogger("sqlglot").setLevel(logging.CRITICAL)

DB_CALLS = frozenset({
    "execute", "executemany", "executescript", "query", "queryforobject", "queryforlist", "queryformap", "queryforrowset", "update", "batchupdate",
    "preparestatement", "preparecall", "createnativequery", "createquery", "raw", "exec", "text", "fetch", "fetchrow", "fetchval", "fetchall", "fetchone",
    "run", "all", "get", "each", "prepare", "sql", "unsafe", "queryrawunsafe", "executeraw", "executerawunsafe", "queryraw", "select", "any", "one", "many",
    "none", "oneornone", "manyornone", "result", "iterate", "cursor", "read_sql", "read_sql_query", "from_statement", "addbatch", "nativequery",
})
SQL_NAME = re.compile(r"(^|_)(sql|query|queries|stmt|statement)(_|$)|(sql|query|stmt|statement)$", re.I)
_VERB = re.compile(r"^\s*(?:--[^\n]*\n\s*|/\*.*?\*/\s*)*(select|insert|update|delete|with|merge|replace)\b", re.I | re.S)
_PLACEHOLDER = re.compile(r"%\((\w+)\)s|%s|:\w+|\$\d+|@\w+|\?")
_DML = (exp.Select, exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Union)


@dataclass
class Literal:
    """A string as written: its VALUE, where the value starts in the file (character offset), whether value and source line up, and dynamic parts."""
    value: str
    offset: int
    exact: bool
    dynamic: bool = False
    fragments: tuple = ()
    line: int = 0
    col: int = 0


def neutral(value: str) -> str:
    """Placeholders replaced by same-length neutral tokens so the text parses and every offset is unchanged."""
    def sub(m: re.Match) -> str:
        t = m.group(0)
        if t.startswith("%("):
            return ":" + m.group(1) + " " * (len(t) - 1 - len(m.group(1)))
        if t == "%s":
            return " ?"
        return t
    return _PLACEHOLDER.sub(sub, value)


def looks_like_sql(value: str) -> bool:
    return bool(_VERB.match(value)) and len(value) >= 12


def guess_dialect(value: str, hint: Optional[str] = None) -> str:
    d = dialects.normalize_name(hint)
    if d:
        return d
    up = value.upper()
    if "::" in value or " ILIKE " in up or " RETURNING " in up or "ON CONFLICT" in up or "$1" in value:
        return dialects.POSTGRES
    if "`" in value or "ON DUPLICATE KEY" in up or " LIMIT ?," in up:
        return dialects.MYSQL
    return dialects.STANDARD


def analyze(info: FileInfo, source: str, lit: Literal, *, owner_parent: Optional[SymbolInfo], context: str, dialect_hint: Optional[str] = None,
            label: str = "query", caller: Optional[str] = None, owner_symbol_id: Optional[str] = None, line_label: Optional[str] = None) -> Optional[SymbolInfo]:
    """
    Emit the SQL_EMBEDDED_QUERY entity and its references for `lit`. Returns the entity (to be appended to the file's symbols) or None when the
    string is not SQL after all. `context` says why it is considered (a call name, a variable name, an annotation).
    """
    if lit.dynamic:
        text = " ".join(lit.fragments).strip() if lit.fragments else lit.value
        if not (_VERB.match(text) if text else False):
            return None
        sym = _entity(info, source, lit, label, {"dynamic": True, "context": context, "caller": caller, "fragments": [clip(f, 120) for f in lit.fragments][:6],
                                                 "text": clip(text, 200)}, owner_parent)
        sym.attributes["position"] = "approximate"
        info.references.append(ReferenceInfo(kind="EMBEDDED_SQL_TABLE", name=clip(text, 120), start_line=lit.line, end_line=lit.line, column=lit.col,
                                             owner=sym.symbol_id, qualifier="dynamic_query", dynamic=True,
                                             attributes={"fragments": len(lit.fragments), "caller": caller}))
        return sym
    value = lit.value
    if not looks_like_sql(value):
        return None
    dialect = guess_dialect(value, dialect_hint)
    text = neutral(value)
    try:
        stmts, _ = split_with_delimiters(text, dialect)
    except Exception:                                                         # noqa: BLE001
        return None
    stmts = [s for s in stmts if s.tokens]
    if not stmts or len(stmts) > 20:
        return None
    parsed = []
    for st in stmts:
        try:
            e = sqlglot.parse_one(st.text, read=dialects.SQLGLOT_NAME[dialect] or None)
        except Exception:                                                     # noqa: BLE001
            return None
        if not isinstance(e, _DML) or not any(True for _ in e.find_all(exp.Table)):
            return None
        parsed.append((st, e))
    host = Ctx(source, info.relative_path, info, dialects.DialectChoice(dialect, "embedded"))
    host.kind_map = {"SQL_TABLE_REF": "EMBEDDED_SQL_TABLE", "SQL_COLUMN_REF": "EMBEDDED_SQL_COLUMN", "SQL_FUNCTION_REF": None, "SQL_TYPE_REF": None}
    if not lit.exact:
        host.fixed_pos = (lit.line, lit.col)
    sym = _entity(info, source, lit, label, {"dialect": dialect, "context": context, "caller": caller, "statements": len(parsed)}, owner_parent)
    for st, e in parsed:
        st.start += lit.offset
        st.end += lit.offset
        st.tokens = [type(t)(t.token_type, t.text, t.line, t.col, t.start + lit.offset, t.end + lit.offset, t.comments) for t in st.tokens]
        a = Analyzer(host, st, sym)
        kind = a.statement(e)
        if len(parsed) == 1:
            sym.attributes.update(statement_attributes(a, e, kind))
        else:
            sym.attributes.setdefault("kinds", []).append(kind)
    if not lit.exact:
        sym.attributes["position"] = "approximate"
    return sym


def _entity(info: FileInfo, source: str, lit: Literal, label: str, attrs: dict, parent: Optional[SymbolInfo]) -> SymbolInfo:
    line, col = lit.line, lit.col
    base = parent.qualified_name if parent is not None else ""
    qn = f"{base}/sql@{line}:{col}"
    sym = SymbolInfo(name=clip(label, 255), symbol_type="SQL_EMBEDDED_QUERY", start_line=line, end_line=line + lit.value.count("\n"), qualified_name=qn,
                     parent_name=parent.qualified_name if parent is not None else None, symbol_id=f"{info.relative_path}::{qn}",
                     signature=clip(" ".join(lit.value.split()), 160),
                     attributes={k: v for k, v in dict(attrs, column=col).items() if v not in (None, [], {}, "")})
    return sym
