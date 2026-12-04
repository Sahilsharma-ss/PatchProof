"""
Definition statements -> entities (CREATE, ALTER, DROP, TRUNCATE, COMMENT) with the references they make.

Entities (see docs/17): SQL_TABLE with SQL_COLUMN / SQL_CONSTRAINT / SQL_INDEX children, SQL_VIEW, SQL_MATERIALIZED_VIEW, SQL_FUNCTION, SQL_PROCEDURE,
SQL_TRIGGER, SQL_SEQUENCE, SQL_ENUM, SQL_TYPE, SQL_SCHEMA, SQL_DATABASE, and SQL_STATEMENT for everything that changes or reads the schema without
defining a new object (ALTER, DROP, RENAME, TRUNCATE, COMMENT, GRANT, SET, transactions). An ALTER carries its ACTIONS as data:

  actions: [{"action": "add_column", "column": "x"}, {"action": "drop_column", "column": "y"}, {"action": "rename_column", "from": "a", "to": "b"},
            {"action": "rename_table", "to": {"name": ..., "schema": ...}}, {"action": "alter_column", "column": "c", "type": "BIGINT"},
            {"action": "add_constraint", ...}, {"action": "drop_constraint", "name": ...}, {"action": "add_index"/"drop_index", ...}, ...]

so a resolver can replay the schema's history without re-reading the SQL. Every top-level entity has `stmt_index` (statement order inside the file).

References: SQL_TABLE_REF, SQL_COLUMN_REF, SQL_FOREIGN_KEY, SQL_FK_COLUMN, SQL_CONSTRAINT_COLUMN, SQL_FUNCTION_REF, SQL_TYPE_REF, SQL_TRIGGER_FUNCTION,
SQL_SEQUENCE_REF. A reference is emitted only for what the statement NAMES; nothing is inferred from convention (a column called `user_id` is not a foreign key).
"""
from __future__ import annotations

import re
from typing import Any, Optional

from sqlglot import exp

from app.services.parser.extractors.web_common import clip
from app.services.parser.models.parser_models import SymbolInfo

from .builder import Ctx, ident_of, meta_range, qname
from .dml import Analyzer, Scope, Source, statement_attributes
from .splitter import Statement

_ACTION = re.compile(r"ON\s+(DELETE|UPDATE)\s+(CASCADE|RESTRICT|NO ACTION|SET NULL|SET DEFAULT)", re.I)
_SERIAL = {"SERIAL", "BIGSERIAL", "SMALLSERIAL", "SERIAL2", "SERIAL4", "SERIAL8"}


def expr_text(x: Ctx, e: Optional[exp.Expression], n: int = 300) -> Optional[str]:
    if not isinstance(e, exp.Expression):
        return None
    try:
        return clip(" ".join(e.sql(dialect=x.sg or None).split()), n)
    except Exception:                                                       # noqa: BLE001
        return None


def source_slice(x: Ctx, st: Statement, rng: Optional[tuple[int, int]], n: int = 300) -> Optional[str]:
    if rng is None:
        return None
    return clip(" ".join(x.source[st.start + rng[0]: st.start + rng[1]].split()), n)


def type_info(x: Ctx, dt: Optional[exp.Expression], st: Statement, name_node: Optional[exp.Expression]) -> dict:
    """Data type text and parts. PostgreSQL's SERIAL family is rewritten by the parser library; the original word is read from the tokens."""
    if dt is None:
        return {}
    text = expr_text(x, dt, 120)
    out: dict[str, Any] = {"type": text}
    try:
        base = dt.this.name if hasattr(dt.this, "name") else str(dt.this)
    except Exception:                                                       # noqa: BLE001
        base = None
    out["base_type"] = base
    if isinstance(dt, exp.DataType):
        params = [p.name for p in (dt.expressions or []) if isinstance(p, exp.DataTypeParam)]
        if params:
            out["params"] = params
        if dt.args.get("nested") and base == "ARRAY":
            out["array"] = True
    rng = meta_range(name_node)
    if rng is not None:
        end = st.start + rng[1]
        for tk in st.tokens:
            if tk.start >= end:
                if tk.text.upper() in _SERIAL:
                    out["type"], out["serial"], out["base_type"] = tk.text.upper(), True, tk.text.upper()
                break
    if "[]" in x.source[st.start:st.end] and text and text.upper().endswith("ARRAY") is False:
        pass
    return {k: v for k, v in out.items() if v is not None}


def create_table_refs_from_type(x: Ctx, st: Statement, dt: Optional[exp.Expression], owner: SymbolInfo) -> None:
    """A column typed with a user-defined type (enum, domain, composite) references it."""
    if isinstance(dt, exp.DataType) and dt.args.get("kind") is not None and isinstance(dt.args.get("kind"), exp.Identifier):
        pass
    if isinstance(dt, exp.DataType) and isinstance(dt.this, exp.DType) is False and isinstance(dt.this, exp.Expression):
        t = dt.this
        if isinstance(t, exp.Table) or isinstance(t, exp.Identifier):
            parts = qname(t) if isinstance(t, exp.Table) else {"name": t.name}
            x.ref("SQL_TYPE_REF", parts.get("name", ""), st, t.args.get("this") if isinstance(t, exp.Table) else t, owner,
                  qualifier="column_type", schema=parts.get("schema"))
    if isinstance(dt, exp.DataType) and str(dt.this) in ("DType.USERDEFINED", "USERDEFINED") and dt.args.get("kind"):
        k = dt.args["kind"]
        name = k if isinstance(k, str) else getattr(k, "name", None)
        if name:
            x.ref("SQL_TYPE_REF", name.split(".")[-1], st, None, owner, qualifier="column_type",
                  schema=name.split(".")[0] if "." in name else None)


# ---------------------------------------------------------------------------- CREATE

