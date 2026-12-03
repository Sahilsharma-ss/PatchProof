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
from dataclasses import dataclass
from typing import Iterable, Mapping

from sqlalchemy import bindparam, delete, func, select, update
from sqlalchemy.orm import Session

from database.models import FunctionCall, Import, ReferenceCandidate

from .types import Resolution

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


@dataclass
class WriteStats:
    considered: int = 0
    changed: int = 0
    unchanged: int = 0
    candidates_written: int = 0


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
                  results: Mapping[uuid.UUID, Resolution], *, version: int) -> WriteStats:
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

    def cand_rows(r: Resolution):
        return [(i, c.file_id, c.symbol_id, c.reason) for i, c in enumerate(r.candidates)]

    changed: list[uuid.UUID] = []
    for rid in ids:
        r = results[rid]
        same = current.get(rid) == _signature(r, version, spec) and sorted(
            cand_now.get(rid, []), key=lambda t: t[0]) == cand_rows(r)
        if same:
            stats.unchanged += 1
        else:
            changed.append(rid)
    stats.changed = len(changed)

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


def write_import_results(db, repo_id, known_ids, results, *, version: int) -> WriteStats:
    return write_results(db, repo_id, IMPORTS, known_ids, results, version=version)


def write_call_results(db, repo_id, known_ids, results, *, version: int) -> WriteStats:
    return write_results(db, repo_id, CALLS, known_ids, results, version=version)
