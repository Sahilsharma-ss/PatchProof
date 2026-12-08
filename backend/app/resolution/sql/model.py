"""
The schema model: a static replay of the repository's DDL, never a database.

Statements are replayed in a defined order and every object keeps its HISTORY (created, renamed, dropped), so a reference is resolved against the schema as
it was AT that statement, not against whatever the last statement left:

  * Files that are migrations (by path convention or markers, extractor attribute `migration`) form ONE group, ordered by their order key
    (Flyway version, timestamp, number, path). A `down` migration, and the part of a file after a `down` marker, is never applied.
  * Every other SQL file (a schema dump, a query file, a seed) is a SCRIPT: its own group, replayed in statement order.
  * A reference sees its own group at its own position; other groups are seen in their FINAL state. An object provided by two groups is
    ambiguous; one provided by another script group is INFERRED (the order between scripts is unknown).
  * Statements of a transaction that is rolled back, and statements after a `migrate:down` marker, have no effect.
  * Dialects do not mix: a PostgreSQL file never satisfies a MySQL reference (the standard dialect is compatible with both).

Names: schema-qualified, folded per dialect (`dialects.fold`), unqualified names use the `search_path` in force (PostgreSQL; default `public`) or the
current database (MySQL `USE`). Nothing exists unless a statement in the repository says so.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from ..layer import FileFacts, LayerView, SymbolFacts

STANDARD, MYSQL, POSTGRES = "standard", "mysql", "postgres"
INF = (10 ** 9, 10 ** 9, 10 ** 9)


def fold(name: Optional[str], quoted: bool, dialect: str) -> Optional[str]:
    """Same rules as the extractor (see app/services/parser/extractors/sql/dialects.py): a resolver does not import the extractor."""
    if name is None:
        return None
    if dialect == POSTGRES:
        return name if quoted else name.lower()
    if dialect == MYSQL:
        return name.lower()
    return name if quoted else name.lower()


def compatible(a: str, b: str) -> bool:
    return a == b or STANDARD in (a, b)


def attrs_of(s: SymbolFacts) -> dict:
    a = s.extra.get("attrs") if isinstance(s.extra, dict) else None
    return a if isinstance(a, dict) else {}


def file_attrs(f: FileFacts) -> dict:
    a = f.extra.get("attrs") if isinstance(f.extra, dict) else None
    return a if isinstance(a, dict) else {}


Pos = tuple          # (file rank in its group, statement index, sub)


@dataclass
class Rec:
    pos: Pos
    action: str                  # create | drop | rename_in | rename_out
    obj: "Obj"
    via: Optional[SymbolFacts] = None
    detail: Optional[str] = None


@dataclass
class Obj:
    kind: str                    # table | view | routine | sequence | type | schema | database | policy | trigger | index
    sym: SymbolFacts
    name: str
    name_fold: str
    schema: Optional[str]
    schema_fold: Optional[str]
    dialect: str
    group: "Group"
    file: FileFacts
    columns: dict = field(default_factory=dict)             # col_fold -> list[Rec]
    column_order: list = field(default_factory=list)
    constraints: list = field(default_factory=list)         # (pos, SymbolFacts) added; dropped ones listed in dropped_constraints
    dropped_constraints: list = field(default_factory=list)  # (pos, name)
    rls: list = field(default_factory=list)                  # (pos, mode)
    columns_known: bool = True
    redefined: bool = False
    params: tuple = ()
    depends_on: tuple = ()
    owner_table: Optional[str] = None
    orig_name_fold: str = ""                                 # the folded name at creation (a rename changes `name_fold`)

    def __post_init__(self) -> None:
        self.orig_name_fold = self.name_fold


class Registry:
    """name_fold -> schema_fold -> [Rec] (chronological)."""

    def __init__(self) -> None:
        self.names: dict[str, dict[Optional[str], list[Rec]]] = {}

    def add(self, name_fold: str, schema_fold: Optional[str], rec: Rec) -> None:
        self.names.setdefault(name_fold, {}).setdefault(schema_fold, []).append(rec)

    def state(self, name_fold: str, schema_fold: Optional[str], at: Pos) -> tuple[Optional[Obj], Optional[Rec]]:
        """(live object or None, last record at or before `at`)."""
        recs = self.names.get(name_fold, {}).get(schema_fold, [])
        last = None
        for r in recs:
            if r.pos <= at:
                last = r
            else:
                break
        if last is not None and last.action in ("create", "rename_in"):
            return last.obj, last
        return None, last

    def schemas_of(self, name_fold: str) -> list[Optional[str]]:
        return list(self.names.get(name_fold, {}))

    def all_records(self, name_fold: str) -> list[Rec]:
        return [r for recs in self.names.get(name_fold, {}).values() for r in recs]


@dataclass
class Group:
    name: str
    migrations: bool
    files: list[FileFacts] = field(default_factory=list)
    relations: Registry = field(default_factory=Registry)       # tables and views share a namespace
    routines: Registry = field(default_factory=Registry)         # keyed by name#signature (overloads are distinct objects)
    routine_keys: dict = field(default_factory=dict)             # name_fold -> {signature keys}
    sequences: Registry = field(default_factory=Registry)
    types: Registry = field(default_factory=Registry)
    schemas: Registry = field(default_factory=Registry)
    databases: Registry = field(default_factory=Registry)
    indexes: Registry = field(default_factory=Registry)
    triggers: Registry = field(default_factory=Registry)
    policies: Registry = field(default_factory=Registry)
    search_path: list = field(default_factory=list)             # [(pos, schemas)]
    current_db: list = field(default_factory=list)              # [(pos, database)]
    file_rank: dict = field(default_factory=dict)               # file_id -> rank
    extensions: list = field(default_factory=list)

    def path_at(self, at: Pos) -> Optional[list]:
        cur = None
        for p, schemas in self.search_path:
            if p <= at:
                cur = schemas
        return cur

    def db_at(self, at: Pos) -> Optional[str]:
        cur = None
        for p, d in self.current_db:
            if p <= at:
                cur = d
        return cur


REGISTRY_OF = {"table": "relations", "view": "relations", "routine": "routines", "sequence": "sequences", "type": "types", "schema": "schemas",
               "database": "databases", "index": "indexes", "trigger": "triggers", "policy": "policies"}


class SchemaModel:
    def __init__(self, view: LayerView):
        self.view = view
        self.groups: list[Group] = []
        self.group_of_file: dict[uuid.UUID, Group] = {}
        self.file_of: dict[uuid.UUID, FileFacts] = {}
        self.parent_of: dict[uuid.UUID, Optional[SymbolFacts]] = {}
        self.children_of: dict[uuid.UUID, list[SymbolFacts]] = {}
        self.all_extensions = False
        self._build()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        files = [f for f in self.view.files.values() if f.language == "sql"]
        migrations, scripts = [], []
        for f in files:
            mig = file_attrs(f).get("migration")
            if mig and mig.get("direction") == "down":
                continue                                           # never applied
            (migrations if mig else scripts).append((f, mig))
        migrations.sort(key=lambda fm: (tuple(fm[1].get("order_key") or [9]), fm[0].path))
        scripts.sort(key=lambda fm: fm[0].path)
        if migrations:
            g = Group("migrations", True)
            for rank, (f, _) in enumerate(migrations):
                g.files.append(f)
                g.file_rank[f.file_id] = rank
                self.group_of_file[f.file_id] = g
            self.groups.append(g)
        for f, _ in scripts:
            g = Group(f.path, False)
            g.files.append(f)
            g.file_rank[f.file_id] = 0
            self.group_of_file[f.file_id] = g
            self.groups.append(g)
        for s in self.view.symbols.values():
            self.children_of.setdefault(s.parent_id, []).append(s) if s.parent_id is not None else None
        for ch in self.children_of.values():
            ch.sort(key=lambda s: (s.start_line, attrs_of(s).get("column", 0), s.qualified_name))
        for g in self.groups:
            for f in g.files:
                self._replay_file(g, f)
        for g in self.groups:
            if g.extensions:
                self.all_extensions = True

    def _top(self, f: FileFacts) -> list[SymbolFacts]:
        out = [s for s in self.view.symbols_by_file.get(f.file_id, ()) if s.parent_id is None]
        out.sort(key=lambda s: (attrs_of(s).get("stmt_index", 0), s.start_line, s.qualified_name))
        return out

    def _replay_file(self, g: Group, f: FileFacts) -> None:
        dialect = file_attrs(f).get("dialect", STANDARD)
        rank = g.file_rank[f.file_id]
        for e in self._top(f):
            a = attrs_of(e)
            if a.get("tx_outcome") == "rolled_back" or a.get("migration_section") == "down":
                continue
            pos = (rank, a.get("stmt_index", 0), 0)
            self._apply(g, f, dialect, e, a, pos)

    # ------------------------------------------------------------------ helpers
    def _canonical_schema(self, g: Group, dialect: str, a: dict, pos: Pos) -> tuple[Optional[str], Optional[str]]:
        """(display, folded) schema of a new object: the explicit one, else the current default (search_path[0] / current database)."""
        schema = a.get("schema")
        if schema:
            return schema, fold(schema, bool(a.get("schema_quoted")), dialect)
        if dialect == POSTGRES:
            path = g.path_at(pos) or ["public"]
            first = path[0] if path and path[0] != "$user" else (path[1] if len(path) > 1 else "public")
            return first, fold(first, False, POSTGRES)
        if dialect == MYSQL:
            db = a.get("database") or g.db_at(pos)
            return db, fold(db, False, MYSQL) if db else None
        return None, None

    def _obj(self, g, f, dialect, e, a, kind, pos, name=None) -> Obj:
        nm = name or a.get("name") or e.name
        sd, sf = self._canonical_schema(g, dialect, a, pos)
        return Obj(kind, e, nm, fold(nm, bool(a.get("quoted")), dialect), sd, sf, dialect, g, f)

    def _register(self, g: Group, kind: str, obj: Obj, pos: Pos, via: Optional[SymbolFacts] = None, *, replace: bool = False,
                  if_not_exists: bool = False, action: str = "create") -> bool:
        reg: Registry = getattr(g, REGISTRY_OF[kind])
        live, _ = reg.state(obj.name_fold, obj.schema_fold, pos)
        if live is not None and if_not_exists and not replace:
            return False
        if live is not None and not replace:
            obj.redefined = True
        reg.add(obj.name_fold, obj.schema_fold, Rec(pos, action, obj, via))
        return True

    def _find(self, g: Group, kind: str, name: str, schema: Optional[str], quoted: bool, dialect: str, pos: Pos, schema_quoted: bool = False
              ) -> Optional[Obj]:
        reg: Registry = getattr(g, REGISTRY_OF[kind])
        nf = fold(name, quoted, dialect)
        sf = fold(schema, schema_quoted, dialect) if schema else None
        if schema:
            obj, _ = reg.state(nf, sf, pos)
            return obj
        live = []
        for s in reg.schemas_of(nf):
            o, _ = reg.state(nf, s, pos)
            if o is not None:
                live.append(o)
        if not live:
            return None
        if len(live) == 1:
            return live[0]
        path = g.path_at(pos) or (["public"] if dialect == POSTGRES else [])
        for sch in path:
            for o in live:
                if o.schema_fold == fold(sch, False, dialect):
                    return o
        return live[0]

    def table_columns(self, table: Obj) -> dict:
        return table.columns

    # ------------------------------------------------------------------ applying one statement
    def _apply(self, g: Group, f: FileFacts, dialect: str, e: SymbolFacts, a: dict, pos: Pos) -> None:
        t = e.type
        if t == "SQL_TABLE":
            self._create_table(g, f, dialect, e, a, pos)
        elif t in ("SQL_VIEW", "SQL_MATERIALIZED_VIEW"):
            o = self._obj(g, f, dialect, e, a, "view", pos)
            o.depends_on = tuple(a.get("depends_on") or ())
            cols = a.get("columns") or a.get("output_columns")
            o.columns_known = bool(cols)
            for i, c in enumerate(cols or ()):
                o.columns[fold(c, False, dialect)] = [Rec(pos, "create", o, e, c)]
                o.column_order.append(c)
            self._register(g, "view", o, pos, replace=bool(a.get("or_replace")), if_not_exists=bool(a.get("if_not_exists")))
        elif t == "SQL_INDEX":
            self._create_index(g, f, dialect, e, a, pos)
        elif t in ("SQL_FUNCTION", "SQL_PROCEDURE"):
            o = self._obj(g, f, dialect, e, a, "routine", pos)
            o.params = tuple(a.get("params") or ())
            sig = ",".join((p.get("type") or "").lower() for p in o.params if p.get("mode") != "OUT")
            key = f"{o.name_fold}#{sig}"
            g.routine_keys.setdefault(o.name_fold, set()).add(key)
            live, _ = g.routines.state(key, o.schema_fold, pos)
            if live is not None and a.get("if_not_exists"):
                return
            if live is not None and not a.get("or_replace"):
                o.redefined = True
            g.routines.add(key, o.schema_fold, Rec(pos, "create", o, e))
        elif t == "SQL_SEQUENCE":
            self._register(g, "sequence", self._obj(g, f, dialect, e, a, "sequence", pos), pos)
        elif t in ("SQL_ENUM", "SQL_TYPE"):
            self._register(g, "type", self._obj(g, f, dialect, e, a, "type", pos), pos)
        elif t == "SQL_SCHEMA":
            o = self._obj(g, f, dialect, e, a, "schema", pos)
            o.schema, o.schema_fold = None, None
            self._register(g, "schema", o, pos, if_not_exists=bool(a.get("if_not_exists")))
        elif t == "SQL_DATABASE":
            o = self._obj(g, f, dialect, e, a, "database", pos)
            o.schema, o.schema_fold = None, None
            self._register(g, "database", o, pos, if_not_exists=bool(a.get("if_not_exists")))
        elif t == "SQL_TRIGGER":
            o = self._obj(g, f, dialect, e, a, "trigger", pos, a.get("trigger_name"))
            o.owner_table = a.get("table")
            self._register(g, "trigger", o, pos, replace=bool(a.get("or_replace")))
        elif t == "SQL_POLICY":
            o = self._obj(g, f, dialect, e, a, "policy", pos, a.get("policy_name"))
            o.owner_table = a.get("table")
            self._register(g, "policy", o, pos)
        elif t == "SQL_STATEMENT":
            self._statement(g, f, dialect, e, a, pos)

    def _create_table(self, g, f, dialect, e, a, pos) -> None:
        o = self._obj(g, f, dialect, e, a, "table", pos)
        o.columns_known = bool(a.get("columns_known", True))
        ch = self.children_of.get(e.symbol_id, [])
        like = a.get("like")
        if like:
            src = self._find(g, "table", like.get("name", ""), like.get("schema"), bool(like.get("quoted")), dialect, pos)
            o.columns_known = bool(src is not None and src.columns_known)
            if src is not None and src.columns_known:
                for cf in src.columns:
                    live = self._live_column(src, cf, pos)
                    if live is not None:
                        o.columns[cf] = [Rec(pos, "create", o, live.via, live.detail)]
                        o.column_order.append(live.detail or cf)
        inherits = a.get("inherits") or []
        if inherits:
            ok = True
            for inh in inherits:
                src = self._find(g, "table", inh, None, False, dialect, pos)
                if src is None or not src.columns_known:
                    ok = False
                    continue
                for cf in src.columns:
                    live = self._live_column(src, cf, pos)
                    if live is not None and cf not in o.columns:
                        o.columns[cf] = [Rec(pos, "create", o, live.via, live.detail)]
                        o.column_order.append(live.detail or cf)
            o.columns_known = ok and bool(a.get("own_columns_known", True))
        for c in ch:
            ca = attrs_of(c)
            if c.type == "SQL_COLUMN":
                cf = fold(c.name, bool(ca.get("quoted")), dialect)
                o.columns[cf] = [Rec(pos, "create", o, c, c.name)]
                if c.name not in o.column_order:
                    o.column_order.append(c.name)
            elif c.type in ("SQL_CONSTRAINT", "SQL_INDEX"):
                o.constraints.append((pos, c))
        if a.get("as_select"):
            o.columns_known = False
        self._register(g, "table", o, pos, replace=bool(a.get("or_replace")), if_not_exists=bool(a.get("if_not_exists")))
        for c in ch:
            if c.type == "SQL_INDEX":
                ia = attrs_of(c)
                if ia.get("index_name"):
                    io = Obj("index", c, ia["index_name"], fold(ia["index_name"], False, dialect), o.schema, o.schema_fold, dialect, g, f)
                    io.owner_table = o.name
                    self._register(g, "index", io, pos)

    def _live_column(self, t: Obj, cf: str, pos: Pos) -> Optional[Rec]:
        recs = t.columns.get(cf, [])
        last = None
        for r in recs:
            if r.pos <= pos:
                last = r
            else:
                break
        return last if last is not None and last.action in ("create", "rename_in") else None

    def column_state(self, t: Obj, cf: str, pos: Pos) -> tuple[Optional[Rec], Optional[Rec]]:
        recs = t.columns.get(cf, [])
        last = None
        for r in recs:
            if r.pos <= pos:
                last = r
            else:
                break
        if last is not None and last.action in ("create", "rename_in"):
            return last, last
        return None, last

    def _create_index(self, g, f, dialect, e, a, pos) -> None:
        name = a.get("index_name")
        if name:
            o = Obj("index", e, name, fold(name, False, dialect), None, None, dialect, g, f)
            t = self._find(g, "table", a.get("table", ""), a.get("schema"), False, dialect, pos)
            o.schema, o.schema_fold = (t.schema, t.schema_fold) if t is not None else (a.get("schema"), fold(a.get("schema"), False, dialect) if a.get("schema") else None)
            o.owner_table = a.get("table")
            self._register(g, "index", o, pos, if_not_exists=bool(a.get("if_not_exists")))
        t = self._find(g, "table", a.get("table", ""), a.get("schema"), False, dialect, pos)
        if t is not None:
            t.constraints.append((pos, e))

    def _statement(self, g, f, dialect, e, a, pos) -> None:
        kind = a.get("kind")
        if kind == "alter_table":
            self._alter_table(g, f, dialect, e, a, pos)
        elif kind == "drop":
            self._drop(g, f, dialect, e, a, pos)
        elif kind == "rename_table":
            for act in a.get("actions") or ():
                if act.get("action") == "rename_table" and act.get("table"):
                    self._rename_relation(g, f, dialect, e, act["table"], act["to"], pos)
        elif kind == "set_search_path":
            g.search_path.append((pos, list(a.get("schemas") or [])))
        elif kind == "use_database":
            g.current_db.append((pos, a.get("database")))
        elif kind == "create_extension":
            g.extensions.append(a.get("name"))
        elif kind == "alter_view" or kind == "alter_index" or kind == "alter_sequence" or kind == "alter_type":
            for act in a.get("actions") or ():
                if act.get("action", "").startswith("rename_") and act.get("to"):
                    reg_kind = {"alter_view": "table", "alter_index": "index", "alter_sequence": "sequence", "alter_type": "type"}[kind]
                    self._rename_generic(g, dialect, reg_kind, a.get("name"), a.get("schema"), bool(a.get("quoted")), act["to"], pos, e)

    def _rename_relation(self, g, f, dialect, via, src: dict, dst: dict, pos) -> None:
        o = self._find(g, "table", src.get("name", ""), src.get("schema"), bool(src.get("quoted")), dialect, pos)
        if o is None:
            return
        new_name = dst.get("name")
        reg = g.relations
        reg.add(o.name_fold, o.schema_fold, Rec(pos, "rename_out", o, via, new_name))
        o.name, o.name_fold = new_name, fold(new_name, bool(dst.get("quoted")), dialect)
        if dst.get("schema"):
            o.schema, o.schema_fold = dst["schema"], fold(dst["schema"], False, dialect)
        reg.add(o.name_fold, o.schema_fold, Rec(pos, "rename_in", o, via, src.get("name")))

    def _rename_generic(self, g, dialect, kind, name, schema, quoted, dst, pos, via) -> None:
        o = self._find(g, kind, name or "", schema, quoted, dialect, pos)
        if o is None:
            return
        reg = getattr(g, REGISTRY_OF[kind])
        reg.add(o.name_fold, o.schema_fold, Rec(pos, "rename_out", o, via, dst.get("name")))
        o.name, o.name_fold = dst.get("name"), fold(dst.get("name"), bool(dst.get("quoted")), dialect)
        reg.add(o.name_fold, o.schema_fold, Rec(pos, "rename_in", o, via, name))

    def _alter_table(self, g, f, dialect, e, a, pos) -> None:
        t = self._find(g, "table", a.get("name", ""), a.get("schema"), bool(a.get("quoted")), dialect, pos)
        if t is None:
            t = self._find(g, "view", a.get("name", ""), a.get("schema"), False, dialect, pos) if False else None
        actions = a.get("actions") or []
        kids = list(self.children_of.get(e.symbol_id, []))
        cols = [c for c in kids if c.type == "SQL_COLUMN"]
        cons = [c for c in kids if c.type in ("SQL_CONSTRAINT", "SQL_INDEX")]
        ci = ki = 0
        for act in actions:
            kind = act.get("action")
            if t is None:
                if kind == "add_column":
                    ci += 1
                elif kind in ("add_constraint", "add_index"):
                    ki += 1
                continue
            if kind == "add_column":
                c = cols[ci] if ci < len(cols) else None
                ci += 1
                if c is not None:
                    cf = fold(c.name, bool(attrs_of(c).get("quoted")), dialect)
                    t.columns.setdefault(cf, []).append(Rec(pos, "create", t, c, c.name))
                    if c.name not in t.column_order:
                        t.column_order.append(c.name)
            elif kind == "drop_column":
                cf = fold(act.get("column"), False, dialect)
                t.columns.setdefault(cf, []).append(Rec(pos, "drop", t, e, act.get("column")))
            elif kind == "rename_column":
                old, new = fold(act.get("from"), False, dialect), fold(act.get("to"), False, dialect)
                live = self._live_column(t, old, pos)
                src_sym = live.via if live is not None else None
                t.columns.setdefault(old, []).append(Rec(pos, "rename_out", t, e, act.get("to")))
                t.columns.setdefault(new, []).append(Rec(pos, "rename_in", t, src_sym or e, act.get("from")))
            elif kind == "change_column":
                old, new = fold(act.get("from"), False, dialect), fold(act.get("to"), False, dialect)
                live = self._live_column(t, old, pos)
                src_sym = live.via if live is not None else None
                if old != new:
                    t.columns.setdefault(old, []).append(Rec(pos, "rename_out", t, e, act.get("to")))
                    t.columns.setdefault(new, []).append(Rec(pos, "rename_in", t, src_sym or e, act.get("from")))
            elif kind in ("add_constraint", "add_index"):
                c = cons[ki] if ki < len(cons) else None
                ki += 1
                if c is not None:
                    t.constraints.append((pos, c))
                    if c.type == "SQL_INDEX" and attrs_of(c).get("index_name"):
                        nm = attrs_of(c)["index_name"]
                        io = Obj("index", c, nm, fold(nm, False, dialect), t.schema, t.schema_fold, dialect, g, f)
                        io.owner_table = t.name
                        self._register(g, "index", io, pos)
            elif kind in ("drop_constraint", "drop_index"):
                t.dropped_constraints.append((pos, act.get("name")))
                if kind == "drop_index" and act.get("name"):
                    io = self._find(g, "index", act["name"], None, False, dialect, pos)
                    if io is not None:
                        g.indexes.add(io.name_fold, io.schema_fold, Rec(pos, "drop", io, e))
            elif kind == "rename_table":
                self._rename_relation(g, f, dialect, e, {"name": t.name, "schema": t.schema, "quoted": False}, act["to"], pos)
            elif kind == "row_level_security":
                t.rls.append((pos, act.get("mode")))

    def _drop(self, g, f, dialect, e, a, pos) -> None:
        obj_kind = a.get("object") or ""
        kind = {"table": "table", "view": "table", "materialized view": "table", "index": "index", "function": "routine", "procedure": "routine",
                "sequence": "sequence", "type": "type", "domain": "type", "schema": "schema", "database": "database", "trigger": "trigger",
                "policy": "policy"}.get(obj_kind)
        if kind is None:
            return
        for nm in a.get("names") or ():
            o = self._find(g, kind, nm.get("name", ""), nm.get("schema"), bool(nm.get("quoted")), dialect, pos)
            if kind in ("trigger", "policy") and o is None and a.get("on_table"):
                o = self._find(g, kind, nm.get("name", ""), None, False, dialect, pos)
            if o is None:
                continue
            reg = getattr(g, REGISTRY_OF[o.kind if o.kind in REGISTRY_OF else kind])
            reg.add(o.name_fold, o.schema_fold, Rec(pos, "drop", o, e))
            if o.kind == "table":
                for reg2, key in ((g.triggers, "trigger"), (g.policies, "policy"), (g.indexes, "index")):
                    for nf, by_schema in list(reg2.names.items()):
                        for sf, recs in list(by_schema.items()):
                            last = recs[-1]
                            if last.action in ("create", "rename_in") and last.obj.owner_table is not None and fold(last.obj.owner_table, False, dialect) == o.name_fold:
                                reg2.add(nf, sf, Rec(pos, "drop", last.obj, e, "with table"))
                if a.get("cascade"):
                    for nf, by_schema in list(g.relations.names.items()):
                        for sf, recs in list(by_schema.items()):
                            last = recs[-1]
                            if last.action in ("create", "rename_in") and last.obj.kind == "view" and o.name in last.obj.depends_on:
                                g.relations.add(nf, sf, Rec(pos, "drop", last.obj, e, "cascade"))

    def routines_named(self, g: Group, name: str, schema: Optional[str], quoted: bool, dialect: str, pos: Pos) -> list[Obj]:
        """Live overloads of a routine at `pos` (schema-qualified, or any schema when unqualified)."""
        nf = fold(name, quoted, dialect)
        sf = fold(schema, False, dialect) if schema else None
        out = []
        for key in g.routine_keys.get(nf, ()):
            for s in g.routines.schemas_of(key):
                if sf is not None and s != sf:
                    continue
                o, _ = g.routines.state(key, s, pos)
                if o is not None:
                    out.append(o)
        return out

    # ------------------------------------------------------------------ lookup for the resolver
    def groups_for(self, f: FileFacts, dialect: str) -> tuple[Optional[Group], list[Group]]:
        own = self.group_of_file.get(f.file_id)
        others = [g for g in self.groups if g is not own and self._group_dialect_ok(g, dialect)]
        return own, others

    def _group_dialect_ok(self, g: Group, dialect: str) -> bool:
        for f in g.files:
            d = file_attrs(f).get("dialect", STANDARD)
            if compatible(d, dialect):
                return True
        return False

    def position_of(self, f: FileFacts, stmt_index: int, *, inclusive: bool) -> Pos:
        g = self.group_of_file.get(f.file_id)
        rank = g.file_rank[f.file_id] if g is not None else 0
        return (rank, stmt_index, 0 if inclusive else -1)
