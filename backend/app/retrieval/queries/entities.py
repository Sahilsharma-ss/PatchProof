"""Entities and entity references (HTML, CSS, SQL, cross-language; design doc 17): list, evidence, detail with attributes, relations and derived edges.
Everything starts from a snapshot scope, like every other query of the layer."""
from __future__ import annotations

import json
import re
from typing import Optional

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, aliased

from database.models.entity_reference import EntityReference
from database.models.file import File
from database.models.reference_candidate import ReferenceCandidate
from database.models.relationship import Relationship
from database.models.symbol import Symbol

from .. import limits
from ..errors import InvalidArgument, NotFound
from ..pagination import make_page
from ..paths import normalize_file_path
from ..schemas import (EdgeOut, EntityDetail, EntityRef, EntityRefEvidence, EntityRelations, EvidenceTarget, ParseQuality, PageInfo, SymbolRef)
from ..scope import SnapshotScope
from .symbols import _brief_fields, parse_symbol_id

RESOLVED = ("EXACT", "INFERRED")
STATUSES = ("PENDING", "EXACT", "INFERRED", "AMBIGUOUS", "EXTERNAL", "UNRESOLVED")
_KIND = re.compile(r"^[A-Z][A-Z0-9_]{1,39}$")
_EDGE_TYPES = ("STYLES", "STYLES_JSX")
_SCALARS = (str, int, float, bool)


def _ref_of(sym: Symbol, path: str) -> SymbolRef:
    return SymbolRef(symbol_id=str(sym.symbol_id), qualified_name=sym.qualified_name, type=sym.symbol_type, file_path=path, start_line=sym.start_line or 0)


def _attrs(extra) -> dict:
    """Allow-listed, typed, size-bounded scalar facts of a reference (no nested documents)."""
    out = {}
    if isinstance(extra, dict):
        for k, v in extra.items():
            if isinstance(v, _SCALARS) and not isinstance(v, bool) or isinstance(v, bool):
                out[str(k)[:40]] = v[: limits.ENTITY_REF_ATTRIBUTE_VALUE_MAX_CHARS] if isinstance(v, str) else v
            elif isinstance(v, list) and all(isinstance(x, _SCALARS) for x in v):
                out[str(k)[:40]] = [x[: 80] if isinstance(x, str) else x for x in v[:10]]
    return out


def _query(scope: SnapshotScope):
    src, tgt, tf = aliased(Symbol), aliased(Symbol), aliased(File)
    tfile = aliased(File)
    q = (select(EntityReference, File.file_path, File.parse_status, File.parse_error, src, tgt, tf.file_path, tfile.file_path)
         .join(File, and_(File.repo_id == EntityReference.repo_id, File.file_id == EntityReference.file_id))
         .outerjoin(src, and_(src.repo_id == EntityReference.repo_id, src.symbol_id == EntityReference.source_symbol_id))
         .outerjoin(tgt, and_(tgt.repo_id == EntityReference.repo_id, tgt.symbol_id == EntityReference.target_symbol_id))
         .outerjoin(tf, and_(tf.repo_id == tgt.repo_id, tf.file_id == tgt.file_id))
         .outerjoin(tfile, and_(tfile.repo_id == EntityReference.repo_id, tfile.file_id == EntityReference.target_file_id))
         .where(EntityReference.repo_id == scope.repo_id, File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id))
    return q, src, tgt


def _entity_ref(row, evidence: bool = False):
    r, path, pstatus, perror, src, tgt, tgt_path, tfile_path = row
    resolved = r.resolution in RESOLVED and (r.target_symbol_id is not None or r.target_file_id is not None)
    target = None
    if resolved:
        sym = _ref_of(tgt, tgt_path) if tgt is not None and tgt_path else None
        if sym is not None or tfile_path:
            target = EvidenceTarget(symbol=sym, file_path=tfile_path)
    fields = dict(ref_id=str(r.ref_id), kind=r.ref_kind, name=r.ref_name[:300], qualifier=r.qualifier, file_path=path, line=r.line_number, dynamic=bool(r.is_dynamic),
                  source_symbol=_ref_of(src, path) if src is not None else None, resolution=r.resolution, resolved=resolved, reason_code=r.reason_code,
                  method=r.resolution_method, resolver_version=r.resolver_version, target=target, candidate_count=r.candidate_count,
                  attributes=_attrs(r.extra), parse=ParseQuality.of(pstatus, perror))
    return fields


