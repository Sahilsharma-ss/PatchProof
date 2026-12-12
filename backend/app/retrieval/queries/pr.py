"""
Pull request layer queries.

Everything that is a question about WHICH files and symbols the layer contains goes through `in_layer` (the existing queries,
shared with MAIN). What is specific to a pull request lives here: the layer's status, what it changed, and the effective
(override-applied) results of references and relationships. MAIN is never written.

Override rule (single definition: app/indexing/overlay_view.py): a MAIN call/import/reference whose result differs under the
pull request has a row in `pr_resolution_overrides` that REPLACES the stored result; a MAIN symbol whose relationships differ has
a row in `pr_edge_overrides` holding the COMPLETE replacement set for the listed relationship types. Rows owned by the pull
request itself are stored directly and need no override.
"""
from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy import and_, case, func, select, text
from sqlalchemy.orm import Session, aliased

from app.impact import delta as impact_delta
from app.impact import service as impact_service
from database.models.file import File
from database.models.function_call import FunctionCall
from database.models.impact import ImpactRun
from database.models.index_job import IndexJob
from database.models.pr_overlay import PrEdgeOverride, PrResolutionOverride
from database.models.relationship import Relationship
from database.models.snapshot import Snapshot
from database.models.symbol import Symbol

from .. import limits
from ..errors import NotFound
from ..pagination import make_page
from ..pr_schemas import (ChangedFile, ChangedSymbol, EffectiveCall, EffectiveEdge, EffectiveRelationships, FileCounts,
                          ImpactNodeOut, ImpactSummary, OverlayStatus, OverrideCounts, OverriddenReference, PrImpact,
                          PrListEntry, PrSummary, SyncJob)
from ..schemas import PageInfo, ParseQuality, SymbolRef
from ..scope import SnapshotScope, in_layer
from .symbols import parse_symbol_id

RESOLVED = ("EXACT", "INFERRED")
_LIVE_JOB = ("QUEUED", "RUNNING")


# ------------------------------------------------------------------------------------------------ status (any state)

def _pr_snapshot(db: Session, repo_id, pr_number: int) -> Optional[Snapshot]:
    return db.scalar(select(Snapshot).where(Snapshot.repo_id == repo_id, Snapshot.kind == "PR", Snapshot.pr_number == pr_number))


def _latest_job(db: Session, repo_id, pr_number: int) -> Optional[IndexJob]:
    return db.scalar(select(IndexJob).where(IndexJob.repo_id == repo_id, IndexJob.kind == "PR_OVERLAY", IndexJob.lane == f"PR:{pr_number}")
                     .order_by(IndexJob.created_at.desc()).limit(1))


def _job_out(job: Optional[IndexJob]) -> Optional[SyncJob]:
    if job is None:
        return None
    return SyncJob(kind=job.kind, status=job.status, attempts=job.attempts, max_attempts=job.max_attempts, queued_at=job.created_at,
                   finished_at=job.finished_at, error=(job.last_error or None) and job.last_error[:300])


def overlay_status(db: Session, repo_id, pr_number: int) -> OverlayStatus:
    """The state of the layer of a pull request, whatever it is: never refuses. NotFound when there is neither a layer nor a job."""
    snap = _pr_snapshot(db, repo_id, pr_number)
    job = _latest_job(db, repo_id, pr_number)
    if snap is None and job is None:
        raise NotFound("Pull request not found.")
    main = db.scalar(select(Snapshot).where(Snapshot.repo_id == repo_id, Snapshot.kind == "MAIN"))
    pending = job is not None and job.status in _LIVE_JOB
    common = dict(pr_number=pr_number, sync_pending=pending, job=_job_out(job),
                  main_commit_sha=main.commit_sha if main is not None and main.status == "READY" else None,
                  main_generation=main.index_generation if main is not None else None)
    if snap is None:
        state, reason = ("NOT_BUILT", "a build is queued or running") if pending else ("FAILED", (job.last_error or "the last build failed")[:300])
        return OverlayStatus(state=state, servable=False, reason=reason, **common)
    fields = dict(head_sha=snap.head_sha, base_commit_sha=snap.base_commit_sha, base_generation=snap.base_generation, built_at=snap.ready_at, **common)
    if snap.status != "READY":
        return OverlayStatus(state="BUILDING" if snap.status == "BUILDING" else "FAILED", servable=False,
                             reason=f"the layer is {snap.status}", **fields)
    if main is None or main.status != "READY" or snap.base_snapshot_id != main.snapshot_id or snap.base_generation != main.index_generation:
        return OverlayStatus(state="STALE", servable=False, reason="MAIN moved on after this layer was built; it is being rebuilt", **fields)
    return OverlayStatus(state="CURRENT", servable=True, **fields)