def handle_create(x: Ctx, st: Statement, e: exp.Create) -> bool:
    kind = str(e.args.get("kind") or "").upper()
    if kind == "TABLE":
        create_table(x, st, e)
    elif kind in ("VIEW", "MATERIALIZED VIEW"):
        create_view(x, st, e)
    elif kind == "INDEX":
        create_index(x, st, e)
    elif kind in ("FUNCTION", "PROCEDURE"):
        create_routine(x, st, e, kind)
    elif kind == "TRIGGER":
        create_trigger(x, st, e)
    elif kind == "SEQUENCE":
        create_sequence(x, st, e)
    elif kind in ("TYPE", "DOMAIN"):
        create_type(x, st, e)
    elif kind in ("DATABASE", "SCHEMA"):
        parts = qname(e.this) if isinstance(e.this, exp.Table) else {"name": ident_of(e.this)[0]}
        nm = (parts.get("schema") if kind == "SCHEMA" and not parts.get("name") else parts.get("name")) or kind.lower()
        x.entity("SQL_DATABASE" if kind == "DATABASE" else "SQL_SCHEMA", nm, st, None, f"create-{kind.lower()}",
                 {"name": nm, "if_not_exists": bool(e.args.get("exists")) or None, "dialect": x.d})
    else:
        return False
    return True


def properties_of(e: exp.Expression) -> list[exp.Expression]:
    props = e.args.get("properties")
    return list(props.expressions) if props is not None else []


def create_table(x: Ctx, st: Statement, e: exp.Create) -> None:
    target = e.this
    schema_node = target if isinstance(target, exp.Schema) else None
    table = schema_node.this if schema_node is not None else target
    if not isinstance(table, exp.Table):
        return
    parts = qname(table)
    props = properties_of(e)
    attrs: dict[str, Any] = {**parts, "dialect": x.d, "if_not_exists": bool(e.args.get("exists")) or None,
                             "or_replace": bool(e.args.get("replace")) or None, "temporary": None, "columns_known": True}
    columns_known = True
    for p in props:
        n = type(p).__name__
        if n == "TemporaryProperty":
            attrs["temporary"] = True
        elif n == "UnloggedProperty":
            attrs["unlogged"] = True
        elif n == "EngineProperty":
            attrs["engine"] = p.this.name if p.this is not None else None
        elif n == "CharacterSetProperty":
            attrs["charset"] = p.this.name if p.this is not None else None
        elif n == "CollateProperty":
            attrs["collate"] = p.this.name if p.this is not None else None
        elif n == "AutoIncrementProperty":
            attrs["auto_increment_start"] = expr_text(x, p.this, 40)
        elif n == "SchemaCommentProperty":
            attrs["comment"] = expr_text(x, p.this, 200)
        elif n == "PartitionedByProperty" or n == "PartitionByRangeProperty":
            attrs["partition_by"] = expr_text(x, p, 200)
        elif n == "LikeProperty":
            columns_known = False
            like = p.this if isinstance(p.this, exp.Table) else None
            if like is not None:
                attrs["like"] = qname(like)
        elif n == "InheritsProperty" or n == "Inherits":
            columns_known = False
    ctas = e.args.get("expression")
    if ctas is not None:
        attrs["as_select"] = True
        columns_known = False
    inherits = [qname(t) for t in e.find_all(exp.Table) if False]
    table_sym = x.entity("SQL_TABLE", parts.get("name", "?"), st, None, "table", attrs, signature=clip(" ".join(x.source[st.start:st.end].split()), 160))
    # LIKE inside the column list (PostgreSQL `CREATE TABLE t (LIKE other INCLUDING ALL)`)
    cols: list[exp.Expression] = list(schema_node.expressions) if schema_node is not None else []
    names: list[str] = []
    ordinal = 0
    for item in cols:
        if isinstance(item, exp.ColumnDef):
            ordinal += 1
            add_column(x, st, table_sym, parts, item, ordinal)
            nm, _ = ident_of(item.this)
            if nm:
                names.append(nm)
        elif isinstance(item, exp.LikeProperty) or type(item).__name__ in ("LikeProperty",):
            columns_known = False
            like = item.this if isinstance(item.this, exp.Table) else None
            if like is not None:
                lp = qname(like)
                table_sym.attributes["like"] = lp
                x.table_ref(st, like, table_sym, "like")
        elif isinstance(item, (exp.Constraint, exp.PrimaryKey, exp.ForeignKey, exp.UniqueColumnConstraint, exp.CheckColumnConstraint)):
            add_table_constraint(x, st, table_sym, parts, item)
        elif type(item).__name__ == "IndexColumnConstraint":
            add_inline_index(x, st, table_sym, parts, item)
        elif isinstance(item, exp.Expression) and type(item).__name__ in ("ExcludeConstraint", "Exclude"):
            x_attr = {"constraint_type": "EXCLUDE", "table": parts.get("name"), "schema": parts.get("schema")}
            x.entity("SQL_CONSTRAINT", "exclude", st, table_sym, "exclude", x_attr, start=st.start + (meta_range(item) or (0, 0))[0])
    table_sym.attributes["column_names"] = names[:200]
    if not columns_known:
        table_sym.attributes["columns_known"] = False
    else:
        table_sym.attributes.pop("columns_known", None)
    if ctas is not None:
        a = Analyzer(x, st, table_sym)
        a.query(ctas, None, "from") if isinstance(ctas, (exp.Select, exp.Subquery, exp.Union)) else None
    # PostgreSQL: INHERITS (parent) is not modelled by the parser library in every version; read it from the tokens
    _inherits_from_tokens(x, st, table_sym)


