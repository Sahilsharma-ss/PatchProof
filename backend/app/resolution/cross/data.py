"""ORM mapping resolution of the cross-language resolver: the table and column an explicit mapping names, against the schema model of the SQL resolver."""
from __future__ import annotations

from ..layer import FileFacts, ReferenceFacts
from ..outcomes import Outcome, make_resolution
from ..sql.model import INF
from ..sql.resolver import RefCtx
from ..types import Candidate, EvidenceBuilder, Resolution
from ..web.model import attrs_of


def _ctx(cr, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> RefCtx:
    dialect = "standard"
    others = [g for g in cr.sql.model.groups if cr.sql.model._group_dialect_ok(g, dialect)]
    c = RefCtx(r, f, dialect, None, others, INF, ev)
    cr.sql._consult(c)
    return c


def _tables(cr, c: RefCtx, names: list[str], schema, quoted: bool = False):
    """Every distinct table the candidate names denote: [(Obj, name tried)]."""
    out, seen = [], set()
    for n in names:
        sub = EvidenceBuilder("schema_lookup")
        sub_c = RefCtx(c.ref, c.f, c.dialect, c.own, c.others, c.pos, sub)
        obj, fail, g = cr.sql.locate(sub_c, "table", n, schema, quoted)
        if obj is not None and id(obj) not in seen:
            seen.add(id(obj))
            out.append((obj, n, sub))
    return out


def resolve_mapping(cr, r: ReferenceFacts, f: FileFacts, ev: EvidenceBuilder) -> Resolution:
    x = r.extra
    if not cr.sql.model.groups:
        ev.step("no_sql_schema_in_repository")
        return make_resolution(Outcome("UNRESOLVED", "no_schema", reason="object_not_found"), ev)
    c = _ctx(cr, r, f, ev)
    ev.step("mapping", orm=x.get("orm"), model=x.get("model"), ref_kind=r.kind)
    if r.kind == "ORM_TABLE_MAPPING":
        explicit = bool(x.get("explicit"))
        names = [r.name] if explicit else list(dict.fromkeys(x.get("alternatives") or [r.name]))
        hits = _tables(cr, c, names, x.get("schema"))
        if not hits:
            ev.step("tried", names=names[:4])
            return make_resolution(Outcome("UNRESOLVED", "not_found", reason="object_not_found"), ev)
        if len(hits) > 1:
            return make_resolution(Outcome("AMBIGUOUS", "several_tables", reason="multiple_providers",
                                           candidates=[Candidate(symbol_id=o.sym.symbol_id, reason=n) for o, n, _ in hits]), ev)
        obj, name, sub = hits[0]
        ev.merge(sub)
        if not explicit:
            ev.downgrade("naming_strategy_assumed")
        return make_resolution(Outcome("LINK", "orm_table", symbol_id=obj.sym.symbol_id, member_kind="symbol"), ev)
    # column
    table_names = [x.get("table")] if x.get("table_explicit") else list(dict.fromkeys(_table_alternatives(cr, r, x)))
    hits = _tables(cr, c, [t for t in table_names if t], x.get("schema"))
    if not hits:
        return make_resolution(Outcome("UNRESOLVED", "no_table", reason="object_not_found"), ev)
    if len(hits) > 1:
        return make_resolution(Outcome("AMBIGUOUS", "several_tables", reason="multiple_providers",
                                       candidates=[Candidate(symbol_id=o.sym.symbol_id, reason=n) for o, n, _ in hits]), ev)
    table, tname, sub = hits[0]
    ev.merge(sub)
    explicit = bool(x.get("explicit"))
    names = [r.name] if explicit else list(dict.fromkeys(x.get("alternatives") or [r.name]))
    found, fails = [], []
    for n in names:
        sub_ev = EvidenceBuilder("schema_lookup")
        sub_c = RefCtx(c.ref, c.f, c.dialect, c.own, c.others, c.pos, sub_ev)
        rec, fail = cr.sql.column_in(sub_c, table, n, False, None)
        if rec is not None and rec.via is not None:
            found.append(rec)
        elif fail is not None:
            fails.append((fail, sub_ev))
    if not found:
        ev.step("column_missing", table=table.name)
        if len(fails) == 1:                                          # the one name tried: say why it is gone (dropped, renamed, unknown columns)
            ev.merge(fails[0][1])
            return make_resolution(fails[0][0], ev)
        return make_resolution(Outcome("UNRESOLVED", "column_not_found", reason="column_not_found"), ev)
    if len(found) > 1:
        return make_resolution(Outcome("AMBIGUOUS", "several_columns", reason="ambiguous_column",
                                       candidates=[Candidate(symbol_id=r2.via.symbol_id) for r2 in found]), ev)
    if not (explicit and x.get("table_explicit")):
        ev.downgrade("name_taken_from_the_model")                 # the field name, or a naming strategy, supplied part of the mapping
    return make_resolution(Outcome("LINK", "orm_column", symbol_id=found[0].via.symbol_id, member_kind="symbol"), ev)


def _table_alternatives(cr, r: ReferenceFacts, x: dict) -> list[str]:
    """An implicit table name: the table mapping of the same class (same owner) lists the plausible names."""
    for other in cr.view.references_by_file.get(r.file_id, ()):
        if other.kind == "ORM_TABLE_MAPPING" and other.source_symbol_id == r.source_symbol_id and other.extra.get("model") == x.get("model"):
            return list(other.extra.get("alternatives") or [other.name])
    return [x.get("table")]