def list_overlays(db: Session, repo_id, limit: int, offset: int) -> tuple[list[PrListEntry], PageInfo]:
    numbers = [n for (n,) in db.execute(
        select(Snapshot.pr_number).where(Snapshot.repo_id == repo_id, Snapshot.kind == "PR").order_by(Snapshot.pr_number.desc())
        .limit(limit + 1).offset(offset))]
    numbers, page = make_page(numbers, limit, offset)
    out = []
    for n in numbers:
        st = overlay_status(db, repo_id, n)
        out.append(PrListEntry(pr_number=n, state=st.state, servable=st.servable, head_sha=st.head_sha, base_generation=st.base_generation,
                               built_at=st.built_at, sync_pending=st.sync_pending))
    return out, page


# ------------------------------------------------------------------------------------------------ summary

def _impact_summary(run: ImpactRun) -> ImpactSummary:
    return ImpactSummary(run_id=str(run.run_id), status=run.status, truncated=run.truncated, seed_count=run.seed_count,
                         node_count=run.node_count, analysis_version=run.analysis_version, started_at=run.started_at,
                         finished_at=run.finished_at)


def _impact_run(db: Session, scope: SnapshotScope) -> Optional[ImpactRun]:
    """The latest impact run of THIS layer (a rebuild creates a new snapshot id, so runs of earlier heads never match)."""
    return db.scalar(select(ImpactRun).where(ImpactRun.repo_id == scope.repo_id, ImpactRun.kind == "PR", ImpactRun.snapshot_id == scope.snapshot_id)
                     .order_by(ImpactRun.started_at.desc()).limit(1))


def summary(db: Session, scope: SnapshotScope) -> PrSummary:
    counts = dict(db.execute(select(File.change_type, func.count()).where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id)
                             .group_by(File.change_type)).all())
    effective = db.scalar(select(func.count()).select_from(File).where(File.repo_id == scope.repo_id, in_layer(scope, File))) or 0
    resolutions = db.scalar(select(func.count()).select_from(PrResolutionOverride).where(PrResolutionOverride.pr_snapshot_id == scope.snapshot_id)) or 0
    edges = db.scalar(select(func.count()).select_from(PrEdgeOverride).where(PrEdgeOverride.pr_snapshot_id == scope.snapshot_id)) or 0
    run = _impact_run(db, scope)
    return PrSummary(status=overlay_status(db, scope.repo_id, scope.pr_number),
                     files=FileCounts(added=counts.get("ADDED", 0), modified=counts.get("MODIFIED", 0), deleted=counts.get("DELETED", 0),
                                      effective_files=effective),
                     overrides=OverrideCounts(resolutions=resolutions, edges=edges),
                     impact=_impact_summary(run) if run is not None else None)


# ------------------------------------------------------------------------------------------------ changed files / symbols

def changed_files(db: Session, scope: SnapshotScope, limit: int, offset: int) -> tuple[list[ChangedFile], PageInfo]:
    """The files the pull request adds, modifies or deletes: the layer's own rows (a deletion is a tombstone row)."""
    base = aliased(File)
    rows = db.execute(
        select(File, base.git_blob_sha)
        .outerjoin(base, and_(base.repo_id == File.repo_id, base.snapshot_id == scope.base_snapshot_id, base.file_path == func.coalesce(File.old_path, File.file_path)))
        .where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id)
        .order_by(File.file_path).limit(limit + 1).offset(offset)).all()
    rows, page = make_page(rows, limit, offset)
    out = []
    for f, base_blob in rows:
        change = f.change_type if f.change_type in ("ADDED", "MODIFIED", "DELETED", "RENAMED") else "MODIFIED"
        out.append(ChangedFile(path=f.file_path, change=change, old_path=f.old_path, language=f.language,
                               blob_sha=None if change == "DELETED" else f.git_blob_sha,
                               base_blob_sha=None if change == "ADDED" else base_blob, line_count=f.line_count, is_test=bool(f.is_test),
                               parse=ParseQuality.of(f.parse_status, f.parse_error)))
    return out, page