def _inherits_from_tokens(x: Ctx, st: Statement, owner: SymbolInfo) -> None:
    toks = st.tokens
    for i, t in enumerate(toks):
        if t.text.upper() == "INHERITS" and i + 1 < len(toks) and toks[i + 1].text == "(":
            j, depth, names = i + 2, 1, []
            cur: list = []
            while j < len(toks) and depth > 0:
                tk = toks[j]
                if tk.text == "(":
                    depth += 1
                elif tk.text == ")":
                    depth -= 1
                    if depth == 0:
                        break
                if tk.text == "," and depth == 1:
                    names.append(cur)
                    cur = []
                else:
                    cur.append(tk)
                j += 1
            names.append(cur)
            for grp in names:
                idents = [g for g in grp if g.text != "."]
                if idents:
                    last = idents[-1]
                    schema = idents[-2].text if len(idents) > 1 else None
                    x.ref("SQL_TABLE_REF", last.text.strip('"`'), st, None, owner, qualifier="inherits", offset=last.start,
                          schema=schema.strip('"`') if schema else None)
                    owner.attributes.setdefault("inherits", []).append(last.text.strip('"`'))
                    owner.attributes["columns_known"] = False       # the resolver completes it from the parents when they are known
            return


def add_column(x: Ctx, st: Statement, parent: SymbolInfo, tparts: dict, cd: exp.ColumnDef, ordinal: int) -> SymbolInfo:
    name, quoted = ident_of(cd.this)
    t = type_info(x, cd.args.get("kind"), st, cd.this)
    attrs: dict[str, Any] = {"table": tparts.get("name"), "schema": tparts.get("schema"), "quoted": quoted or None, "position": ordinal, **t}
    nullable: Optional[bool] = None
    default_expr = None
    cons_list: list[tuple[str, Any]] = []
    for c in cd.args.get("constraints") or ():
        k = c.args.get("kind") if isinstance(c, exp.ColumnConstraint) else c
        cname = ident_of(c.this)[0] if isinstance(c, exp.ColumnConstraint) and c.this is not None else None
        n = type(k).__name__
        if n == "NotNullColumnConstraint":
            nullable = bool(k.args.get("allow_null"))
        elif n == "PrimaryKeyColumnConstraint":
            attrs["primary_key"] = True
            cons_list.append(("PRIMARY_KEY", (k, cname)))
        elif n == "UniqueColumnConstraint":
            attrs["unique"] = True
            cons_list.append(("UNIQUE", (k, cname)))
        elif n == "DefaultColumnConstraint":
            default_expr = k.this
            attrs["default"] = expr_text(x, k.this, 200)
            attrs["default_is_call"] = any(True for _ in k.this.find_all(exp.Func)) or None
        elif n == "AutoIncrementColumnConstraint":
            attrs["auto_increment"] = True
        elif n == "GeneratedAsIdentityColumnConstraint":
            if not t.get("serial"):
                attrs["identity"] = "always" if k.args.get("this") else "by_default"
        elif n == "ComputedColumnConstraint" or n == "GeneratedAsRowColumnConstraint":
            attrs["generated"] = expr_text(x, k.this, 200)
            persisted = k.args.get("persisted")
            attrs["stored"] = True if (persisted or (persisted is None and x.d == "postgres")) else None
            attrs["virtual"] = True if persisted is False else None
        elif n == "CommentColumnConstraint":
            attrs["comment"] = expr_text(x, k.this, 200)
        elif n == "CollateColumnConstraint":
            attrs["collate"] = expr_text(x, k.this, 60)
        elif n == "OnUpdateColumnConstraint":
            attrs["on_update"] = expr_text(x, k.this, 60)
        elif n == "CheckColumnConstraint":
            cons_list.append(("CHECK", (k, cname)))
        elif n == "Reference":
            cons_list.append(("FOREIGN_KEY", (k, cname)))
    if attrs.get("primary_key") or t.get("serial") or attrs.get("identity"):
        nullable = False if nullable is None else nullable
    if nullable is not None:
        attrs["nullable"] = nullable
    attrs["not_null_explicit"] = None
    if isinstance(cd.args.get("kind"), exp.DataType) and cd.args["kind"].args.get("values"):
        attrs["enum_values"] = [v.name for v in cd.args["kind"].args["values"]][:50]
    for v in (cd.args.get("kind").expressions if isinstance(cd.args.get("kind"), exp.DataType) else ()) or ():
        if isinstance(v, exp.Literal) and v.is_string:
            attrs.setdefault("enum_values", []).append(v.name)
    rng = meta_range(cd.this)
    start = st.start + rng[0] if rng else None
    sym = x.entity("SQL_COLUMN", name or "?", st, parent, f"col-{name}", attrs, start=start, end=None, signature=t.get("type"))
    create_table_refs_from_type(x, st, cd.args.get("kind"), sym)
    scope_sources = Scope()
    scope_sources.sources[(name or "").lower()] = Source(tparts.get("name", ""), "table", tparts)
    if default_expr is not None:
        a = Analyzer(x, st, sym)
        scope = Scope()
        scope.sources[tparts.get("name", "").lower()] = Source(tparts.get("name", ""), "table", tparts)
        a.walk_columns(default_expr, scope, root=default_expr, role="default")
        _sequence_refs(x, st, default_expr, sym)
    for ctype, (k, cname) in cons_list:
        if ctype == "FOREIGN_KEY":
            add_foreign_key(x, st, parent, tparts, [name], k, cname, inline=True, col_sym=sym, local_nodes=[cd.this])
        elif ctype == "CHECK":
            add_check(x, st, parent, tparts, k.this, cname, inline=True, column=name)
        else:
            add_key_constraint(x, st, parent, tparts, ctype, [name], cname, inline=True, node=k, col_node=cd.this)
    return sym