# ------------------------------------------------------------------------------ databases not yet migrated

def _table_absent(exc: ProgrammingError) -> bool:
    return getattr(getattr(exc, "orig", None), "sqlstate", None) == "42P01" and "entity_references" in str(exc)


def _guarded(db: Session, fn, default):
    """Run `fn` inside a savepoint; a database that has not applied migration 0007 (no entity_references table) answers `default`
    instead of failing the whole request. Every other database error propagates. No extra query on the normal path."""
    try:
        with db.begin_nested():
            return fn()
    except ProgrammingError as exc:
        if _table_absent(exc):
            return default() if callable(default) else default
        raise


def _list_references(db: Session, scope: SnapshotScope, *, kind: Optional[str], status: Optional[str], reason: Optional[str], path: Optional[str],
                    source_symbol_id, target_symbol_id, limit: int, offset: int) -> tuple[list[EntityRef], PageInfo]:
    q, src, tgt = _query(scope)
    if kind is not None:
        if not isinstance(kind, str) or not _KIND.match(kind.upper()):
            raise InvalidArgument("kind must be an upper-case reference kind such as HTML_SCRIPT_SRC.")
        q = q.where(EntityReference.ref_kind == kind.upper())
    if status is not None:
        if status.upper() not in STATUSES:
            raise InvalidArgument(f"status must be one of {', '.join(STATUSES)}.")
        q = q.where(EntityReference.resolution == status.upper())
    if reason is not None:
        if not re.match(r"^[a-z][a-z0-9_]{1,39}$", reason):
            raise InvalidArgument("reason must be a reason code such as id_not_found.")
        q = q.where(EntityReference.reason_code == reason)
    if path is not None:
        q = q.where(File.file_path == normalize_file_path(path))
    if source_symbol_id is not None:
        q = q.where(EntityReference.source_symbol_id == parse_symbol_id(source_symbol_id))
    if target_symbol_id is not None:
        q = q.where(EntityReference.target_symbol_id == parse_symbol_id(target_symbol_id))
    rows = db.execute(q.order_by(File.file_path, EntityReference.line_number.asc().nulls_last(), EntityReference.ref_kind, EntityReference.ref_name,
                                 EntityReference.ref_id).limit(limit + 1).offset(offset)).all()
    rows, page = make_page(rows, limit, offset)
    return [EntityRef(**_entity_ref(r)) for r in rows], page


def list_references(db: Session, scope: SnapshotScope, *, limit: int, offset: int, **kw):
    return _guarded(db, lambda: _list_references(db, scope, limit=limit, offset=offset, **kw), lambda: make_page([], limit, offset))


def _no_table():
    raise NotFound("Entity references are not available in this database yet (migration 0007 is not applied).")


def reference_evidence(db: Session, scope: SnapshotScope, ref_id) -> EntityRefEvidence:
    return _guarded(db, lambda: _reference_evidence(db, scope, ref_id), _no_table)


def _reference_evidence(db: Session, scope: SnapshotScope, ref_id) -> EntityRefEvidence:
    import uuid
    try:
        rid = uuid.UUID(str(ref_id))
    except (ValueError, TypeError):
        raise InvalidArgument("reference id must be a UUID.") from None
    q, _, _ = _query(scope)
    row = db.execute(q.where(EntityReference.ref_id == rid)).first()
    if row is None:
        raise NotFound("Reference not found.")
    r = row[0]
    cands: list[EvidenceTarget] = []
    cs, cf, cff = aliased(Symbol), aliased(File), aliased(File)
    for c in db.scalars(select(ReferenceCandidate).where(ReferenceCandidate.repo_id == scope.repo_id, ReferenceCandidate.ref_id == rid)
                        .order_by(ReferenceCandidate.rank)):
        if c.candidate_symbol_id is not None:
            t = db.execute(select(Symbol, File.file_path).join(File, and_(File.repo_id == Symbol.repo_id, File.file_id == Symbol.file_id))
                           .where(Symbol.repo_id == scope.repo_id, Symbol.symbol_id == c.candidate_symbol_id, File.snapshot_id == scope.snapshot_id)).first()
            if t:
                cands.append(EvidenceTarget(symbol=_ref_of(t[0], t[1])))
        elif c.candidate_file_id is not None:
            p = db.scalar(select(File.file_path).where(File.repo_id == scope.repo_id, File.file_id == c.candidate_file_id, File.snapshot_id == scope.snapshot_id))
            if p:
                cands.append(EvidenceTarget(file_path=p))
    ev = r.evidence if isinstance(r.evidence, dict) else None
    return EntityRefEvidence(**_entity_ref(row), resolved_at=r.resolved_at, candidates=cands[: limits.CANDIDATES_SHOWN], evidence=ev)