def changed_symbols(db: Session, scope: SnapshotScope, *, path: Optional[str], limit: int, offset: int) -> tuple[list[ChangedSymbol], PageInfo]:
    """
    Declaration-level delta of the pull request against MAIN, with the impact analysis's own classifier (one definition of
    "contract changed" and "body changed"): fingerprints of the changed files in MAIN versus the layer's own rows.
    """
    q = select(File.file_path, File.change_type).where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id)
    if path is not None:
        q = q.where(File.file_path == path)
    listed = sorted(db.execute(q).all())
    paths = [p for p, _ in listed]
    deleted = {p for p, change in listed if change == "DELETED"}
    old = impact_delta.fingerprints(db, scope.repo_id, scope.base_snapshot_id, paths)
    # a deletion is a tombstone row in the layer: the file is gone, so it has no "new" version (as in the overlay's own impact run)
    new = {p: f for p, f in impact_delta.fingerprints(db, scope.repo_id, scope.snapshot_id, paths, own_rows_only=True).items() if p not in deleted}
    changes = impact_delta.classify(old, new, paths)
    out: list[ChangedSymbol] = []
    for c in changes:
        if c.sym is None:
            out.append(ChangedSymbol(path=c.path, change=c.kind))
            continue
        base_id = None if c.kind == impact_delta.ADDED else str(c.sym.symbol_id)
        pr_id = str(c.sym.symbol_id) if c.kind == impact_delta.ADDED else None
        if c.kind in (impact_delta.CONTRACT_CHANGED, impact_delta.BODY_CHANGED):            # the same declaration in the layer
            key = next((k for k, s in old[c.path].symbols.items() if s is c.sym), None)
            counterpart = new.get(c.path).symbols.get(key) if key is not None and new.get(c.path) else None
            pr_id = str(counterpart.symbol_id) if counterpart is not None else None
        out.append(ChangedSymbol(path=c.path, change=c.kind, qualified_name=c.sym.qualified_name, symbol_type=c.sym.symbol_type,
                                 start_line=c.sym.start_line, symbol_id=pr_id, base_symbol_id=base_id, body_changed=c.body_changed,
                                 body_unknown=c.body_unknown))
    out.sort(key=lambda s: (s.path, s.start_line or 0, s.qualified_name or "", s.change))
    page_rows = out[offset: offset + limit + 1]
    rows, page = make_page(page_rows, limit, offset, total=len(out))
    return rows, page


# ------------------------------------------------------------------------------------------------ effective references

def _sym_refs(db: Session, scope: SnapshotScope, symbol_ids) -> dict[str, SymbolRef]:
    """`_sym_ref` for many ids in ONE statement (same filter, same result per id): str(id) -> SymbolRef, absent if not found."""
    ids = {str(i) for i in symbol_ids if i is not None}
    if not ids:
        return {}
    rows = db.execute(select(Symbol, File.file_path).join(File, and_(File.repo_id == Symbol.repo_id, File.file_id == Symbol.file_id))
                      .where(Symbol.repo_id == scope.repo_id, Symbol.symbol_id.in_([uuid.UUID(i) for i in ids]))).all()
    out: dict[str, SymbolRef] = {}
    for s, p in rows:
        out.setdefault(str(s.symbol_id), SymbolRef(symbol_id=str(s.symbol_id), qualified_name=s.qualified_name, type=s.symbol_type,
                                                   file_path=p, start_line=s.start_line or 0))
    return out


def _ref(refs: dict[str, SymbolRef], symbol_id) -> Optional[SymbolRef]:
    return None if symbol_id is None else refs.get(str(symbol_id))


def overridden_references(db: Session, scope: SnapshotScope, limit: int, offset: int) -> tuple[list[OverriddenReference], PageInfo]:
    """What the pull request changes about how MAIN's unchanged code resolves (calls, imports, entity references)."""
    rows = db.scalars(select(PrResolutionOverride).where(PrResolutionOverride.pr_snapshot_id == scope.snapshot_id)
                      .order_by(PrResolutionOverride.kind, PrResolutionOverride.ref_id).limit(limit + 1).offset(offset)).all()
    rows, page = make_page(rows, limit, offset)
    infos = _reference_infos(db, [(o.kind, o.ref_id) for o in rows])
    refs = _sym_refs(db, scope, [i.get("target") for i in infos.values()] + [o.target_symbol_id for o in rows])
    out = []
    for o in rows:
        info = infos.get((o.kind, str(o.ref_id)), {})
        out.append(OverriddenReference(kind=o.kind, ref_id=str(o.ref_id), file_path=info.get("path"), line=info.get("line"), name=info.get("name"),
                                       base_resolution=info.get("resolution"), base_target=_ref(refs, info.get("target")),
                                       resolution=o.resolution, target=_ref(refs, o.target_symbol_id), method=o.resolution_method,
                                       reason=o.reason_code))
    return out, page