def _sequence_refs(x: Ctx, st: Statement, e: exp.Expression, owner: SymbolInfo) -> None:
    """nextval('seq'): a sequence referenced by a default."""
    for f in e.find_all(exp.Anonymous):
        if f.name and f.name.lower() == "nextval" and f.expressions and isinstance(f.expressions[0], (exp.Literal, exp.Cast)):
            lit = f.expressions[0].this if isinstance(f.expressions[0], exp.Cast) else f.expressions[0]
            if isinstance(lit, exp.Literal) and lit.is_string:
                parts = lit.name.split(".")
                x.ref("SQL_SEQUENCE_REF", parts[-1].strip('"'), st, None, owner, qualifier="nextval",
                      schema=parts[-2].strip('"') if len(parts) > 1 else None)
    for f in e.find_all(exp.Func):
        if type(f).__name__ in ("NextValueFor",):
            pass


def key_columns(items: Any) -> list[str]:
    out = []
    for it in items or ():
        n, _ = ident_of(it if not isinstance(it, exp.Ordered) else it.this)
        if n:
            out.append(n)
    return out


def add_table_constraint(x: Ctx, st: Statement, parent: SymbolInfo, tparts: dict, item: exp.Expression) -> None:
    cname = None
    node = item
    if isinstance(item, exp.Constraint):
        cname = ident_of(item.this)[0]
        node = item.expressions[0] if item.expressions else None
    if node is None:
        return
    n = type(node).__name__
    if isinstance(node, exp.PrimaryKey):
        add_key_constraint(x, st, parent, tparts, "PRIMARY_KEY", key_columns(node.expressions), cname, inline=False, node=node)
    elif isinstance(node, exp.ForeignKey):
        add_foreign_key(x, st, parent, tparts, key_columns(node.expressions), node.args.get("reference"), cname, inline=False,
                        local_nodes=list(node.expressions))
    elif isinstance(node, exp.UniqueColumnConstraint):
        cols = key_columns(node.this.expressions if isinstance(node.this, exp.Schema) else node.this.expressions if node.this is not None and hasattr(node.this, "expressions") else [])
        if not cols and isinstance(node.this, exp.Schema):
            cols = key_columns(node.this.expressions)
        uname = cname or (ident_of(node.this.this)[0] if isinstance(node.this, exp.Schema) else None)
        add_key_constraint(x, st, parent, tparts, "UNIQUE", cols, uname, inline=False, node=node)
    elif isinstance(node, exp.CheckColumnConstraint):
        add_check(x, st, parent, tparts, node.this, cname, inline=False)
    elif n == "IndexColumnConstraint":
        add_inline_index(x, st, parent, tparts, node)


def add_key_constraint(x: Ctx, st: Statement, parent: SymbolInfo, tparts: dict, ctype: str, cols: list[str], cname: Optional[str], *,
                       inline: bool, node: Any, col_node: Optional[exp.Expression] = None) -> SymbolInfo:
    attrs = {"constraint_type": ctype, "constraint_name": cname, "columns": cols, "table": tparts.get("name"), "schema": tparts.get("schema"),
             "inline": inline or None}
    sym = x.entity("SQL_CONSTRAINT", cname or f"{ctype.lower()}({','.join(cols)})", st, parent, f"{ctype.lower()}-{cname or ','.join(cols)}", attrs)
    columns_nodes = []
    if node is not None:
        if isinstance(node, exp.PrimaryKey):
            columns_nodes = list(node.expressions)
        elif isinstance(node, exp.UniqueColumnConstraint) and isinstance(node.this, exp.Schema):
            columns_nodes = list(node.this.expressions)
    for i, c in enumerate(cols):
        cn = columns_nodes[i] if i < len(columns_nodes) else col_node
        inner = cn.this if isinstance(cn, exp.Column) else cn
        x.ref("SQL_CONSTRAINT_COLUMN", c, st, inner, sym, qualifier=ctype.lower(), table=tparts.get("name"), schema=tparts.get("schema"),
              table_quoted=tparts.get("quoted"), schema_quoted=tparts.get("schema_quoted"), position=i)
    return sym


def parse_reference(x: Ctx, ref: exp.Reference) -> dict:
    target = ref.this
    cols: list[str] = []
    table = None
    col_nodes: list[exp.Expression] = []
    if isinstance(target, exp.Schema):
        table = target.this if isinstance(target.this, exp.Table) else None
        col_nodes = list(target.expressions)
        cols = key_columns(col_nodes)
    elif isinstance(target, exp.Table):
        table = target
    opts = " ".join(o.sql() if hasattr(o, "sql") else str(o) for o in (ref.args.get("options") or []))
    out: dict[str, Any] = {"table": table, "columns": cols, "col_nodes": col_nodes}
    for m in _ACTION.finditer(opts):
        out["on_delete" if m.group(1).upper() == "DELETE" else "on_update"] = m.group(2).upper()
    if "DEFERRABLE" in opts.upper():
        out["deferrable"] = "NOT DEFERRABLE" not in opts.upper()
    if "MATCH" in opts.upper():
        out["match"] = opts.upper().split("MATCH", 1)[1].split()[0]
    return out


