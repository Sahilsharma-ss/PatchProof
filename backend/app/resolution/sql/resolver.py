"""
SqlResolver: what each table, column, function, type and sequence NAMED by a SQL statement denotes, according to the repository's schema history
(model.py). Nothing is executed and nothing exists unless a statement in the repository creates it.

Results (design doc 17, section 6):
  EXACT      the object exists in the schema state at that statement and the name leaves no doubt
  INFERRED   one plausible target under a stated assumption: a schema that is not on the search path (`schema_not_in_search_path`), a search path taken
             as the default (`search_path_assumed`), an object provided by another script (`cross_file_ordering_assumed`), a case-insensitive match the
             dialect may reject (`case_differs`), a column of a table that has derived sources in scope, a column copied by LIKE, a partial file
  AMBIGUOUS  several objects could be meant (two groups define it, several schemas, overloads, an unqualified column present in several tables)
  EXTERNAL   a function or type the repository does not define (database built-in or extension)
  UNRESOLVED with a reason: object_not_found, object_dropped, object_renamed, column_not_found, column_dropped, column_renamed, columns_unknown,
             candidates_incomplete, arity_mismatch, identifier_case_mismatch, wrong_object_type, multiple_schemas

Positions: a reference in a migration sees the migration history up to its own statement; in a script, that script up to its statement and the final
state of the migrations; migrations see scripts in their final state (baseline). Statements of a rolled-back transaction have no effect.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..base import LanguageResolver
from ..layer import FileFacts, LayerView, ReferenceFacts, SymbolFacts
from ..outcomes import Outcome, make_resolution
from ..reference_kinds import kinds_of
from ..types import Candidate, EvidenceBuilder, Resolution
from .model import INF, MYSQL, POSTGRES, STANDARD, Group, Obj, Registry, Rec, SchemaModel, attrs_of, file_attrs, fold

RESOLVER_VERSION = 1

_EXCLUSIVE_ROLES = {"drop", "alter", "rename", "comment", "alter_policy_on", "drop_policy_on", "truncate"}
_CREATING = {"SQL_TABLE", "SQL_VIEW", "SQL_MATERIALIZED_VIEW", "SQL_INDEX", "SQL_FUNCTION", "SQL_PROCEDURE", "SQL_TRIGGER", "SQL_POLICY",
             "SQL_SEQUENCE", "SQL_ENUM", "SQL_TYPE"}


@dataclass
class RefCtx:
    ref: ReferenceFacts
    f: FileFacts
    dialect: str
    own: Optional[Group]
    others: list[Group]
    pos: tuple
    ev: EvidenceBuilder


class SqlResolver(LanguageResolver):
    name = "sql"
    languages = ("sql",)
    version = RESOLVER_VERSION
    handles_imports = False
    handles_references = True
    reference_kinds = kinds_of("sql")

    def __init__(self, view: LayerView):
        super().__init__(view)
        self.model = SchemaModel(view)
        self._top: dict[uuid.UUID, Optional[SymbolFacts]] = {}

    def resolve_imports(self, files=None) -> dict:
        return {}

    # ------------------------------------------------------------------ dependencies the evidence cannot name
    def implicit_dependencies(self) -> dict[uuid.UUID, set[uuid.UUID]]:
        """A file's results depend on the history it is replayed against: every earlier migration, the baseline scripts, and for a script
        the migrations' final state."""
        out: dict[uuid.UUID, set[uuid.UUID]] = {}
        m = self.model
        for g in m.groups:
            for f in g.files:
                deps = {x.file_id for x in g.files if g.file_rank[x.file_id] <= g.file_rank[f.file_id] and x.file_id != f.file_id} if g.migrations else set()
                for o in m.groups:
                    if o is not g:
                        deps |= {x.file_id for x in o.files}
                if deps:
                    out[f.file_id] = deps
        return out

    # ------------------------------------------------------------------ driver
    def resolve_references(self, files: Optional[set[uuid.UUID]] = None) -> dict[uuid.UUID, Resolution]:
        out: dict[uuid.UUID, Resolution] = {}
        own = set(self.reference_kinds)
        for r in self.view.references.values():
            if r.kind not in own or (files is not None and r.file_id not in files):
                continue                                 # another resolver's reference (a view may hold several languages' facts)
            f = self.view.files[r.file_id]
            ev = EvidenceBuilder("schema_lookup")
            ev.consulted(f.path, f.parse_status)
            try:
                out[r.ref_id] = self._one(r, f, ev)
            except Exception as exc:                                       # noqa: BLE001 - one bad reference must not stop the others
                ev2 = EvidenceBuilder("schema_lookup")
                ev2.consulted(f.path, f.parse_status)
                ev2.step("error", type=type(exc).__name__)
                out[r.ref_id] = make_resolution(Outcome("UNRESOLVED", "schema_lookup", reason="unsupported_construct"), ev2)
        return out

    def top_of(self, sym_id: Optional[uuid.UUID]) -> Optional[SymbolFacts]:
        if sym_id is None:
            return None
        if sym_id in self._top:
            return self._top[sym_id]
        s = self.view.symbols.get(sym_id)
        t = s
        while t is not None and t.parent_id is not None and t.parent_id in self.view.symbols:
            t = self.view.symbols[t.parent_id]
        self._top[sym_id] = t
        return t

    def _ctx(self, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> RefCtx:
        dialect = file_attrs(f).get("dialect", STANDARD)
        own, others = self.model.groups_for(f, dialect)
        top = self.top_of(r.source_symbol_id)
        idx = attrs_of(top).get("stmt_index", 0) if top is not None else 0
        inclusive = r.qualifier not in _EXCLUSIVE_ROLES
        pos = self.model.position_of(f, idx, inclusive=inclusive)
        return RefCtx(r, f, dialect, own, others, pos, ev)

    def _consult(self, c: RefCtx) -> None:
        if c.own is not None:
            for x in c.own.files:
                if not c.own.migrations or c.own.file_rank[x.file_id] <= c.own.file_rank.get(c.f.file_id, 0):
                    c.ev.consulted(x.path, x.parse_status)
        for g in c.others:
            for x in g.files:
                c.ev.consulted(x.path, x.parse_status)

    # ------------------------------------------------------------------ embedded SQL (called by the cross-language resolver)
    def resolve_embedded(self, r: ReferenceFacts, f: FileFacts, dialect: str) -> Resolution:
        """A table or column named by a query embedded in another language's file: resolved against the FINAL state of every schema group whose
        dialect is compatible (the host file belongs to none)."""
        ev = EvidenceBuilder("schema_lookup")
        ev.consulted(f.path, f.parse_status)
        others = [g for g in self.model.groups if self.model._group_dialect_ok(g, dialect)]
        c = RefCtx(r, f, dialect, None, others, INF, ev)
        self._consult(c)
        ev.step("embedded_query", host=f.path, dialect=dialect)
        if r.dynamic:
            return make_resolution(Outcome("UNRESOLVED", "dynamic_sql", reason="dynamic_sql"), ev)
        if not self.model.groups:
            ev.step("no_sql_schema_in_repository")
            return make_resolution(Outcome("UNRESOLVED", "no_schema", reason="object_not_found"), ev)
        if r.kind == "EMBEDDED_SQL_TABLE":
            return self._relation_ref(c)
        return self._column_ref(c)

    # ------------------------------------------------------------------ dispatch
    def _one(self, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
        c = self._ctx(r, f, ev)
        self._consult(c)
        x = r.extra
        if r.dynamic:
            ev.step("dynamic", value=r.name[:80])
            return make_resolution(Outcome("UNRESOLVED", "dynamic_sql", reason="dynamic_sql"), ev)
        k = r.kind
        if k in ("SQL_TABLE_REF", "SQL_FOREIGN_KEY"):
            return self._relation_ref(c)
        if k == "SQL_COLUMN_REF":
            return self._column_ref(c)
        if k in ("SQL_FK_COLUMN", "SQL_CONSTRAINT_COLUMN"):
            return self._table_column(c, x.get("table"), x.get("schema"))
        if k in ("SQL_FUNCTION_REF", "SQL_TRIGGER_FUNCTION"):
            return self._function_ref(c)
        if k == "SQL_TYPE_REF":
            return self._simple_ref(c, "type")
        if k == "SQL_SEQUENCE_REF":
            return self._sequence_ref(c)
        ev.step("unsupported_kind", ref_kind=k)
        return make_resolution(Outcome("UNRESOLVED", "unsupported", reason="unsupported_construct"), ev)

    # ------------------------------------------------------------------ locating objects
    def _live(self, g: Group, kind: str, name: str, schema: Optional[str], quoted: bool, dialect: str, pos: tuple,
              schema_quoted: bool = False) -> list[Obj]:
        from .model import REGISTRY_OF
        reg: Registry = getattr(g, REGISTRY_OF[kind])
        nf = fold(name, quoted, dialect)
        out: list[Obj] = []
        if schema:
            o, _ = reg.state(nf, fold(schema, schema_quoted, dialect), pos)
            return [o] if o is not None else []
        for s in reg.schemas_of(nf):
            o, _ = reg.state(nf, s, pos)
            if o is not None:
                out.append(o)
        return out

    def _pick_schema(self, live: list[Obj], g: Group, dialect: str, pos: tuple, schema: Optional[str], ev: EvidenceBuilder
                     ) -> tuple[Optional[Obj], Optional[list[Obj]]]:
        """(chosen, ambiguous candidates) among objects of one name in several schemas."""
        if schema or len(live) <= 1:
            if len(live) == 1 and not schema and dialect == POSTGRES and live[0].schema_fold is not None:
                path = g.path_at(pos)
                folded = [fold(s, False, dialect) for s in (path or ["public"])]
                if live[0].schema_fold not in folded:
                    ev.downgrade("schema_not_in_search_path")
                elif path is None and live[0].schema_fold != "public":
                    ev.downgrade("search_path_assumed")
            return (live[0] if live else None), None
        path = g.path_at(pos)
        names = path if path is not None else (["public"] if dialect == POSTGRES else [])
        for sch in names:
            for o in live:
                if o.schema_fold == fold(sch, False, dialect):
                    if path is None:
                        ev.downgrade("search_path_assumed")
                    return o, None
        return None, live

    def locate(self, c: RefCtx, kind: str, name: str, schema: Optional[str], quoted: bool, schema_quoted: bool = False
               ) -> tuple[Optional[Obj], Optional[Outcome], Optional[Group]]:
        """(object, None, group) when found; (None, failure/ambiguity Outcome, None) otherwise."""
        ev = c.ev
        label = f"{schema + '.' if schema else ''}{name}"
        ev.step("lookup", object=kind, name=label[:100], dialect=c.dialect)
        # own group at the statement's position
        if c.own is not None:
            live = self._live(c.own, kind, name, schema, quoted, c.dialect, c.pos, schema_quoted)
            if live:
                obj, amb = self._pick_schema(live, c.own, c.dialect, c.pos, schema, ev)
                if amb:
                    return None, Outcome("AMBIGUOUS", "several_schemas", reason="multiple_schemas",
                                         candidates=[Candidate(symbol_id=o.sym.symbol_id, reason=o.schema) for o in amb]), None
                self._note_found(c, obj, ev)
                return obj, None, c.own
        # other groups in their final state
        hits: list[tuple[Group, Obj]] = []
        for g in c.others:
            live = self._live(g, kind, name, schema, quoted, c.dialect, INF, schema_quoted)
            if live:
                obj, amb = self._pick_schema(live, g, c.dialect, INF, schema, ev)
                if amb:
                    return None, Outcome("AMBIGUOUS", "several_schemas", reason="multiple_schemas",
                                         candidates=[Candidate(symbol_id=o.sym.symbol_id, reason=o.schema) for o in amb]), None
                hits.append((g, obj))
        if len(hits) == 1:
            g, obj = hits[0]
            if not g.migrations:
                ev.downgrade("cross_file_ordering_assumed")
            self._note_found(c, obj, ev)
            return obj, None, g
        if len(hits) > 1:
            ev.step("several_sources", count=len(hits))
            return None, Outcome("AMBIGUOUS", "several_definitions", reason="multiple_providers",
                                 candidates=[Candidate(symbol_id=o.sym.symbol_id, reason=g.name) for g, o in hits]), None
        return None, self._not_found(c, kind, name, schema, quoted, ev), None

    def _note_found(self, c: RefCtx, obj: Obj, ev: EvidenceBuilder) -> None:
        ev.step("found", file=obj.file.path, line=obj.sym.start_line)
        if obj.redefined:
            ev.caveat("redefined")
        if obj.dialect != c.dialect:
            ev.caveat("dialect_neutral_definition")
        if obj.file.parse_status != "PARSED":
            ev.downgrade("partial_file")

    def _not_found(self, c: RefCtx, kind: str, name: str, schema: Optional[str], quoted: bool, ev: EvidenceBuilder) -> Outcome:
        """Why a name denotes nothing: dropped, renamed, differs by case, or never defined."""
        from .model import REGISTRY_OF
        nf = fold(name, quoted, c.dialect)
        groups = ([c.own] if c.own is not None else []) + c.others
        for g in groups:
            reg: Registry = getattr(g, REGISTRY_OF[kind])
            pos = c.pos if g is c.own else INF
            for rec in reg.all_records(nf):
                if rec.pos <= pos and rec.action == "drop":
                    ev.step("dropped", file=rec.via.qualified_name[-60:] if rec.via else None, line=rec.via.start_line if rec.via else None)
                    if rec.via is not None:
                        ev.consulted(self.view.path_of(rec.via.file_id))
                    return Outcome("UNRESOLVED", "dropped", reason="object_dropped")
                if rec.pos <= pos and rec.action == "rename_out":
                    ev.step("renamed_to", name=rec.detail)
                    return Outcome("UNRESOLVED", "renamed", reason="object_renamed")
        low = name.lower()
        for g in groups:
            reg = getattr(g, REGISTRY_OF[kind])
            for other in reg.names:
                if other != nf and other.lower() == low and c.dialect in (POSTGRES, STANDARD):
                    ev.detail(case_variant=other[:60])
                    return Outcome("UNRESOLVED", "case_differs", reason="identifier_case_mismatch")
        if c.dialect == MYSQL:
            pass                                                              # MySQL names are folded to lower case: nothing else to try
        return Outcome("UNRESOLVED", "not_found", reason="object_not_found")

    # ------------------------------------------------------------------ tables and views
    def _relation_ref(self, c: RefCtx) -> Resolution:
        r, x = c.ref, c.ref.extra
        kind = "table"
        if r.kind == "SQL_TABLE_REF" and r.qualifier == "drop":
            kind = {"index": "index", "function": "routine", "procedure": "routine", "sequence": "sequence", "type": "type", "domain": "type",
                    "schema": "schema", "database": "database", "trigger": "trigger", "policy": "policy"}.get(x.get("object_kind") or "table", "table")
            if kind == "routine":
                return self._function_ref(c)
        obj, fail, g = self.locate(c, kind, r.name, x.get("schema") or None, bool(x.get("quoted")), bool(x.get("schema_quoted")))
        if fail is not None:
            return make_resolution(fail, c.ev)
        if r.kind == "SQL_FOREIGN_KEY" and obj.kind == "view":
            c.ev.step("wrong_type", found="view")
            return make_resolution(Outcome("UNRESOLVED", "foreign_key", reason="wrong_object_type"), c.ev)
        if r.qualifier in ("insert", "update", "delete", "merge_target", "truncate") and obj.kind == "view":
            c.ev.caveat("target_is_a_view")
        return make_resolution(Outcome("LINK", "schema_lookup", symbol_id=obj.sym.symbol_id, member_kind="symbol"), c.ev)

    # ------------------------------------------------------------------ columns
    def column_in(self, c: RefCtx, table: Obj, name: str, quoted: bool, g: Optional[Group]) -> tuple[Optional[Rec], Optional[Outcome]]:
        ev = c.ev
        pos = c.pos if (c.own is not None and table.group is c.own) else INF
        cf = fold(name, quoted, c.dialect)
        live, last = self.model.column_state(table, cf, pos)
        if live is not None:
            return live, None
        if last is not None and last.action == "drop":
            ev.step("column_dropped", via=last.via.start_line if last.via else None)
            return None, Outcome("UNRESOLVED", "column_dropped", reason="column_dropped")
        if last is not None and last.action == "rename_out":
            ev.step("column_renamed_to", name=last.detail)
            return None, Outcome("UNRESOLVED", "column_renamed", reason="column_renamed")
        if not table.columns_known:
            ev.step("columns_unknown", table=table.name)
            return None, Outcome("UNRESOLVED", "columns_unknown", reason="columns_unknown")
        for existing in table.columns:
            if existing != cf and existing.lower() == cf.lower() and c.dialect == POSTGRES:
                return None, Outcome("UNRESOLVED", "case_differs", reason="identifier_case_mismatch")
        ev.step("column_missing", table=table.name)
        return None, Outcome("UNRESOLVED", "column_not_found", reason="column_not_found")

    def _link_column(self, c: RefCtx, table: Obj, rec: Rec, via_table_caveat: Optional[str] = None) -> Resolution:
        sym = rec.via
        if sym is None:
            return make_resolution(Outcome("UNRESOLVED", "no_entity", reason="unsupported_construct"), c.ev)
        c.ev.step("column", table=table.name, line=sym.start_line)
        parent = self.view.symbols.get(sym.parent_id)
        owned = parent is not None and (parent.symbol_id == table.sym.symbol_id or (parent.type == "SQL_STATEMENT" and attrs_of(parent).get("kind") == "alter_table"))
        if sym.type == "SQL_COLUMN" and not owned and table.kind == "table":
            c.ev.downgrade("column_copied_from_another_table")           # LIKE / INHERITS: the column was defined on another table
        if table.file.parse_status != "PARSED":
            c.ev.downgrade("partial_file")
        if via_table_caveat:
            c.ev.downgrade(via_table_caveat)
        return make_resolution(Outcome("LINK", "schema_lookup", symbol_id=sym.symbol_id, member_kind="symbol"), c.ev)

    def _table_column(self, c: RefCtx, table_name: Optional[str], schema: Optional[str]) -> Resolution:
        r = c.ref
        if not table_name:
            return make_resolution(Outcome("UNRESOLVED", "no_table", reason="object_not_found"), c.ev)
        obj, fail, g = self.locate(c, "table", table_name, schema, bool(r.extra.get("table_quoted")), bool(r.extra.get("schema_quoted")))
        if fail is not None:
            return make_resolution(fail, c.ev)
        rec, fail = self.column_in(c, obj, r.name, bool(r.extra.get("quoted")), g)
        if fail is not None:
            return make_resolution(fail, c.ev)
        res = self._link_column(c, obj, rec)
        return res

    def _column_ref(self, c: RefCtx) -> Resolution:
        r, x = c.ref, c.ref.extra
        cands = x.get("candidates")
        if not cands:
            return self._table_column(c, x.get("table"), x.get("schema"))
        known, unknown, found = [], 0, []
        for cand in cands:
            sub_ev = EvidenceBuilder("schema_lookup")
            sub = RefCtx(c.ref, c.f, c.dialect, c.own, c.others, c.pos, sub_ev)
            obj, fail, g = self.locate(sub, "table", cand.get("name", ""), cand.get("schema"), bool(cand.get("quoted")),
                                       bool(cand.get("schema_quoted")))
            if fail is not None or obj is None:
                unknown += 1
                continue
            rec, fail2 = self.column_in(sub, obj, r.name, bool(x.get("quoted")), g)
            if rec is not None:
                found.append((obj, rec))
            elif fail2 is not None and fail2.reason == "columns_unknown":
                unknown += 1
            known.append(obj)
        c.ev.step("candidates", tables=len(cands), with_column=len(found), unknown=unknown)
        if len(found) > 1:
            return make_resolution(Outcome("AMBIGUOUS", "several_tables", reason="ambiguous_column",
                                           candidates=[Candidate(symbol_id=rec.via.symbol_id, reason=obj.name) for obj, rec in found if rec.via]), c.ev)
        if unknown:
            if found:
                c.ev.caveat("other_candidate_tables_unknown")
            return make_resolution(Outcome("UNRESOLVED", "candidates", reason="candidates_incomplete"), c.ev)
        if not found:
            return make_resolution(Outcome("UNRESOLVED", "column_not_found", reason="column_not_found"), c.ev)
        obj, rec = found[0]
        return self._link_column(c, obj, rec, "derived_source_in_scope" if x.get("derived_sources") else None)

    # ------------------------------------------------------------------ functions, types, sequences
    def _function_ref(self, c: RefCtx) -> Resolution:
        r, x = c.ref, c.ref.extra
        schema = x.get("schema")
        live: list[Obj] = []
        sources: list[tuple[Group, list[Obj]]] = []
        if c.own is not None:
            got = self.model.routines_named(c.own, r.name, schema, False, c.dialect, c.pos)
            if got:
                sources.append((c.own, got))
        if not sources:
            for g in c.others:
                got = self.model.routines_named(g, r.name, schema, False, c.dialect, INF)
                if got:
                    sources.append((g, got))
        c.ev.step("lookup", object="routine", name=f"{schema + '.' if schema else ''}{r.name}"[:100], dialect=c.dialect)
        if not sources:
            if r.qualifier == "execute":
                c.ev.caveat("trigger_function_not_in_repository")
            return make_resolution(Outcome("EXTERNAL", "builtin_or_extension",
                                           external={"origin": "database_builtin_or_extension", "name": r.name[:80]}), c.ev)
        if len(sources) > 1:
            return make_resolution(Outcome("AMBIGUOUS", "several_definitions", reason="multiple_providers", candidates=[
                Candidate(symbol_id=o.sym.symbol_id, reason=g.name) for g, objs in sources for o in objs][:20]), c.ev)
        g, objs = sources[0]
        if not g.migrations and g is not c.own:
            c.ev.downgrade("cross_file_ordering_assumed")
        want = x.get("args")
        matching = objs
        if want is not None:
            matching = [o for o in objs if self._accepts(o, want)]
            if not matching:
                c.ev.step("arity", wanted=want, available=sorted({len(o.params) for o in objs}))
                return make_resolution(Outcome("UNRESOLVED", "arity", reason="arity_mismatch"), c.ev)
        if len(matching) > 1:
            return make_resolution(Outcome("AMBIGUOUS", "overloaded", reason="multiple_providers",
                                           candidates=[Candidate(symbol_id=o.sym.symbol_id, reason=f"{len(o.params)} parameter(s)") for o in matching]), c.ev)
        o = matching[0]
        self._note_found(c, o, c.ev)
        if r.kind == "SQL_TRIGGER_FUNCTION" and (attrs_of(o.sym).get("returns") or "").lower() != "trigger" and c.dialect == POSTGRES:
            c.ev.caveat("function_does_not_return_trigger")
        if want is None and len(objs) > 1:
            c.ev.downgrade("overload_not_determined")
        return make_resolution(Outcome("LINK", "schema_lookup", symbol_id=o.sym.symbol_id, member_kind="symbol"), c.ev)

    @staticmethod
    def _accepts(o: Obj, n: int) -> bool:
        ps = [p for p in o.params if p.get("mode") != "OUT"]
        required = sum(1 for p in ps if not p.get("default") and p.get("mode") != "VARIADIC")
        variadic = any(p.get("mode") == "VARIADIC" for p in ps)
        return (required <= n <= len(ps)) or (variadic and n >= required)

    def _simple_ref(self, c: RefCtx, kind: str) -> Resolution:
        r, x = c.ref, c.ref.extra
        obj, fail, g = self.locate(c, kind, r.name, x.get("schema"), False)
        if fail is not None:
            if fail.kind == "UNRESOLVED" and fail.reason == "object_not_found" and self.model.all_extensions:
                c.ev.caveat("extensions_are_created_in_the_repository")
                return make_resolution(Outcome("EXTERNAL", "extension_type", external={"origin": "database_extension", "name": r.name[:80]}), c.ev)
            return make_resolution(fail, c.ev)
        return make_resolution(Outcome("LINK", "schema_lookup", symbol_id=obj.sym.symbol_id, member_kind="symbol"), c.ev)

    def _sequence_ref(self, c: RefCtx) -> Resolution:
        r, x = c.ref, c.ref.extra
        obj, fail, g = self.locate(c, "sequence", r.name, x.get("schema"), False)
        if fail is None:
            return make_resolution(Outcome("LINK", "schema_lookup", symbol_id=obj.sym.symbol_id, member_kind="symbol"), c.ev)
        # SERIAL columns own an implicit sequence named <table>_<column>_seq
        name = r.name
        for sym in self.view.symbols.values():
            a = attrs_of(sym)
            if sym.type == "SQL_COLUMN" and a.get("serial") and f"{a.get('table')}_{sym.name}_seq".lower() == name.lower():
                c.ev.step("serial_implicit_sequence", column=sym.name)
                c.ev.downgrade("implicit_serial_sequence")
                return make_resolution(Outcome("LINK", "serial_sequence", symbol_id=sym.symbol_id, member_kind="symbol"), c.ev)
        return make_resolution(fail, c.ev)