_REF_SQL = {
    "CALL": "SELECT f.file_path AS path, r.line_number AS line, r.called_name AS name, r.resolution, r.target_symbol_id AS target "
            "FROM function_calls r JOIN files f ON f.file_id = r.source_file_id WHERE r.call_id = :i",
    "IMPORT": "SELECT f.file_path AS path, r.line_number AS line, r.module_name AS name, r.resolution, r.target_symbol_id AS target "
              "FROM imports r JOIN files f ON f.file_id = r.file_id WHERE r.import_id = :i",
    "REFERENCE": "SELECT f.file_path AS path, r.line_number AS line, r.ref_name AS name, r.resolution, r.target_symbol_id AS target "
                 "FROM entity_references r JOIN files f ON f.file_id = r.file_id WHERE r.ref_id = :i",
}


_REF_ID = {"CALL": "r.call_id", "IMPORT": "r.import_id", "REFERENCE": "r.ref_id"}


def _reference_infos(db: Session, refs: list[tuple[str, object]]) -> dict[tuple[str, str], dict]:
    """`_reference_info` for many references: one statement per kind present. (kind, str(ref_id)) -> row."""
    by_kind: dict[str, list] = {}
    for kind, ref_id in refs:
        by_kind.setdefault(kind, []).append(ref_id)
    out: dict[tuple[str, str], dict] = {}
    for kind, ids in by_kind.items():
        col = _REF_ID[kind]
        sql = _REF_SQL[kind].replace(f"WHERE {col} = :i", f"WHERE {col} = ANY(:ids)").replace("SELECT ", f"SELECT {col} AS _id, ", 1)
        for row in db.execute(text(sql), {"ids": [uuid.UUID(str(i)) for i in ids]}).mappings():
            d = dict(row)
            out.setdefault((kind, str(d.pop("_id"))), d)
    return out


def effective_relationships(db: Session, scope: SnapshotScope, symbol_id) -> EffectiveRelationships:
    sid = parse_symbol_id(symbol_id)
    sym_row = db.execute(select(Symbol, File.file_path).join(File, and_(File.repo_id == Symbol.repo_id, File.file_id == Symbol.file_id))
                         .where(Symbol.repo_id == scope.repo_id, Symbol.symbol_id == sid, in_layer(scope, File))).first()
    if sym_row is None:
        raise NotFound("Symbol not found.")
    sym, path = sym_row
    n = limits.ENTITY_RELATIONS_MAX
    truncated = False

    # ---- calls: the stored row, replaced by the override of that row when there is one
    o = aliased(PrResolutionOverride)
    caller, cf, tgt, tf = aliased(Symbol), aliased(File), aliased(Symbol), aliased(File)
    ov = and_(o.pr_snapshot_id == scope.snapshot_id, o.kind == "CALL", o.ref_id == FunctionCall.call_id)
    eff_res = case((o.ref_id.is_not(None), o.resolution), else_=FunctionCall.resolution)
    eff_target = case((o.ref_id.is_not(None), o.target_symbol_id), else_=FunctionCall.target_symbol_id)
    eff_method = case((o.ref_id.is_not(None), o.resolution_method), else_=FunctionCall.resolution_method)

    def calls(where) -> list[EffectiveCall]:
        nonlocal truncated
        rows = db.execute(
            select(FunctionCall, eff_res, eff_target, eff_method, o.ref_id.is_not(None), cf.file_path)
            .join(cf, and_(cf.repo_id == FunctionCall.repo_id, cf.file_id == FunctionCall.source_file_id))
            .outerjoin(o, ov)
            .where(FunctionCall.repo_id == scope.repo_id, in_layer(scope, cf), where)
            .order_by(cf.file_path, FunctionCall.line_number.asc().nulls_last(), FunctionCall.call_id).limit(n + 1)).all()
        truncated = truncated or len(rows) > n
        refs = _sym_refs(db, scope, [x[0].source_symbol_id for x in rows[:n]] + [x[2] for x in rows[:n]])
        res = []
        for c, r, t, m, overridden, _p in rows[:n]:
            res.append(EffectiveCall(call_id=str(c.call_id), line=c.line_number, callee_expr=c.called_name if not c.receiver else f"{c.receiver}.{c.called_name}",
                                     caller=_ref(refs, c.source_symbol_id), target=_ref(refs, t), resolution=r, method=m,
                                     overridden=bool(overridden)))
        return res

    calls_out = calls(FunctionCall.source_symbol_id == sid)
    callers = calls(and_(eff_target == sid, eff_res.in_(RESOLVED)))

    # ---- edges: a MAIN symbol with an edge override has exactly the override's edges of those types
    overrides = db.scalars(select(PrEdgeOverride).where(PrEdgeOverride.pr_snapshot_id == scope.snapshot_id)).all()
    replaced: dict[str, set[str]] = {}
    for e in overrides:
        replaced.setdefault(str(e.source_symbol_id), set()).update(e.edge_types.split(","))
    edges_out: list[EffectiveEdge] = []
    edges_in: list[EffectiveEdge] = []
    stored = db.scalars(select(Relationship).where(Relationship.repo_id == scope.repo_id,
                                                   (Relationship.source_symbol_id == sid) | (Relationship.target_symbol_id == sid))
                        .order_by(Relationship.relationship_id)).all()
    candidates = []                                                       # in the order the edges were added before batching
    for r in stored:
        src = str(r.source_symbol_id)
        if r.relationship_type in replaced.get(src, ()):
            continue                                                      # superseded by the override of its source symbol
        candidates.append((r.relationship_type, r.source_symbol_id, r.target_symbol_id, r.resolution, r.resolution_method, r.line_number, False))
    for e in overrides:
        for edge in e.edges:
            if str(e.source_symbol_id) == str(sid) or edge.get("target_symbol_id") == str(sid):
                candidates.append((edge["relationship_type"], e.source_symbol_id, uuid.UUID(edge["target_symbol_id"]), edge["resolution"],
                                   edge.get("resolution_method"), edge.get("line_number"), True))
    _add_edges(db, scope, candidates, sid, edges_out, edges_in)
    truncated = truncated or len(edges_out) > n or len(edges_in) > n
    return EffectiveRelationships(symbol=SymbolRef(symbol_id=str(sym.symbol_id), qualified_name=sym.qualified_name, type=sym.symbol_type,
                                                   file_path=path, start_line=sym.start_line or 0),
                                  calls_out=calls_out, callers=callers, edges_out=edges_out[:n], edges_in=edges_in[:n], truncated=truncated)