def add_foreign_key(x: Ctx, st: Statement, parent: SymbolInfo, tparts: dict, local_cols: list[str], ref: Optional[exp.Reference], cname: Optional[str], *,
                    inline: bool, col_sym: Optional[SymbolInfo] = None, local_nodes: Optional[list] = None) -> Optional[SymbolInfo]:
    if not isinstance(ref, exp.Reference):
        return None
    info = parse_reference(x, ref)
    table: Optional[exp.Table] = info["table"]
    tp = qname(table) if table is not None else {}
    attrs = {"constraint_type": "FOREIGN_KEY", "constraint_name": cname, "columns": local_cols, "table": tparts.get("name"), "schema": tparts.get("schema"),
             "ref_table": tp.get("name"), "ref_schema": tp.get("schema"), "ref_database": tp.get("database"), "ref_columns": info["columns"] or None,
             "implicit_referenced_key": (not info["columns"]) or None, **{k: info[k] for k in ("on_delete", "on_update", "deferrable", "match") if k in info},
             "inline": inline or None}
    sym = x.entity("SQL_CONSTRAINT", cname or f"fk({','.join(local_cols)})", st, parent, f"fk-{cname or ','.join(local_cols)}", attrs)
    if table is not None and tp.get("name"):
        x.ref("SQL_FOREIGN_KEY", tp["name"], st, table.args.get("this"), sym, qualifier="references", schema=tp.get("schema"), database=tp.get("database"),
              columns=info["columns"] or None, local_columns=local_cols or None, quoted=tp.get("quoted"))
        for i, c in enumerate(info["columns"]):
            node = info["col_nodes"][i] if i < len(info["col_nodes"]) else None
            x.ref("SQL_FK_COLUMN", c, st, node, sym, qualifier="referenced", table=tp.get("name"), schema=tp.get("schema"), position=i,
                  table_quoted=tp.get("quoted"), schema_quoted=tp.get("schema_quoted"),
                  local_column=local_cols[i] if i < len(local_cols) else None)
    for i, c in enumerate(local_cols):
        node = local_nodes[i] if local_nodes and i < len(local_nodes) else None
        x.ref("SQL_CONSTRAINT_COLUMN", c, st, node, sym, qualifier="foreign_key", table=tparts.get("name"), schema=tparts.get("schema"),
              table_quoted=tparts.get("quoted"), schema_quoted=tparts.get("schema_quoted"), position=i)
    return sym


def add_check(x: Ctx, st: Statement, parent: SymbolInfo, tparts: dict, expr: Optional[exp.Expression], cname: Optional[str], *, inline: bool,
              column: Optional[str] = None) -> SymbolInfo:
    attrs = {"constraint_type": "CHECK", "constraint_name": cname, "expression": expr_text(x, expr, 300), "table": tparts.get("name"),
             "schema": tparts.get("schema"), "inline": inline or None, "columns": [column] if column else None}
    sym = x.entity("SQL_CONSTRAINT", cname or "check", st, parent, f"check-{cname or expr_text(x, expr, 20)}", attrs)
    if expr is not None:
        a = Analyzer(x, st, sym)
        scope = Scope()
        scope.sources[(tparts.get("name") or "").lower()] = Source(tparts.get("name", ""), "table", tparts)
        a.walk_columns(expr, scope, root=expr, role="check")
        cols = sorted({c.name for c in expr.find_all(exp.Column)})
        if cols:
            sym.attributes["columns"] = cols[:20]
    return sym


def add_inline_index(x: Ctx, st: Statement, parent: SymbolInfo, tparts: dict, node: exp.Expression) -> SymbolInfo:
    name, _ = ident_of(node.this)
    cols = key_columns([c.this if isinstance(c, exp.Column) else c for c in node.expressions])
    kind = str(node.args.get("kind") or "").upper() or None
    attrs = {"index_name": name, "table": tparts.get("name"), "schema": tparts.get("schema"), "columns": cols, "fulltext": kind == "FULLTEXT" or None,
             "spatial": kind == "SPATIAL" or None, "inline": True}
    sym = x.entity("SQL_INDEX", name or f"index({','.join(cols)})", st, parent, f"idx-{name or ','.join(cols)}", attrs)
    for i, c in enumerate(node.expressions):
        inner = c.this if isinstance(c, exp.Column) else c
        x.ref("SQL_CONSTRAINT_COLUMN", cols[i] if i < len(cols) else "", st, inner, sym, qualifier="index", table=tparts.get("name"),
              schema=tparts.get("schema"), table_quoted=tparts.get("quoted"), schema_quoted=tparts.get("schema_quoted"), position=i)
    return sym


# ---------------------------------------------------------------------------- INDEX, VIEW, SEQUENCE, TYPE

def create_index(x: Ctx, st: Statement, e: exp.Create) -> None:
    idx = e.this
    if not isinstance(idx, exp.Index):
        return
    name, _ = ident_of(idx.this)
    table = idx.args.get("table")
    tp = qname(table) if table is not None else {}
    params = idx.args.get("params")
    cols: list[str] = []
    items: list[exp.Expression] = []
    expressions: list[str] = []
    if params is not None:
        for c in params.args.get("columns") or ():
            inner = c.this if isinstance(c, exp.Ordered) else c
            items.append(inner)
            if isinstance(inner, exp.Column):
                cols.append(inner.name)
            else:
                expressions.append(expr_text(x, inner, 120) or "")
    attrs = {**{"index_name": name}, "table": tp.get("name"), "schema": tp.get("schema"), "columns": cols, "expressions": expressions or None,
             "unique": bool(e.args.get("unique")) or None, "method": params.args["using"].name if params is not None and params.args.get("using") is not None else None,
             "where": expr_text(x, params.args["where"].this, 200) if params is not None and params.args.get("where") is not None else None,
             "concurrently": bool(e.args.get("concurrently")) or None, "if_not_exists": bool(e.args.get("exists")) or None,
             "include": key_columns(params.args.get("include")) if params is not None and params.args.get("include") else None, "dialect": x.d}
    sym = x.entity("SQL_INDEX", name or "index", st, None, "index", attrs)
    if table is not None:
        x.table_ref(st, table, sym, "index")
        scope = Scope()
        scope.sources[(tp.get("name") or "").lower()] = Source(tp.get("name", ""), "table", tp)
        a = Analyzer(x, st, sym)
        for i, it in enumerate(items):
            if isinstance(it, exp.Column):
                x.ref("SQL_CONSTRAINT_COLUMN", it.name, st, it.args.get("this"), sym, qualifier="index", table=tp.get("name"), schema=tp.get("schema"),
                      table_quoted=tp.get("quoted"), schema_quoted=tp.get("schema_quoted"), position=i)
            else:
                a.walk_columns(it, scope, root=it, role="index_expression")
        if params is not None and params.args.get("where") is not None:
            a.walk_columns(params.args["where"], scope, root=params.args["where"], role="index_where")