# ------------------------------------------------------------------------------ entity detail and relations

def _symbol_row(db: Session, scope: SnapshotScope, sid):
    row = db.execute(select(Symbol, File.file_path, File.language, File.parse_status, File.parse_error)
                     .join(File, and_(File.repo_id == Symbol.repo_id, File.file_id == Symbol.file_id))
                     .where(Symbol.repo_id == scope.repo_id, Symbol.symbol_id == sid, File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id)).first()
    if row is None:
        raise NotFound("Entity not found.")
    return row


def entity_detail(db: Session, scope: SnapshotScope, symbol_id) -> EntityDetail:
    sid = parse_symbol_id(symbol_id)
    row = _symbol_row(db, scope, sid)
    sym = row[0]
    extra = sym.extra if isinstance(sym.extra, dict) else {}
    attrs = extra.get("attrs") if isinstance(extra.get("attrs"), dict) else {}
    truncated = False
    if len(json.dumps(attrs, default=str)) > limits.ENTITY_ATTRIBUTES_MAX_BYTES:
        truncated = True
        kept, size = {}, 0
        for k, v in attrs.items():
            piece = len(json.dumps({k: v}, default=str))
            if size + piece > limits.ENTITY_ATTRIBUTES_MAX_BYTES:
                continue
            kept[k] = v
            size += piece
        attrs = kept
    def _counts():
        return (dict(db.execute(select(EntityReference.resolution, func.count()).where(EntityReference.repo_id == scope.repo_id, EntityReference.source_symbol_id == sid)
                                .group_by(EntityReference.resolution)).all()),
                dict(db.execute(select(EntityReference.resolution, func.count()).where(EntityReference.repo_id == scope.repo_id, EntityReference.target_symbol_id == sid)
                                .group_by(EntityReference.resolution)).all()))
    out, inc = _guarded(db, _counts, ({}, {}))
    children = db.scalar(select(func.count()).select_from(Symbol).where(Symbol.repo_id == scope.repo_id, Symbol.parent_symbol_id == sid)) or 0
    return EntityDetail(**_brief_fields(*row), attributes=attrs, attributes_truncated=truncated, signature=sym.signature, outgoing_by_status=out,
                        incoming_by_status=inc, children_count=children)


def _edges(db: Session, scope: SnapshotScope, sid, outgoing: bool) -> list[EdgeOut]:
    s, t, sf, tf = aliased(Symbol), aliased(Symbol), aliased(File), aliased(File)
    own, other = (Relationship.source_symbol_id, Relationship.target_symbol_id) if outgoing else (Relationship.target_symbol_id, Relationship.source_symbol_id)
    rows = db.execute(
        select(Relationship, s, sf.file_path, t, tf.file_path)
        .join(s, and_(s.repo_id == Relationship.repo_id, s.symbol_id == Relationship.source_symbol_id))
        .join(sf, and_(sf.repo_id == s.repo_id, sf.file_id == s.file_id))
        .join(t, and_(t.repo_id == Relationship.repo_id, t.symbol_id == Relationship.target_symbol_id))
        .join(tf, and_(tf.repo_id == t.repo_id, tf.file_id == t.file_id))
        .where(Relationship.repo_id == scope.repo_id, own == sid, Relationship.relationship_type.in_(_EDGE_TYPES), sf.snapshot_id == scope.snapshot_id,
               tf.snapshot_id == scope.snapshot_id)
        .order_by(tf.file_path, t.start_line, Relationship.relationship_id).limit(limits.ENTITY_RELATIONS_MAX)).all()
    out = []
    for rel, ss, sp, tt, tp in rows:
        ev = rel.evidence if isinstance(rel.evidence, dict) else {}
        details = ev.get("details") if isinstance(ev.get("details"), dict) else {}
        out.append(EdgeOut(relationship_type=rel.relationship_type, source=_ref_of(ss, sp), target=_ref_of(tt, tp), resolution=rel.resolution,
                           method=rel.resolution_method, line=rel.line_number, caveats=[str(c)[:60] for c in (ev.get("caveats") or [])][: limits.CAVEATS_SHOWN],
                           detail=_attrs(details)))
    return out