def _add_edges(db, scope, candidates, sid, edges_out, edges_in) -> None:
    """`_add_edge` for every candidate, with the symbol lookups and the file-visibility counts done in two statements.
    Same rule as `_add_edge`: both ends must exist, and the number of layer-visible file rows with either end's path must be at
    least the number of distinct paths (counted per path, exactly as the per-edge COUNT did)."""
    if not candidates:
        return
    refs = _sym_refs(db, scope, [c[1] for c in candidates] + [c[2] for c in candidates])
    paths = {r.file_path for r in refs.values()}
    counts: dict[str, int] = {}
    if paths:
        for p, k in db.execute(select(File.file_path, func.count()).where(File.repo_id == scope.repo_id, in_layer(scope, File),
                                                                         File.file_path.in_(sorted(paths)))
                               .group_by(File.file_path)).all():
            counts[p] = k
    for rtype, src_id, tgt_id, resolution, method, line, overridden in candidates:
        s, t = _ref(refs, src_id), _ref(refs, tgt_id)
        if s is None or t is None:                                       # an end that is not in the layer (deleted, or another repository)
            continue
        distinct = {s.file_path, t.file_path}
        if sum(counts.get(p, 0) for p in distinct) < len(distinct):
            continue
        edge = EffectiveEdge(relationship_type=rtype, source=s, target=t, resolution=resolution, method=method, line=line, overridden=overridden)
        if str(src_id) == str(sid):
            edges_out.append(edge)
        if str(tgt_id) == str(sid):
            edges_in.append(edge)


# ------------------------------------------------------------------------------------------------ impact

def impact(db: Session, scope: SnapshotScope, *, state: Optional[str], channel: Optional[str], limit: int, offset: int) -> tuple[Optional[PrImpact], Optional[PageInfo]]:
    run = _impact_run(db, scope)
    if run is None:
        return None, None
    nodes = impact_service.run_nodes(db, run.run_id, state=state, channel=channel, limit=limit + 1, offset=offset)
    rows, page = make_page(nodes, limit, offset)
    return PrImpact(run=_impact_summary(run), nodes=[ImpactNodeOut(
        node_ref=x.node_ref, channel=x.channel, node_kind=x.node_kind, state=x.state, is_seed=x.is_seed, distance=x.distance, file_path=x.file_path,
        qualified_name=x.qualified_name, symbol_type=x.symbol_type, start_line=x.start_line, symbol_id=str(x.symbol_id) if x.symbol_id else None,
        reason=x.reason, via=x.via, origin_ref=x.origin_ref, truncated=x.truncated) for x in rows]), page
