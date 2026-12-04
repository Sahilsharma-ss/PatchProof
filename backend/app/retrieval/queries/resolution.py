"""
Resolved relationships: callers, possible callers, callees, class hierarchy, file dependencies and the evidence behind a
reference. Built only from stored resolver results (EXACT / INFERRED with a target); names are never matched. Every query
is scoped by repository AND snapshot through the files on BOTH ends of a relationship.
"""
from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy import Integer, and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from database.models.file import File
from database.models.function_call import FunctionCall
from database.models.import_model import Import
from database.models.reference_candidate import ReferenceCandidate
from database.models.relationship import Relationship
from database.models.symbol import Symbol
from database.models.unresolved_reference import UnresolvedReference

from .. import limits
from ..errors import InvalidArgument, NotFound
from ..pagination import make_page
from ..paths import normalize_dir_path, normalize_file_path
from ..schemas import (AmbiguousImport, BaseEntry, CalleeTarget, CalleesResult, CallersResult, EvidenceTarget,
                       ExternalCallee, ExternalDependency, FileDependenciesResult, FileDependency,
                       FileDependentsResult, HierarchyCoverage, HierarchyResult, PageInfo, ParseQuality, PossibleCall,
                       PossibleCallersResult, ReferenceCoverage, ReferenceEvidence, ResolutionCoverage, ResolvedCall,
                       SymbolRef)
from ..scope import SnapshotScope
from .files import _in_directory
from .symbols import parse_symbol_id

RESOLVED = ("EXACT", "INFERRED")
INCOMPLETE_REASONS = ("partial_file", "module_failed", "module_incomplete")


# ------------------------------------------------------------------------------ helpers

def _ref(sym: Symbol, path: str) -> SymbolRef:
    return SymbolRef(symbol_id=str(sym.symbol_id), qualified_name=sym.qualified_name, type=sym.symbol_type,
                     file_path=path, start_line=sym.start_line)


def _symbol(db: Session, scope: SnapshotScope, symbol_id) -> tuple[Symbol, str]:
    """The symbol, if it exists in THIS snapshot of THIS repository. Anything else is NotFound."""
    sid = parse_symbol_id(symbol_id)
    row = db.execute(
        select(Symbol, File.file_path)
        .join(File, and_(File.repo_id == Symbol.repo_id, File.file_id == Symbol.file_id))
        .where(Symbol.repo_id == scope.repo_id, Symbol.symbol_id == sid, File.repo_id == scope.repo_id,
               File.snapshot_id == scope.snapshot_id)).first()
    if row is None:
        raise NotFound("Symbol not found.")
    return row[0], row[1]


def _file(db: Session, scope: SnapshotScope, path: str) -> File:
    norm = normalize_file_path(path)
    f = db.scalar(select(File).where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id,
                                     File.file_path == norm))
    if f is None:
        raise NotFound("File not found.")
    return f


def _caveats(evidence) -> list[str]:
    c = evidence.get("caveats") if isinstance(evidence, dict) else None
    return [str(x)[:60] for x in c[: limits.CAVEATS_SHOWN]] if isinstance(c, list) else []


def _column(call: FunctionCall) -> Optional[int]:
    x = call.extra if isinstance(call.extra, dict) else {}
    v = x.get("column")
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _callee_expr(call: FunctionCall) -> Optional[str]:
    x = call.extra if isinstance(call.extra, dict) else {}
    v = x.get("callee_expr")
    return v[: limits.CALL_NAME_MAX_CHARS] if isinstance(v, str) else None


def _caller_ref(sym_row) -> Optional[SymbolRef]:
    sid, qn, typ, start, path = sym_row
    return None if sid is None else SymbolRef(symbol_id=str(sid), qualified_name=qn, type=typ, file_path=path, start_line=start)