def create_view(x: Ctx, st: Statement, e: exp.Create) -> None:
    target = e.this
    cols: list[str] = []
    table = target
    if isinstance(target, exp.Schema):
        table = target.this
        cols = key_columns(target.expressions)
    if not isinstance(table, exp.Table):
        return
    parts = qname(table)
    materialized = any(type(p).__name__ == "MaterializedProperty" for p in properties_of(e))
    attrs = {**parts, "columns": cols or None, "or_replace": bool(e.args.get("replace")) or None, "if_not_exists": bool(e.args.get("exists")) or None,
             "materialized": materialized or None, "dialect": x.d,
             "query": expr_text(x, e.args.get("expression"), 400)}
    sym = x.entity("SQL_MATERIALIZED_VIEW" if materialized else "SQL_VIEW", parts.get("name", "?"), st, None, "view", attrs)
    q = e.args.get("expression")
    if q is not None:
        a = Analyzer(x, st, sym)
        a.query(q, None, "from")
        sym.attributes["depends_on"] = sorted({t["name"] for t in a.tables})[:50]
        if not cols:
            names = [s.alias_or_name for s in getattr(q, "selects", [])] if hasattr(q, "selects") else []
            if names and "*" not in names:
                sym.attributes["output_columns"] = names[:100]
            elif names:
                sym.attributes["select_star"] = True


def create_sequence(x: Ctx, st: Statement, e: exp.Create) -> None:
    parts = qname(e.this) if isinstance(e.this, exp.Table) else {}
    attrs: dict[str, Any] = {**parts, "dialect": x.d}
    owned = None
    for p in properties_of(e):
        if type(p).__name__ == "SequenceProperties":
            attrs.update({k: expr_text(x, p.args.get(k), 40) for k in ("start", "increment", "minvalue", "maxvalue", "cache") if p.args.get(k) is not None})
            owned = p.args.get("owned")
    sym = x.entity("SQL_SEQUENCE", parts.get("name", "?"), st, None, "sequence", attrs)
    if isinstance(owned, exp.Column):
        tname, _ = ident_of(owned.args.get("table"))
        x.ref("SQL_COLUMN_REF", owned.name, st, owned.args.get("this"), sym, qualifier="owned_by", table=tname,
              schema=ident_of(owned.args.get("db"))[0], bound="qualified")


def create_type(x: Ctx, st: Statement, e: exp.Create) -> None:
    parts = qname(e.this) if isinstance(e.this, exp.Table) else {"name": ident_of(e.this)[0]}
    expr = e.args.get("expression")
    attrs: dict[str, Any] = {**parts, "dialect": x.d}
    if isinstance(expr, exp.DataType) and str(expr.this).endswith("ENUM"):
        attrs["values"] = [v.name for v in expr.expressions if isinstance(v, exp.Literal)][:200]
        x.entity("SQL_ENUM", parts.get("name", "?"), st, None, "enum", attrs)
    else:
        attrs["definition"] = expr_text(x, expr, 300)
        x.entity("SQL_TYPE", parts.get("name", "?"), st, None, "type", attrs)


# ---------------------------------------------------------------------------- routines and triggers (header from the AST; bodies in opaque.py)

def routine_params(x: Ctx, udf: exp.Expression) -> list[dict]:
    out = []
    for p in getattr(udf, "expressions", None) or ():
        if isinstance(p, exp.ColumnDef):
            mode, default = None, None
            for c in p.args.get("constraints") or ():
                k = c.args.get("kind") if isinstance(c, exp.ColumnConstraint) else c
                if type(k).__name__ == "InOutColumnConstraint":
                    mode = "INOUT" if k.args.get("input_") and k.args.get("output") else "OUT" if k.args.get("output") else "IN"
                    if k.args.get("variadic"):
                        mode = "VARIADIC"
                elif type(k).__name__ == "DefaultColumnConstraint":
                    default = expr_text(x, k.this, 60) or "default"
            out.append({k: v for k, v in dict(name=ident_of(p.this)[0], type=expr_text(x, p.args.get("kind"), 60), mode=mode, default=default).items() if v})
        elif isinstance(p, exp.DataType):
            out.append({"type": expr_text(x, p, 60)})
    return out


def create_routine(x: Ctx, st: Statement, e: exp.Create, kind: str) -> None:
    udf = e.this
    t = udf.this if isinstance(udf, exp.UserDefinedFunction) else udf
    parts = qname(t) if isinstance(t, exp.Table) else {"name": ident_of(t)[0]}
    attrs: dict[str, Any] = {**parts, "params": routine_params(x, udf), "or_replace": bool(e.args.get("replace")) or None, "dialect": x.d}
    for p in properties_of(e):
        n = type(p).__name__
        if n == "ReturnsProperty":
            attrs["returns"] = expr_text(x, p.this, 80)
            attrs["returns_table"] = bool(p.args.get("is_table")) or None
        elif n == "LanguageProperty":
            attrs["language"] = (p.this.name if p.this is not None else "").lower() or None
        elif n == "StabilityProperty":
            attrs["volatility"] = (p.this.name if p.this is not None else "").lower() or None
        elif n == "SqlSecurityProperty":
            attrs["security"] = str(p.this).lower()
        elif n == "DeterministicProperty":
            attrs["deterministic"] = True
    sym = x.entity("SQL_FUNCTION" if kind == "FUNCTION" else "SQL_PROCEDURE", parts.get("name", "?"), st, None, kind.lower(), attrs,
                   signature=clip(" ".join(x.source[st.start:st.end].split()), 160))
    body = e.args.get("expression")
    if body is not None:
        from .opaque import analyze_body
        text = body.name if isinstance(body, (exp.Heredoc, exp.Literal)) else None
        if text is not None:
            off = x.source.find(text, st.start, st.end)
            analyze_body(x, st, sym, text, off if off >= 0 else st.start, (attrs.get("language") or ("sql" if x.d != "postgres" else "sql")))
        else:
            a = Analyzer(x, st, sym, body=True)
            a.statement(body) if isinstance(body, exp.Expression) else None


