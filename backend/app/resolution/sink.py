"""
Writes resolver results into the stored rows. Flush-only (the caller owns the transaction). Language-independent:
calls and imports are the two kinds of reference every language has, and the same code stores both.

* Scoped: only rows of the given repository whose ids came from the layer view are written; a result for any
  other id is refused, so a resolver bug cannot touch another repository or snapshot.
* Diffing: a row is rewritten only when its stored result differs, so a second run on unchanged facts writes
  nothing (and `resolved_at` keeps the time the result last CHANGED).
* The CHECK constraints of migration 0006 are the last line of defence; the Resolution type already enforces the
  same rules, and evidence is written as SQL NULL or a JSON object, never JSON null.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from sqlalchemy import bindparam, delete, func, select, update
from sqlalchemy.orm import Session

from database.models import (EntityReference, File, FunctionCall, Import, ReferenceCandidate, Relationship, Symbol,
                             UnresolvedReference)

from .types import EdgeResult, HierarchyResult, LINKED, Resolution

CHUNK = 2000


@dataclass(frozen=True)
class KindSpec:
    """What differs between the reference kinds: the table, its key, what a link may point at."""
    kind: str
    model: type
    id_column: str                      # primary key column of the reference table
    candidate_column: str               # reference_candidates column naming the reference
    links_to_files: bool                # imports link to files (and symbols); calls link to symbols only


IMPORTS = KindSpec("IMPORT", Import, "import_id", "import_id", True)
CALLS = KindSpec("CALL", FunctionCall, "call_id", "call_id", False)
REFERENCES = KindSpec("REFERENCE", EntityReference, "ref_id", "ref_id", True)


@dataclass
class WriteStats:
    considered: int = 0
    changed: int = 0
    unchanged: int = 0
    candidates_written: int = 0
    changed_ids: list = field(default_factory=list)        # ids of the rows whose stored result actually changed


def _canon(evidence) -> str | None:
    return None if evidence is None else json.dumps(evidence, sort_keys=True, separators=(",", ":"))


def _signature(r: Resolution, version: int, spec: KindSpec) -> tuple:
    return (r.status, r.target_file_id if spec.links_to_files else None, r.target_symbol_id, r.method, r.reason,
            r.candidate_count, version, _canon(r.evidence))


def _chunks(items: list, n: int = CHUNK):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _check_shape(r: Resolution, spec: KindSpec) -> None:
    if not spec.links_to_files:
        if r.target_file_id is not None:
            raise ValueError(f"a {spec.kind} result links to a symbol, never to a file")
        if any(c.file_id is not None for c in r.candidates):
            raise ValueError(f"{spec.kind} candidates are symbols")


def write_results(db: Session, repo_id: uuid.UUID, spec: KindSpec, known_ids: Iterable[uuid.UUID],
                  results: Mapping[uuid.UUID, Resolution], *, version: int, overlay=None) -> WriteStats:
    model, id_col = spec.model, spec.id_column
    known = set(known_ids)
    stray = set(results) - known
    if stray:
        raise ValueError(f"{len(stray)} result(s) for {spec.kind.lower()}s that are not in the layer being resolved")
    for r in results.values():
        _check_shape(r, spec)
    stats = WriteStats(considered=len(results))
    ids = sorted(results, key=str)
    table = model.__table__
    key = table.c[id_col]
    cand_key = ReferenceCandidate.__table__.c[spec.candidate_column]

    cols = [key, table.c.resolution, table.c.target_symbol_id, table.c.resolution_method, table.c.reason_code,
            table.c.candidate_count, table.c.resolver_version, table.c.evidence]
    if spec.links_to_files:
        cols.insert(2, table.c.target_file_id)

    current: dict[uuid.UUID, tuple] = {}
    cand_now: dict[uuid.UUID, list[tuple]] = {}
    for part in _chunks(ids):
        for row in db.execute(select(*cols).where(table.c.repo_id == repo_id, key.in_(part))):
            r = dict(row._mapping)
            current[r[id_col]] = (r["resolution"], r.get("target_file_id"), r["target_symbol_id"],
                                  r["resolution_method"], r["reason_code"], r["candidate_count"],
                                  r["resolver_version"], _canon(r["evidence"]))
        for c in db.execute(select(cand_key, ReferenceCandidate.rank, ReferenceCandidate.candidate_file_id,
                                   ReferenceCandidate.candidate_symbol_id, ReferenceCandidate.reason).where(
                ReferenceCandidate.repo_id == repo_id, cand_key.in_(part))):
            cand_now.setdefault(c[0], []).append((c[1], c[2], c[3], c[4]))

    # Candidates are stored in a STABLE order: by what they are (path, qualified name, type, line), never by their
    # generated ids, which differ between two indexes of the same commit. (The resolvers' own order sorts by id.)
    cand_files = {c.file_id for r in results.values() for c in r.candidates if c.file_id}
    cand_syms = {c.symbol_id for r in results.values() for c in r.candidates if c.symbol_id}
    file_key: dict = {}
    sym_key: dict = {}
    for part in _chunks(sorted(cand_files, key=str)):
        file_key.update({fid: path for fid, path in db.execute(
            select(File.file_id, File.file_path).where(File.repo_id == repo_id, File.file_id.in_(part)))})
    for part in _chunks(sorted(cand_syms, key=str)):
        sym_key.update({sid: (path, q, t, ln or 0) for sid, path, q, t, ln in db.execute(
            select(Symbol.symbol_id, File.file_path, Symbol.qualified_name, Symbol.symbol_type, Symbol.start_line)
            .join(File, (File.repo_id == Symbol.repo_id) & (File.file_id == Symbol.file_id))
            .where(Symbol.repo_id == repo_id, Symbol.symbol_id.in_(part)))})

    def _order(c):
        if c.symbol_id:
            return (0, *sym_key.get(c.symbol_id, ("", "", "", 0)), c.reason or "")
        return (1, file_key.get(c.file_id, ""), "", "", 0, c.reason or "")

    def cand_rows(r: Resolution):
        return [(i, c.file_id, c.symbol_id, c.reason) for i, c in enumerate(sorted(r.candidates, key=_order))]

    changed: list[uuid.UUID] = []
    for rid in ids:
        r = results[rid]
        same = current.get(rid) == _signature(r, version, spec) and sorted(
            cand_now.get(rid, []), key=lambda t: t[0]) == cand_rows(r)
        if same:
            stats.unchanged += 1
        else:
            changed.append(rid)
    if overlay is not None:
        # A PR job: results for MAIN rows are never written, they become overrides (see overlay_ctx.py).
        diverted = [rid for rid in changed if not overlay.owns_row(spec.kind, rid)]
        for rid in diverted:
            r = results[rid]
            overlay.resolution_overrides[(spec.kind, rid)] = dict(
                resolution=r.status, target_file_id=r.target_file_id if spec.links_to_files else None,
                target_symbol_id=r.target_symbol_id, resolution_method=r.method, reason_code=r.reason,
                candidate_count=r.candidate_count, evidence=r.evidence, resolver_version=version,
                candidates=[dict(rank=rank, file_id=str(fid) if fid else None, symbol_id=str(sid) if sid else None,
                                 reason=reason) for rank, fid, sid, reason in cand_rows(r)])
        gone = set(diverted)
        changed = [rid for rid in changed if rid not in gone]
    stats.changed = len(changed)
    stats.changed_ids = list(changed)

    if changed:
        values = dict(resolution=bindparam("v_resolution"), target_symbol_id=bindparam("v_symbol"),
                      resolution_method=bindparam("v_method"), reason_code=bindparam("v_reason"),
                      candidate_count=bindparam("v_count"),
                      evidence=bindparam("v_evidence", type_=table.c.evidence.type),
                      resolver_version=bindparam("v_version"), resolved_at=func.now())
        if spec.links_to_files:
            values["target_file_id"] = bindparam("v_file")
        # a Core statement: the ORM would treat executemany as a bulk update by primary key
        stmt = update(table).where(table.c.repo_id == repo_id, key == bindparam("b_id")).values(**values)
        for part in _chunks(changed):
            db.execute(delete(ReferenceCandidate).where(ReferenceCandidate.repo_id == repo_id, cand_key.in_(part)))
            batch = []
            for rid in part:
                r = results[rid]
                row = dict(b_id=rid, v_resolution=r.status, v_symbol=r.target_symbol_id, v_method=r.method,
                           v_reason=r.reason, v_count=r.candidate_count, v_evidence=r.evidence, v_version=version)
                if spec.links_to_files:
                    row["v_file"] = r.target_file_id
                batch.append(row)
            db.execute(stmt, batch)
            rows = [dict(repo_id=repo_id, **{spec.candidate_column: rid}, rank=rank, candidate_file_id=fid,
                         candidate_symbol_id=sid, reason=reason)
                    for rid in part for rank, fid, sid, reason in cand_rows(results[rid])]
            if rows:
                db.execute(ReferenceCandidate.__table__.insert(), rows)
                stats.candidates_written += len(rows)
    return stats


def write_import_results(db, repo_id, known_ids, results, *, version: int, overlay=None) -> WriteStats:
    return write_results(db, repo_id, IMPORTS, known_ids, results, version=version, overlay=overlay)


def write_call_results(db, repo_id, known_ids, results, *, version: int, overlay=None) -> WriteStats:
    return write_results(db, repo_id, CALLS, known_ids, results, version=version, overlay=overlay)


def write_reference_results(db, repo_id, known_ids, results, *, version: int, overlay=None) -> WriteStats:
    return write_results(db, repo_id, REFERENCES, known_ids, results, version=version, overlay=overlay)


def _divert_main_edges(overlay, types: tuple, desired: dict, current: dict, version: int, bases_now=None, bases_want=None):
    """
    A PR job: edges whose source is a MAIN symbol are not written. For each such symbol whose stored edges (of `types`) or
    unresolved bases differ from the desired ones, the COMPLETE desired set becomes an override. Returns (desired, current)
    reduced to the overlay's own symbols, which are written in place as usual.
    """
    tkey = ",".join(sorted(types))
    main_sources = {k[0] for k in {*desired, *current} if not overlay.owns_symbol(k[0])}
    if bases_now is not None:
        main_sources |= {c for c in {*bases_now, *bases_want} if not overlay.owns_symbol(c)}
    for src in main_sources:
        want = {k: v for k, v in desired.items() if k[0] == src}
        have = {k: v for k, v in current.items() if k[0] == src}
        same = set(want) == set(have) and all(
            have[k][1:] == (w["resolution"], w["resolution_method"], _canon(w["evidence"]), w["line_number"], version)
            for k, w in want.items())
        if bases_now is not None:
            same = same and sorted(bases_now.get(src, []), key=str) == sorted(bases_want.get(src, []), key=str)
        if same:
            continue
        overlay.edge_overrides[(src, tkey)] = dict(
            edges=[dict(target_symbol_id=str(k[1]), relationship_type=k[2], resolution=w["resolution"],
                        resolution_method=w["resolution_method"], evidence=w["evidence"], line_number=w["line_number"],
                        resolver_version=version) for k, w in sorted(want.items(), key=lambda kv: str(kv[0]))],
            unresolved_bases=[dict(reference_name=n, reference_type=t, line_number=ln, resolution_status=st)
                              for n, t, ln, st in sorted(bases_want.get(src, []), key=str)] if bases_now is not None else [])
    own = lambda d: {k: v for k, v in d.items() if overlay.owns_symbol(k[0])}      # noqa: E731
    return own(desired), own(current)


# ---------------------------------------------------------------------------- derived edges (STYLES, ...)

@dataclass
class EdgeWriteStats:
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0


def write_edges(db: Session, repo_id: uuid.UUID, known_symbol_ids: Iterable[uuid.UUID], result: EdgeResult, *,
                edge_types: Iterable[str], version: int, owned_symbol_ids: Iterable[uuid.UUID] | None = None,
                overlay=None) -> EdgeWriteStats:
    """
    Make the stored edges of `edge_types` whose SOURCE is one of `owned_symbol_ids` equal to `result` (same scoping rules as
    `write_hierarchy`: sources outside the owned set are never read, changed or deleted; targets must be in the layer).
    """
    types = tuple(edge_types)
    known = set(known_symbol_ids)
    owned = set(owned_symbol_ids) if owned_symbol_ids is not None else known
    for e in result.edges:
        if e.relation not in types:
            raise ValueError(f"edge type {e.relation!r} is not one this resolver owns")
        if e.source_id not in owned or e.target_id not in known:
            raise ValueError("an edge refers to a symbol outside the layer being resolved")
    desired = {(e.source_id, e.target_id, e.relation): dict(resolution=e.status, resolution_method=e.method,
                                                            evidence=e.evidence, line_number=e.line)
               for e in result.edges}
    stats = EdgeWriteStats()
    rel = Relationship.__table__
    ids = sorted(owned, key=str)
    current: dict[tuple, tuple] = {}
    for part in _chunks(ids):
        for row in db.execute(select(rel.c.relationship_id, rel.c.source_symbol_id, rel.c.target_symbol_id,
                                     rel.c.relationship_type, rel.c.resolution, rel.c.resolution_method, rel.c.evidence,
                                     rel.c.line_number, rel.c.resolver_version).where(
                rel.c.repo_id == repo_id, rel.c.source_symbol_id.in_(part), rel.c.relationship_type.in_(types))):
            current[(row.source_symbol_id, row.target_symbol_id, row.relationship_type)] = (
                row.relationship_id, row.resolution, row.resolution_method, _canon(row.evidence), row.line_number,
                row.resolver_version)
    if overlay is not None:
        desired, current = _divert_main_edges(overlay, types, desired, current, version)
    to_delete = [v[0] for k, v in current.items() if k not in desired]
    inserts, updates = [], []
    for key, want in desired.items():
        have = current.get(key)
        if have is None:
            inserts.append(dict(repo_id=repo_id, source_symbol_id=key[0], target_symbol_id=key[1],
                                relationship_type=key[2], resolver_version=version, **want))
        elif have[1:] != (want["resolution"], want["resolution_method"], _canon(want["evidence"]), want["line_number"],
                          version):
            updates.append(dict(b_id=have[0], v_resolution=want["resolution"], v_method=want["resolution_method"],
                                v_evidence=want["evidence"], v_line=want["line_number"], v_version=version))
        else:
            stats.unchanged += 1
    for part in _chunks(to_delete):
        db.execute(delete(rel).where(rel.c.repo_id == repo_id, rel.c.relationship_id.in_(part)))
    for part in _chunks(inserts):
        db.execute(rel.insert(), part)
    if updates:
        db.execute(update(rel).where(rel.c.repo_id == repo_id, rel.c.relationship_id == bindparam("b_id")).values(
            resolution=bindparam("v_resolution"), resolution_method=bindparam("v_method"),
            evidence=bindparam("v_evidence", type_=rel.c.evidence.type), line_number=bindparam("v_line"),
            resolver_version=bindparam("v_version")), updates)
    stats.added, stats.updated, stats.removed = len(inserts), len(updates), len(to_delete)
    return stats


# ---------------------------------------------------------------------------- class hierarchy

BASE_REFERENCE_TYPE = "BASE_CLASS"
_STATUS_TO_REFERENCE = {"EXTERNAL": "EXTERNAL", "AMBIGUOUS": "AMBIGUOUS", "UNRESOLVED": "UNRESOLVED"}


@dataclass
class HierarchyWriteStats:
    edges_added: int = 0
    edges_updated: int = 0
    edges_removed: int = 0
    edges_unchanged: int = 0
    bases_recorded: int = 0          # base references that did not link (external, ambiguous, unresolved)


def write_hierarchy(db: Session, repo_id: uuid.UUID, known_symbol_ids: Iterable[uuid.UUID], result: HierarchyResult, *,
                    version: int, owned_symbol_ids: Iterable[uuid.UUID] | None = None, overlay=None) -> HierarchyWriteStats:
    """
    Make the stored class-hierarchy facts of the layer equal to `result`:
      * linked bases   -> `relationships` rows (INHERITS / IMPLEMENTS), overrides -> OVERRIDES rows
      * other bases    -> `unresolved_references` rows of type BASE_CLASS (relationships need both endpoints)
    Scoped to the symbols of the layer: rows whose source is not one of them are never read, changed or deleted.
    `known_symbol_ids` is every symbol of the layer (what a result may point at); `owned_symbol_ids` (default: the same)
    are the symbols whose stored facts this call replaces. An incremental run owns only the symbols of the files it
    re-resolved, but their bases and overrides may point at symbols in files it did not touch.
    """
    known = set(known_symbol_ids)
    owned = set(owned_symbol_ids) if owned_symbol_ids is not None else known
    stats = HierarchyWriteStats()
    types = ("INHERITS", "IMPLEMENTS", "OVERRIDES")
    for b in result.bases:
        if b.class_symbol_id not in owned or (b.resolution.target_symbol_id is not None and b.resolution.target_symbol_id not in known):
            raise ValueError("a base resolution refers to a symbol outside the layer being resolved")
    for o in result.overrides:
        if o.method_id not in owned or o.overridden_id not in known:
            raise ValueError("an override edge refers to a symbol outside the layer being resolved")

    desired: dict[tuple, dict] = {}
    unresolved: dict[uuid.UUID, list[tuple]] = {}
    for b in result.bases:
        r = b.resolution
        if r.status in LINKED:
            desired[(b.class_symbol_id, r.target_symbol_id, b.relation)] = dict(
                resolution=r.status, resolution_method=r.method, evidence=r.evidence, line_number=b.line)
        else:
            unresolved.setdefault(b.class_symbol_id, []).append(
                (b.text[:255], BASE_REFERENCE_TYPE, b.line, _STATUS_TO_REFERENCE[r.status]))
    for o in result.overrides:
        desired[(o.method_id, o.overridden_id, "OVERRIDES")] = dict(
            resolution=o.status, resolution_method=o.method, evidence=o.evidence, line_number=o.line)

    rel = Relationship.__table__
    ids = sorted(owned, key=str)
    current: dict[tuple, tuple] = {}
    for part in _chunks(ids):
        for row in db.execute(select(rel.c.relationship_id, rel.c.source_symbol_id, rel.c.target_symbol_id,
                                     rel.c.relationship_type, rel.c.resolution, rel.c.resolution_method,
                                     rel.c.evidence, rel.c.line_number, rel.c.resolver_version).where(
                rel.c.repo_id == repo_id, rel.c.source_symbol_id.in_(part), rel.c.relationship_type.in_(types))):
            current[(row.source_symbol_id, row.target_symbol_id, row.relationship_type)] = (
                row.relationship_id, row.resolution, row.resolution_method, _canon(row.evidence), row.line_number,
                row.resolver_version)

    # bases that did not link, as stored now (needed before the overlay split below)
    ur = UnresolvedReference.__table__
    now: dict[uuid.UUID, list[tuple]] = {}
    for part in _chunks(ids):
        for row in db.execute(select(ur.c.source_symbol_id, ur.c.reference_name, ur.c.reference_type, ur.c.line_number,
                                     ur.c.resolution_status).where(
                ur.c.repo_id == repo_id, ur.c.source_symbol_id.in_(part), ur.c.reference_type == BASE_REFERENCE_TYPE)):
            now.setdefault(row.source_symbol_id, []).append((row.reference_name, row.reference_type, row.line_number,
                                                             row.resolution_status))
    if overlay is not None:
        desired, current = _divert_main_edges(overlay, types, desired, current, version, now, unresolved)
        now = {c: v for c, v in now.items() if overlay.owns_symbol(c)}
        unresolved = {c: v for c, v in unresolved.items() if overlay.owns_symbol(c)}
    to_delete = [v[0] for k, v in current.items() if k not in desired]
    inserts, updates = [], []
    for key, want in desired.items():
        have = current.get(key)
        if have is None:
            inserts.append(dict(repo_id=repo_id, source_symbol_id=key[0], target_symbol_id=key[1], relationship_type=key[2],
                                resolver_version=version, **want))
        elif have[1:] != (want["resolution"], want["resolution_method"], _canon(want["evidence"]), want["line_number"], version):
            updates.append(dict(b_id=have[0], v_resolution=want["resolution"], v_method=want["resolution_method"],
                                v_evidence=want["evidence"], v_line=want["line_number"], v_version=version))
        else:
            stats.edges_unchanged += 1
    for part in _chunks(to_delete):
        db.execute(delete(rel).where(rel.c.repo_id == repo_id, rel.c.relationship_id.in_(part)))
    if inserts:
        db.execute(rel.insert(), inserts)
    if updates:
        db.execute(update(rel).where(rel.c.repo_id == repo_id, rel.c.relationship_id == bindparam("b_id")).values(
            resolution=bindparam("v_resolution"), resolution_method=bindparam("v_method"),
            evidence=bindparam("v_evidence", type_=rel.c.evidence.type), line_number=bindparam("v_line"),
            resolver_version=bindparam("v_version")), updates)
    stats.edges_added, stats.edges_updated, stats.edges_removed = len(inserts), len(updates), len(to_delete)

    # bases that did not link: replace per class when anything differs
    stale = [c for c in set(now) | set(unresolved) if sorted(now.get(c, []), key=str) != sorted(unresolved.get(c, []), key=str)]
    for part in _chunks(stale):
        db.execute(delete(ur).where(ur.c.repo_id == repo_id, ur.c.reference_type == BASE_REFERENCE_TYPE,
                                    ur.c.source_symbol_id.in_(part)))
    rows = [dict(repo_id=repo_id, source_symbol_id=c, reference_name=name, reference_type=typ, line_number=line,
                 resolution_status=status) for c in stale for name, typ, line, status in unresolved.get(c, [])]
    if rows:
        db.execute(ur.insert(), rows)
    stats.bases_recorded = sum(len(v) for v in unresolved.values())
    return stats