def entity_relations(db: Session, scope: SnapshotScope, symbol_id) -> EntityRelations:
    sid = parse_symbol_id(symbol_id)
    return _guarded(db, lambda: _entity_relations(db, scope, symbol_id), lambda: EntityRelations(
        outgoing=[], incoming=[], edges_out=_edges(db, scope, sid, True), edges_in=_edges(db, scope, sid, False), outgoing_truncated=False, incoming_truncated=False))


def _entity_relations(db: Session, scope: SnapshotScope, symbol_id) -> EntityRelations:
    sid = parse_symbol_id(symbol_id)
    _symbol_row(db, scope, sid)
    q, _, _ = _query(scope)
    n = limits.ENTITY_RELATIONS_MAX
    out_rows = db.execute(q.where(EntityReference.source_symbol_id == sid).order_by(EntityReference.line_number.asc().nulls_last(), EntityReference.ref_kind,
                                                                                   EntityReference.ref_id).limit(n + 1)).all()
    in_rows = db.execute(q.where(EntityReference.target_symbol_id == sid).order_by(File.file_path, EntityReference.line_number.asc().nulls_last(),
                                                                                  EntityReference.ref_id).limit(n + 1)).all()
    return EntityRelations(outgoing=[EntityRef(**_entity_ref(r)) for r in out_rows[:n]], incoming=[EntityRef(**_entity_ref(r)) for r in in_rows[:n]],
                           edges_out=_edges(db, scope, sid, True), edges_in=_edges(db, scope, sid, False),
                           outgoing_truncated=len(out_rows) > n, incoming_truncated=len(in_rows) > n)


# ------------------------------------------------------------------------------ coverage

def coverage_of_entity_references(db: Session, scope: SnapshotScope):
    """EntityReferenceCoverage, or None when the snapshot has no entity references (or the database has no such table yet)."""
    return _guarded(db, lambda: _coverage_of_entity_references(db, scope), None)


def _coverage_of_entity_references(db: Session, scope: SnapshotScope):
    from ..schemas import EntityReferenceCoverage
    rows = db.execute(
        select(EntityReference.ref_kind, EntityReference.resolution, EntityReference.reason_code, File.language, func.count())
        .join(File, and_(File.repo_id == EntityReference.repo_id, File.file_id == EntityReference.file_id))
        .where(EntityReference.repo_id == scope.repo_id, File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id)
        .group_by(EntityReference.ref_kind, EntityReference.resolution, EntityReference.reason_code, File.language)).all()
    if not rows:
        return None
    by_status: dict[str, int] = {}
    by_kind: dict[str, dict[str, int]] = {}
    reasons: dict[str, int] = {}
    pending: dict[str, int] = {}
    incomplete = 0
    for kind, status, reason, language, n in rows:
        by_status[status] = by_status.get(status, 0) + n
        by_kind.setdefault(kind, {})
        by_kind[kind][status] = by_kind[kind].get(status, 0) + n
        if status in ("UNRESOLVED", "AMBIGUOUS"):
            reasons[reason or "unknown"] = reasons.get(reason or "unknown", 0) + n
            if reason == "partial_file":
                incomplete += n
        if status == "PENDING":
            pending[language or "unknown"] = pending.get(language or "unknown", 0) + n
    total = sum(by_status.values())
    attempted = total - by_status.get("PENDING", 0)
    classified = sum(by_status.get(k, 0) for k in ("EXACT", "INFERRED", "EXTERNAL"))
    s, sf = aliased(Symbol), aliased(File)
    edges = dict(db.execute(
        select(Relationship.relationship_type, func.count())
        .join(s, and_(s.repo_id == Relationship.repo_id, s.symbol_id == Relationship.source_symbol_id))
        .join(sf, and_(sf.repo_id == s.repo_id, sf.file_id == s.file_id))
        .where(Relationship.repo_id == scope.repo_id, sf.snapshot_id == scope.snapshot_id, Relationship.relationship_type.in_(_EDGE_TYPES))
        .group_by(Relationship.relationship_type)).all())
    return EntityReferenceCoverage(total=total, by_status=by_status, reasons=reasons, by_kind=by_kind, edges_by_type=edges,
                                   classified_fraction=round(classified / attempted, 4) if attempted else None,
                                   affected_by_incomplete_files=incomplete, pending_by_language=pending)