def create_trigger(x: Ctx, st: Statement, e: exp.Create) -> None:
    name, _ = ident_of(e.this)
    tp = None
    for p in properties_of(e):
        if type(p).__name__ == "TriggerProperties":
            tp = p
    if tp is None:
        return
    table = tp.args.get("table")
    parts = qname(table) if table is not None else {}
    events = []
    for ev in tp.args.get("events") or ():
        d = {"event": str(ev.this).upper()}
        if ev.args.get("columns"):
            d["columns"] = [c.name for c in ev.args["columns"]]
        events.append(d)
    execute = tp.args.get("execute")
    fn_node = execute.this if execute is not None else None
    fn_name = fn_node.name if isinstance(fn_node, exp.Anonymous) else (fn_node.name if fn_node is not None else None)
    attrs = {"trigger_name": name, "table": parts.get("name"), "schema": parts.get("schema"), "timing": str(tp.args.get("timing") or "").upper() or None,
             "events": events, "for_each": str(tp.args.get("for_each") or "").upper() or None, "when": expr_text(x, tp.args.get("when"), 200),
             "function": fn_name, "or_replace": bool(e.args.get("replace")) or None, "constraint": bool(tp.args.get("constraint")) or None, "dialect": x.d}
    sym = x.entity("SQL_TRIGGER", name or "trigger", st, None, "trigger", attrs)
    if table is not None:
        x.table_ref(st, table, sym, "trigger_table")
    if fn_name:
        off, fschema = _qualified_after(st, ("EXECUTE",), fn_name)
        x.ref("SQL_TRIGGER_FUNCTION", fn_name, st, None, sym, qualifier="execute", offset=off, schema=fschema,
              args=len(fn_node.expressions) if isinstance(fn_node, exp.Anonymous) else None)
    when = tp.args.get("when")
    if isinstance(when, exp.Expression):
        specials = {"new": parts, "old": parts}
        a = Analyzer(x, st, sym, specials=specials)
        scope = Scope()
        scope.sources[(parts.get("name") or "").lower()] = Source(parts.get("name", ""), "table", parts)
        a.walk_columns(when, scope, root=when, role="trigger_when")
        for ev in tp.args.get("events") or ():
            for c in ev.args.get("columns") or ():
                x.ref("SQL_CONSTRAINT_COLUMN", c.name, st, c.args.get("this"), sym, qualifier="trigger_update_of", table=parts.get("name"),
                      schema=parts.get("schema"))


def _qualified_after(st: Statement, keywords: tuple[str, ...], name: str) -> tuple[Optional[int], Optional[str]]:
    """(offset, schema) of `name` as written after one of `keywords`: `EXECUTE FUNCTION app.f()` -> (offset of f, "app")."""
    toks = st.tokens
    seen = False
    for i, t in enumerate(toks):
        if t.text.upper() in keywords:
            seen = True
            continue
        if seen and t.text.lower() == name.lower():
            schema = toks[i - 2].text.strip('"`') if i >= 2 and toks[i - 1].text == "." else None
            return t.start, schema
    return None, None


def _token_after(st: Statement, keywords: tuple[str, ...], name: str) -> Optional[int]:
    seen = False
    for t in st.tokens:
        if t.text.upper() in keywords:
            seen = True
            continue
        if seen and t.text.lower() == name.lower():
            return t.start
    return None


# ---------------------------------------------------------------------------- ALTER / DROP / others