def _call_rows(scope: SnapshotScope):
    """Calls whose SOURCE file is in the scope, with the file and the source symbol. Every call query starts here."""
    caller = aliased(Symbol)
    cf = aliased(File)
    q = (select(FunctionCall, cf.file_path, cf.parse_status, cf.parse_error, cf.is_test,
                caller.symbol_id, caller.qualified_name, caller.symbol_type, caller.start_line, cf.file_path)
         .join(cf, and_(cf.repo_id == FunctionCall.repo_id, cf.file_id == FunctionCall.source_file_id))
         .outerjoin(caller, and_(caller.repo_id == FunctionCall.repo_id, caller.symbol_id == FunctionCall.source_symbol_id))
         .where(FunctionCall.repo_id == scope.repo_id, cf.repo_id == scope.repo_id, cf.snapshot_id == scope.snapshot_id))
    return q, cf


def _order(cf):
    return (cf.file_path, FunctionCall.line_number.asc().nulls_last(),
            func.coalesce(FunctionCall.extra["column"].astext.cast(Integer), 0), FunctionCall.call_id)


def _related(db: Session, scope: SnapshotScope, relationship_type: str, *, source=None, target=None, limit: int):
    """OVERRIDES / INHERITS neighbours: the symbols at the OTHER end of edges touching `source` or `target`."""
    a = aliased(Symbol)           # source end
    b = aliased(Symbol)           # target end
    af, bf = aliased(File), aliased(File)
    q = (select(Relationship, a, af.file_path, b, bf.file_path)
         .join(a, and_(a.repo_id == Relationship.repo_id, a.symbol_id == Relationship.source_symbol_id))
         .join(b, and_(b.repo_id == Relationship.repo_id, b.symbol_id == Relationship.target_symbol_id))
         .join(af, and_(af.repo_id == a.repo_id, af.file_id == a.file_id))
         .join(bf, and_(bf.repo_id == b.repo_id, bf.file_id == b.file_id))
         .where(Relationship.repo_id == scope.repo_id, Relationship.relationship_type == relationship_type,
                Relationship.resolution.in_(RESOLVED), af.snapshot_id == scope.snapshot_id,
                bf.snapshot_id == scope.snapshot_id))
    if source is not None:
        q = q.where(Relationship.source_symbol_id == source)
    if target is not None:
        q = q.where(Relationship.target_symbol_id == target)
    rows = db.execute(q.order_by(af.file_path, a.start_line, a.qualified_name, bf.file_path, b.qualified_name)
                      .limit(limit + 1)).all()
    return rows[:limit], len(rows) > limit


# ------------------------------------------------------------------------------ callers

def callers(db: Session, scope: SnapshotScope, symbol_id, *, status: Optional[str], is_test: Optional[bool],
            path_prefix: Optional[str], limit: int, offset: int) -> tuple[CallersResult, PageInfo]:
    sym, path = _symbol(db, scope, symbol_id)
    if status is not None and status not in RESOLVED:
        raise InvalidArgument("status must be EXACT or INFERRED.")
    base, cf = _call_rows(scope)
    base = base.where(FunctionCall.target_symbol_id == sym.symbol_id, FunctionCall.resolution.in_(RESOLVED))
    prefix = normalize_dir_path(path_prefix)
    if prefix:
        base = base.where(_in_directory_of(cf, prefix))
    if is_test is not None:
        base = base.where(cf.is_test.is_(is_test))

    totals = {k: 0 for k in RESOLVED}
    totals.update(dict(db.execute(select(FunctionCall.resolution, func.count()).where(
        FunctionCall.repo_id == scope.repo_id, FunctionCall.target_symbol_id == sym.symbol_id,
        FunctionCall.resolution.in_(RESOLVED),
        FunctionCall.source_file_id.in_(select(File.file_id).where(File.repo_id == scope.repo_id,
                                                                   File.snapshot_id == scope.snapshot_id)))
                              .group_by(FunctionCall.resolution)).all()))
    q = base.where(FunctionCall.resolution == status) if status else base
    rows = db.execute(q.order_by(*_order(cf)).limit(limit + 1).offset(offset)).all()
    rows, page = make_page(rows, limit, offset)
    out = [ResolvedCall(
        call_id=str(r[0].call_id), line=r[0].line_number, column_byte=_column(r[0]), callee_expr=_callee_expr(r[0]),
        call_kind=r[0].call_kind, caller=_caller_ref(r[5:9] + (r[9],)), caller_file_path=r[1], caller_is_test=bool(r[4]),
        resolution=r[0].resolution, method=r[0].resolution_method, caveats=_caveats(r[0].evidence),
        parse=ParseQuality.of(r[2], r[3])) for r in rows]

    over_by, _ = _related(db, scope, "OVERRIDES", target=sym.symbol_id, limit=limits.RELATED_MAX)
    overs, _ = _related(db, scope, "OVERRIDES", source=sym.symbol_id, limit=limits.RELATED_MAX)
    return CallersResult(symbol=_ref(sym, path), callers=out, totals=totals,
                         overridden_by=[_ref(r[1], r[2]) for r in over_by], overrides=[_ref(r[3], r[4]) for r in overs]), page