def alter_actions(x: Ctx, st: Statement, e: exp.Alter, parent: SymbolInfo, tparts: dict) -> list[dict]:
    actions: list[dict] = []
    ordinal = 0
    for a in e.args.get("actions") or ():
        n = type(a).__name__
        if isinstance(a, exp.ColumnDef):
            ordinal += 1
            col = add_column(x, st, parent, tparts, a, 0)
            col.attributes["via"] = "alter"
            actions.append({"action": "add_column", "column": ident_of(a.this)[0]})
        elif isinstance(a, exp.Drop):
            kind = str(a.args.get("kind") or "").upper()
            targets = a.args.get("tables") or ([a.this] if a.this is not None else [])
            for t in targets:
                nm = ident_of(t)[0] if t is not None else None
                if kind == "COLUMN":
                    actions.append({"action": "drop_column", "column": nm, "if_exists": bool(a.args.get("exists")) or None})
                elif kind in ("CONSTRAINT", "FOREIGN KEY", "PRIMARY KEY", "CHECK", "INDEX", "KEY", "UNIQUE"):
                    actions.append({"action": "drop_index" if kind in ("INDEX", "KEY") else "drop_constraint", "name": nm, "kind": kind})
                else:
                    actions.append({"action": "drop", "kind": kind, "name": nm})
        elif isinstance(a, exp.RenameColumn):
            actions.append({"action": "rename_column", "from": a.this.name, "to": a.args["to"].name})
        elif isinstance(a, exp.AlterRename):
            actions.append({"action": "rename_table", "to": qname(a.this) if isinstance(a.this, exp.Table) else {"name": ident_of(a.this)[0]}})
        elif n == "ModifyColumn" and isinstance(a.this, exp.ColumnDef):
            cd = a.this
            old = ident_of(a.args.get("rename_from"))[0] if a.args.get("rename_from") is not None else None
            t = type_info(x, cd.args.get("kind"), st, cd.this)
            if old:
                actions.append({"action": "change_column", "from": old, "to": ident_of(cd.this)[0], "type": t.get("type")})
            else:
                actions.append({"action": "modify_column", "column": ident_of(cd.this)[0], "type": t.get("type")})
        elif isinstance(a, exp.AlterColumn):
            nm = ident_of(a.this)[0]
            dt = a.args.get("dtype")
            if dt is not None:
                actions.append({"action": "alter_column", "column": nm, "type": expr_text(x, dt, 80)})
            elif a.args.get("allow_null") is False:
                actions.append({"action": "alter_column", "column": nm, "change": "set_not_null"})
            elif a.args.get("allow_null") is True:
                actions.append({"action": "alter_column", "column": nm, "change": "drop_not_null"})
            elif a.args.get("drop"):
                actions.append({"action": "alter_column", "column": nm, "change": "drop_default"})
            elif isinstance(a.args.get("default"), exp.Expression):
                actions.append({"action": "alter_column", "column": nm, "change": "set_default", "default": expr_text(x, a.args["default"], 80)})
            else:
                actions.append({"action": "alter_column", "column": nm})
        elif isinstance(a, exp.AddConstraint):
            for c in a.expressions:
                before = len(parent.children)
                add_table_constraint(x, st, parent, tparts, c)
                for new in parent.children[before:]:
                    if new.symbol_type == "SQL_INDEX":
                        actions.append({"action": "add_index", "name": new.attributes.get("index_name")})
                    else:
                        actions.append({"action": "add_constraint", "name": new.attributes.get("constraint_name"),
                                        "constraint_type": new.attributes.get("constraint_type"), "columns": new.attributes.get("columns")})
        elif isinstance(a, (exp.Constraint, exp.PrimaryKey, exp.ForeignKey, exp.UniqueColumnConstraint, exp.CheckColumnConstraint)):
            before = len(parent.children)
            add_table_constraint(x, st, parent, tparts, a)
            for new in parent.children[before:]:
                actions.append({"action": "add_constraint", "name": new.attributes.get("constraint_name"), "constraint_type": new.attributes.get("constraint_type")})
        elif n in ("IndexColumnConstraint",):
            idx = add_inline_index(x, st, parent, tparts, a)
            actions.append({"action": "add_index", "name": idx.attributes.get("index_name")})
        else:
            actions.append({"action": n})
    return actions


def handle_alter(x: Ctx, st: Statement, e: exp.Alter) -> bool:
    kind = str(e.args.get("kind") or "").upper()
    target = e.this
    if kind == "TABLE" and isinstance(target, exp.Table):
        parts = qname(target)
        attrs = {"kind": "alter_table", "object": "table", **parts, "if_exists": bool(e.args.get("exists")) or None, "dialect": x.d,
                 "text": clip(" ".join(x.source[st.start:st.end].split()), 300)}
        sym = x.entity("SQL_STATEMENT", f"ALTER TABLE {parts.get('name')}", st, None, "alter-table", attrs)
        x.table_ref(st, target, sym, "alter")
        sym.attributes["actions"] = alter_actions(x, st, e, sym, parts)[:60]
        return True
    if kind in ("VIEW", "INDEX", "SEQUENCE", "TYPE", "FUNCTION", "SCHEMA", "DATABASE") and target is not None:
        parts = qname(target) if isinstance(target, exp.Table) else {"name": ident_of(target)[0]}
        actions = []
        for a in e.args.get("actions") or ():
            if isinstance(a, exp.AlterRename):
                actions.append({"action": f"rename_{kind.lower()}", "to": qname(a.this) if isinstance(a.this, exp.Table) else {"name": ident_of(a.this)[0]}})
            else:
                actions.append({"action": type(a).__name__})
        x.entity("SQL_STATEMENT", f"ALTER {kind} {parts.get('name')}", st, None, f"alter-{kind.lower()}",
                 {"kind": f"alter_{kind.lower()}", "object": kind.lower(), **parts, "actions": actions, "dialect": x.d})
        return True
    return False


def handle_drop(x: Ctx, st: Statement, e: exp.Drop) -> bool:
    kind = str(e.args.get("kind") or "").upper()
    names = []
    owner_table = None
    targets = list(e.args.get("tables") or []) or ([e.this] if e.this is not None else []) + list(e.args.get("expressions") or [])
    for t in targets:
        if isinstance(t, exp.Table):
            names.append(qname(t))
        elif isinstance(t, exp.UserDefinedFunction):
            names.append(qname(t.this) if isinstance(t.this, exp.Table) else {"name": ident_of(t.this)[0]})
        elif isinstance(t, exp.Expression):
            nm = ident_of(t)[0]
            if nm:
                names.append({"name": nm})
    attrs = {"kind": "drop", "object": kind.lower(), "names": names[:20], "if_exists": bool(e.args.get("exists")) or None,
             "cascade": bool(e.args.get("cascade")) or None, "dialect": x.d, "text": clip(" ".join(x.source[st.start:st.end].split()), 200)}
    on = e.args.get("on")
    if on is not None:
        owner_table = qname(on) if isinstance(on, exp.Table) else None
        attrs["on_table"] = owner_table
    sym = x.entity("SQL_STATEMENT", f"DROP {kind} {names[0].get('name') if names else ''}".strip(), st, None, f"drop-{kind.lower()}", attrs)
    for i, nm in enumerate(names):
        x.ref("SQL_TABLE_REF", nm.get("name", ""), st, None, sym, qualifier="drop", schema=nm.get("schema"), object_kind=kind.lower(),
              offset=_name_offset(x, st, nm.get("name", ""), i))
    return True


def _name_offset(x: Ctx, st: Statement, name: str, nth: int) -> Optional[int]:
    seen = 0
    for t in st.tokens:
        if t.text.strip('"`').lower() == name.lower():
            if seen == nth:
                return t.start
            seen += 1
    return None