def _in_directory_of(file_alias, prefix: str):
    p = prefix.rstrip("/")
    return or_(file_alias.file_path == p, file_alias.file_path.like(p.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%", escape="\\"))


def possible_callers(db: Session, scope: SnapshotScope, symbol_id, limit: int, offset: int) -> tuple[PossibleCallersResult, PageInfo]:
    sym, path = _symbol(db, scope, symbol_id)
    base, cf = _call_rows(scope)
    base = (base.join(ReferenceCandidate, and_(ReferenceCandidate.repo_id == FunctionCall.repo_id,
                                               ReferenceCandidate.call_id == FunctionCall.call_id))
            .where(ReferenceCandidate.candidate_symbol_id == sym.symbol_id, FunctionCall.resolution == "AMBIGUOUS"))
    rows = db.execute(base.order_by(*_order(cf)).limit(limit + 1).offset(offset)).all()
    rows, page = make_page(rows, limit, offset)
    ids = [r[0].call_id for r in rows]
    cands: dict[uuid.UUID, list[SymbolRef]] = {}
    if ids:
        cs, cfile = aliased(Symbol), aliased(File)
        for call_id, s, p in db.execute(
                select(ReferenceCandidate.call_id, cs, cfile.file_path)
                .join(cs, and_(cs.repo_id == ReferenceCandidate.repo_id, cs.symbol_id == ReferenceCandidate.candidate_symbol_id))
                .join(cfile, and_(cfile.repo_id == cs.repo_id, cfile.file_id == cs.file_id))
                .where(ReferenceCandidate.repo_id == scope.repo_id, ReferenceCandidate.call_id.in_(ids),
                       cfile.snapshot_id == scope.snapshot_id)
                .order_by(ReferenceCandidate.call_id, ReferenceCandidate.rank)):
            cands.setdefault(call_id, []).append(_ref(s, p))
    out = [PossibleCall(call_id=str(r[0].call_id), line=r[0].line_number, callee_expr=_callee_expr(r[0]),
                        caller=_caller_ref(r[5:9] + (r[9],)), caller_file_path=r[1], reason=r[0].reason_code,
                        candidate_count=r[0].candidate_count, candidates=cands.get(r[0].call_id, [])[: limits.CANDIDATES_SHOWN],
                        parse=ParseQuality.of(r[2], r[3])) for r in rows]
    return PossibleCallersResult(symbol=_ref(sym, path), possible_callers=out), page


# ------------------------------------------------------------------------------ callees

def callees(db: Session, scope: SnapshotScope, symbol_id) -> CalleesResult:
    sym, path = _symbol(db, scope, symbol_id)
    own = (FunctionCall.repo_id == scope.repo_id, FunctionCall.source_symbol_id == sym.symbol_id)

    by_status = {}
    reasons: dict[str, int] = {}
    for resolution, reason, n in db.execute(select(FunctionCall.resolution, FunctionCall.reason_code, func.count())
                                            .where(*own).group_by(FunctionCall.resolution, FunctionCall.reason_code)):
        by_status[resolution] = by_status.get(resolution, 0) + n
        if resolution == "UNRESOLVED":
            reasons[reason or "unknown"] = reasons.get(reason or "unknown", 0) + n

    t = aliased(Symbol)
    tf = aliased(File)
    rows = db.execute(
        select(t, tf.file_path, func.count(), func.count().filter(FunctionCall.resolution == "EXACT"),
               func.count().filter(FunctionCall.resolution == "INFERRED"),
               func.array_agg(FunctionCall.line_number))
        .join(t, and_(t.repo_id == FunctionCall.repo_id, t.symbol_id == FunctionCall.target_symbol_id))
        .join(tf, and_(tf.repo_id == t.repo_id, tf.file_id == t.file_id))
        .where(*own, FunctionCall.resolution.in_(RESOLVED), tf.snapshot_id == scope.snapshot_id)
        .group_by(t.symbol_id, tf.file_path)
        .order_by(func.count().desc(), tf.file_path, t.qualified_name)
        .limit(limits.CALLEE_MAX_TARGETS + 1)).all()
    truncated = len(rows) > limits.CALLEE_MAX_TARGETS
    resolved = [CalleeTarget(symbol=_ref(r[0], r[1]), call_count=r[2], exact_count=r[3], inferred_count=r[4],
                             lines=sorted({n for n in r[5] if n is not None})[: limits.CALLEE_LINES_SHOWN])
                for r in rows[: limits.CALLEE_MAX_TARGETS]]

    qual = FunctionCall.evidence["external"]["qualname"].astext
    origin = FunctionCall.evidence["external"]["origin"].astext
    ext_rows = db.execute(select(qual, origin, func.count()).where(*own, FunctionCall.resolution == "EXTERNAL")
                          .group_by(qual, origin).order_by(func.count().desc(), qual)
                          .limit(limits.CALLEE_MAX_EXTERNAL + 1)).all()
    external = [ExternalCallee(qualname=q_ or "?", origin=o, call_count=n) for q_, o, n in ext_rows[: limits.CALLEE_MAX_EXTERNAL]]
    return CalleesResult(symbol=_ref(sym, path), total_calls=sum(by_status.values()), resolved=resolved,
                         resolved_truncated=truncated, external=external,
                         external_truncated=len(ext_rows) > limits.CALLEE_MAX_EXTERNAL,
                         ambiguous_count=by_status.get("AMBIGUOUS", 0), unresolved_by_reason=reasons,
                         pending_count=by_status.get("PENDING", 0))


# ------------------------------------------------------------------------------ hierarchy

def hierarchy(db: Session, scope: SnapshotScope, symbol_id) -> HierarchyResult:
    sym, path = _symbol(db, scope, symbol_id)
    bases: list[BaseEntry] = []
    rows, _ = _related(db, scope, "INHERITS", source=sym.symbol_id, limit=limits.RELATED_MAX)
    for rel, _a, _af, b, bpath in rows:
        steps = rel.evidence.get("steps") if isinstance(rel.evidence, dict) else None
        idx = next((s.get("index") for s in steps or [] if isinstance(s, dict) and s.get("k") == "base"), None)
        text_ = next((s.get("text") for s in steps or [] if isinstance(s, dict) and s.get("k") == "base"), None)
        bases.append(BaseEntry(index=idx if isinstance(idx, int) else None, text=str(text_ or b.symbol_name)[:255],
                               status=rel.resolution, symbol=_ref(b, bpath), method=rel.resolution_method,
                               line=rel.line_number))
    for u in db.scalars(select(UnresolvedReference).where(
            UnresolvedReference.repo_id == scope.repo_id, UnresolvedReference.source_symbol_id == sym.symbol_id,
            UnresolvedReference.reference_type == "BASE_CLASS").order_by(UnresolvedReference.line_number,
                                                                         UnresolvedReference.reference_name)):
        bases.append(BaseEntry(text=u.reference_name, status=u.resolution_status, line=u.line_number))
    bases.sort(key=lambda b: (b.index is None, b.index if b.index is not None else 0, b.line or 0, b.text))

    subs, sub_trunc = _related(db, scope, "INHERITS", target=sym.symbol_id, limit=limits.RELATED_MAX)
    over, _ = _related(db, scope, "OVERRIDES", source=sym.symbol_id, limit=limits.RELATED_MAX)
    over_by, over_trunc = _related(db, scope, "OVERRIDES", target=sym.symbol_id, limit=limits.RELATED_MAX)
    return HierarchyResult(symbol=_ref(sym, path), bases=bases,
                           subclasses=[_ref(r[1], r[2]) for r in subs], subclasses_truncated=sub_trunc,
                           overrides=[_ref(r[3], r[4]) for r in over],
                           overridden_by=[_ref(r[1], r[2]) for r in over_by], overridden_by_truncated=over_trunc)


# ------------------------------------------------------------------------------ file dependencies

def _group_files(rows) -> list[FileDependency]:
    out = []
    for path, language, pstatus, perror, n, exact, inferred, lines in rows:
        out.append(FileDependency(file_path=path, language=language, import_count=n,
                                  lines=sorted({x for x in lines if x is not None})[: limits.CALLEE_LINES_SHOWN],
                                  statuses={k: v for k, v in (("EXACT", exact), ("INFERRED", inferred)) if v},
                                  parse=ParseQuality.of(pstatus, perror)))
    return out


def dependencies(db: Session, scope: SnapshotScope, path: str, limit: int, offset: int) -> tuple[FileDependenciesResult, PageInfo]:
    f = _file(db, scope, path)
    imports = db.scalars(select(Import).where(Import.repo_id == scope.repo_id, Import.file_id == f.file_id)
                         .order_by(Import.line_number.asc().nulls_last(), Import.import_id)
                         .limit(limits.FILE_IMPORTS_MAX)).all()
    reasons: dict[str, int] = {}
    pending = 0
    targets: dict[uuid.UUID, list[Import]] = {}
    external: dict[tuple, int] = {}
    ambiguous_ids: list[Import] = []
    for i in imports:
        if i.resolution in RESOLVED and i.target_file_id is not None and i.target_file_id != f.file_id:
            targets.setdefault(i.target_file_id, []).append(i)
        elif i.resolution == "EXTERNAL":
            ev = i.evidence.get("external") if isinstance(i.evidence, dict) else None
            key = (str((ev or {}).get("qualname") or (ev or {}).get("module") or i.module)[:200], (ev or {}).get("origin"))
            external[key] = external.get(key, 0) + 1
        elif i.resolution == "AMBIGUOUS":
            ambiguous_ids.append(i)
        elif i.resolution == "PENDING":
            pending += 1
        elif i.resolution == "UNRESOLVED":
            reasons[i.reason_code or "unknown"] = reasons.get(i.reason_code or "unknown", 0) + 1

    files = {}
    if targets:
        files = {fid: (p, lang, ps, pe) for fid, p, lang, ps, pe in db.execute(
            select(File.file_id, File.file_path, File.language, File.parse_status, File.parse_error)
            .where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id, File.file_id.in_(list(targets))))}
    deps = []
    for fid, rows in targets.items():
        if fid not in files:
            continue                                                  # a link into another snapshot is never shown
        p, lang, ps, pe = files[fid]
        deps.append(FileDependency(
            file_path=p, language=lang, import_count=len(rows),
            lines=sorted({r.line_number for r in rows if r.line_number is not None})[: limits.CALLEE_LINES_SHOWN],
            statuses={k: n for k in RESOLVED if (n := sum(1 for r in rows if r.resolution == k))},
            parse=ParseQuality.of(ps, pe)))
    deps.sort(key=lambda d: d.file_path)
    page_rows, page = make_page(deps[offset: offset + limit + 1], limit, offset)

    amb: list[AmbiguousImport] = []
    if ambiguous_ids:
        by_import: dict[uuid.UUID, list[str]] = {}
        cf = aliased(File)
        for imp_id, p in db.execute(select(ReferenceCandidate.import_id, cf.file_path)
                                    .join(cf, and_(cf.repo_id == ReferenceCandidate.repo_id, cf.file_id == ReferenceCandidate.candidate_file_id))
                                    .where(ReferenceCandidate.repo_id == scope.repo_id,
                                           ReferenceCandidate.import_id.in_([i.import_id for i in ambiguous_ids[: limits.RELATED_MAX]]),
                                           cf.snapshot_id == scope.snapshot_id).order_by(ReferenceCandidate.rank)):
            by_import.setdefault(imp_id, []).append(p)
        amb = [AmbiguousImport(line=i.line_number, module=i.module_name, reason=i.reason_code,
                               candidate_paths=by_import.get(i.import_id, [])[: limits.CANDIDATES_SHOWN])
               for i in ambiguous_ids[: limits.RELATED_MAX]]
    ext = [ExternalDependency(module=m, origin=o, import_count=n)
           for (m, o), n in sorted(external.items(), key=lambda kv: (-kv[1], kv[0][0]))[: limits.CALLEE_MAX_EXTERNAL]]
    return FileDependenciesResult(path=f.file_path, total_imports=len(imports), dependencies=page_rows, external=ext,
                                  ambiguous=amb, unresolved_by_reason=reasons, pending_count=pending), page


def dependents(db: Session, scope: SnapshotScope, path: str, limit: int, offset: int) -> tuple[FileDependentsResult, PageInfo]:
    f = _file(db, scope, path)
    imp_file = aliased(File)

    def grouped(extra_join, extra_where):
        q = (select(imp_file.file_path, imp_file.language, imp_file.parse_status, imp_file.parse_error, func.count(),
                    func.count().filter(Import.resolution == "EXACT"), func.count().filter(Import.resolution == "INFERRED"),
                    func.array_agg(Import.line_number))
             .select_from(Import)
             .join(imp_file, and_(imp_file.repo_id == Import.repo_id, imp_file.file_id == Import.file_id)))
        if extra_join is not None:
            q = q.join(*extra_join)
        return (q.where(Import.repo_id == scope.repo_id, imp_file.snapshot_id == scope.snapshot_id,
                        imp_file.file_id != f.file_id, *extra_where)
                .group_by(imp_file.file_id, imp_file.file_path, imp_file.language, imp_file.parse_status, imp_file.parse_error)
                .order_by(imp_file.file_path))

    rows = db.execute(grouped(None, [Import.target_file_id == f.file_id, Import.resolution.in_(RESOLVED)])
                      .limit(limit + 1).offset(offset)).all()
    rows, page = make_page(rows, limit, offset)
    possible = db.execute(
        grouped((ReferenceCandidate, and_(ReferenceCandidate.repo_id == Import.repo_id, ReferenceCandidate.import_id == Import.import_id)),
                [ReferenceCandidate.candidate_file_id == f.file_id, Import.resolution == "AMBIGUOUS"])
        .limit(limits.RELATED_MAX + 1)).all()
    return FileDependentsResult(path=f.file_path, dependents=_group_files(rows),
                                possible_dependents=_group_files(possible[: limits.RELATED_MAX]),
                                possible_truncated=len(possible) > limits.RELATED_MAX), page


# ------------------------------------------------------------------------------ evidence

def _parse_uuid(value, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        raise InvalidArgument(f"{what} id must be a UUID.") from None


def _evidence_doc(ev) -> Optional[dict]:
    return ev if isinstance(ev, dict) else None


def call_evidence(db: Session, scope: SnapshotScope, call_id) -> ReferenceEvidence:
    cid = _parse_uuid(call_id, "call")
    q, cf = _call_rows(scope)
    row = db.execute(q.where(FunctionCall.call_id == cid)).first()
    if row is None:
        raise NotFound("Call not found.")
    c = row[0]
    target = None
    if c.target_symbol_id is not None and c.resolution in RESOLVED:
        t = db.execute(select(Symbol, File.file_path).join(File, and_(File.repo_id == Symbol.repo_id, File.file_id == Symbol.file_id))
                       .where(Symbol.repo_id == scope.repo_id, Symbol.symbol_id == c.target_symbol_id,
                              File.snapshot_id == scope.snapshot_id)).first()
        target = EvidenceTarget(symbol=_ref(t[0], t[1])) if t else None
    cands = []
    cs, cfile = aliased(Symbol), aliased(File)
    for s, p in db.execute(select(cs, cfile.file_path)
                           .join(ReferenceCandidate, and_(ReferenceCandidate.repo_id == cs.repo_id, ReferenceCandidate.candidate_symbol_id == cs.symbol_id))
                           .join(cfile, and_(cfile.repo_id == cs.repo_id, cfile.file_id == cs.file_id))
                           .where(ReferenceCandidate.repo_id == scope.repo_id, ReferenceCandidate.call_id == cid,
                                  cfile.snapshot_id == scope.snapshot_id).order_by(ReferenceCandidate.rank)):
        cands.append(EvidenceTarget(symbol=_ref(s, p)))
    return ReferenceEvidence(
        reference_kind="CALL", reference_id=str(c.call_id), file_path=row[1], line=c.line_number, expression=_callee_expr(c) or c.called_name,
        source_symbol=_caller_ref(row[5:9] + (row[9],)), resolution=c.resolution,
        resolved=c.resolution in RESOLVED and target is not None, reason_code=c.reason_code, method=c.resolution_method,
        resolver_version=c.resolver_version, resolved_at=c.resolved_at, target=target, candidate_count=c.candidate_count,
        candidates=cands[: limits.CANDIDATES_SHOWN], evidence=_evidence_doc(c.evidence), parse=ParseQuality.of(row[2], row[3]))


def import_evidence(db: Session, scope: SnapshotScope, import_id) -> ReferenceEvidence:
    iid = _parse_uuid(import_id, "import")
    f = aliased(File)
    row = db.execute(select(Import, f.file_path, f.parse_status, f.parse_error)
                     .join(f, and_(f.repo_id == Import.repo_id, f.file_id == Import.file_id))
                     .where(Import.repo_id == scope.repo_id, Import.import_id == iid, f.snapshot_id == scope.snapshot_id)).first()
    if row is None:
        raise NotFound("Import not found.")
    i = row[0]
    target = None
    if i.resolution in RESOLVED:
        tfile = tpath = tsym = None
        if i.target_file_id is not None:
            tpath = db.scalar(select(File.file_path).where(File.repo_id == scope.repo_id, File.file_id == i.target_file_id,
                                                           File.snapshot_id == scope.snapshot_id))
        if i.target_symbol_id is not None:
            t = db.execute(select(Symbol, File.file_path).join(File, and_(File.repo_id == Symbol.repo_id, File.file_id == Symbol.file_id))
                           .where(Symbol.repo_id == scope.repo_id, Symbol.symbol_id == i.target_symbol_id,
                                  File.snapshot_id == scope.snapshot_id)).first()
            tsym = _ref(t[0], t[1]) if t else None
        target = EvidenceTarget(symbol=tsym, file_path=tpath) if (tsym or tpath) else None
    cands = []
    cf = aliased(File)
    for p in db.scalars(select(cf.file_path)
                        .join(ReferenceCandidate, and_(ReferenceCandidate.repo_id == cf.repo_id, ReferenceCandidate.candidate_file_id == cf.file_id))
                        .where(ReferenceCandidate.repo_id == scope.repo_id, ReferenceCandidate.import_id == iid,
                               cf.snapshot_id == scope.snapshot_id).order_by(ReferenceCandidate.rank)):
        cands.append(EvidenceTarget(file_path=p))
    return ReferenceEvidence(
        reference_kind="IMPORT", reference_id=str(i.import_id), file_path=row[1], line=i.line_number,
        expression=i.module_name + (f":{i.imported_name}" if i.imported_name else ""), resolution=i.resolution,
        resolved=i.resolution in RESOLVED and target is not None, reason_code=i.reason_code, method=i.resolution_method,
        resolver_version=i.resolver_version, resolved_at=i.resolved_at, target=target, candidate_count=i.candidate_count,
        candidates=cands[: limits.CANDIDATES_SHOWN], evidence=_evidence_doc(i.evidence), parse=ParseQuality.of(row[2], row[3]))


# ------------------------------------------------------------------------------ coverage

def _coverage(db: Session, scope: SnapshotScope, model, file_col) -> tuple[ReferenceCoverage, dict[str, int]]:
    """One grouped query per reference table; every figure (status, reason, language, resolver version) comes from it."""
    rows = db.execute(
        select(model.resolution, model.reason_code, File.language, model.resolver_version, func.count())
        .select_from(model).join(File, and_(File.repo_id == model.repo_id, File.file_id == file_col))
        .where(model.repo_id == scope.repo_id, File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id)
        .group_by(model.resolution, model.reason_code, File.language, model.resolver_version)).all()
    by_status: dict[str, int] = {}
    reasons: dict[str, int] = {}
    pending: dict[str, int] = {}
    versions: dict[str, int] = {}
    incomplete = 0
    for resolution, reason, language, version, n in rows:
        by_status[resolution] = by_status.get(resolution, 0) + n
        if resolution in ("UNRESOLVED", "AMBIGUOUS"):
            reasons[reason or "unknown"] = reasons.get(reason or "unknown", 0) + n
            if reason in INCOMPLETE_REASONS:
                incomplete += n
        if resolution == "PENDING":
            pending[language or "unknown"] = pending.get(language or "unknown", 0) + n
        if version is not None:
            versions[str(version)] = versions.get(str(version), 0) + n
    total = sum(by_status.values())
    attempted = total - by_status.get("PENDING", 0)
    classified = sum(by_status.get(k, 0) for k in ("EXACT", "INFERRED", "EXTERNAL"))
    return (ReferenceCoverage(total=total, by_status=by_status, reasons=reasons,
                              classified_fraction=round(classified / attempted, 4) if attempted else None,
                              affected_by_incomplete_files=incomplete, pending_by_language=pending), versions)


def coverage(db: Session, scope: SnapshotScope) -> ResolutionCoverage:
    s = aliased(Symbol)
    sf = aliased(File)
    edges = dict(db.execute(
        select(Relationship.relationship_type, func.count())
        .join(s, and_(s.repo_id == Relationship.repo_id, s.symbol_id == Relationship.source_symbol_id))
        .join(sf, and_(sf.repo_id == s.repo_id, sf.file_id == s.file_id))
        .where(Relationship.repo_id == scope.repo_id, sf.snapshot_id == scope.snapshot_id,
               Relationship.relationship_type.in_(("INHERITS", "IMPLEMENTS", "OVERRIDES")))
        .group_by(Relationship.relationship_type)).all())
    bases = dict(db.execute(
        select(UnresolvedReference.resolution_status, func.count())
        .join(s, and_(s.repo_id == UnresolvedReference.repo_id, s.symbol_id == UnresolvedReference.source_symbol_id))
        .join(sf, and_(sf.repo_id == s.repo_id, sf.file_id == s.file_id))
        .where(UnresolvedReference.repo_id == scope.repo_id, sf.snapshot_id == scope.snapshot_id,
               UnresolvedReference.reference_type == "BASE_CLASS")
        .group_by(UnresolvedReference.resolution_status)).all())
    calls, call_versions = _coverage(db, scope, FunctionCall, FunctionCall.source_file_id)
    imports, import_versions = _coverage(db, scope, Import, Import.file_id)
    versions = dict(call_versions)
    for v, n in import_versions.items():
        versions[v] = versions.get(v, 0) + n
    from .entities import coverage_of_entity_references
    return ResolutionCoverage(calls=calls, imports=imports,
                              hierarchy=HierarchyCoverage(edges_by_type=edges, bases_not_linked_by_status=bases),
                              resolver_versions=versions, entity_references=coverage_of_entity_references(db, scope))
