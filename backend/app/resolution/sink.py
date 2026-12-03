"""
Writes resolver results into the stored rows. Flush-only (the caller owns the transaction).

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

from database.models import Import, ReferenceCandidate

from .types import Resolution

CHUNK = 2000


@dataclass
class WriteStats:
    considered: int = 0
    changed: int = 0
    unchanged: int = 0
    candidates_written: int = 0


def _canon(evidence) -> str | None:
    return None if evidence is None else json.dumps(evidence, sort_keys=True, separators=(",", ":"))


def _signature(r: Resolution, version: int) -> tuple:
    return (r.status, r.target_file_id, r.target_symbol_id, r.method, r.reason, r.candidate_count, version,
            _canon(r.evidence))


def _chunks(items: list, n: int = CHUNK):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def write_import_results(db: Session, repo_id: uuid.UUID, known_ids: Iterable[uuid.UUID],
                         results: Mapping[uuid.UUID, Resolution], *, version: int) -> WriteStats:
    known = set(known_ids)
    stray = set(results) - known
    if stray:
        raise ValueError(f"{len(stray)} result(s) for imports that are not in the layer being resolved")
    stats = WriteStats(considered=len(results))
    ids = sorted(results, key=str)

    current: dict[uuid.UUID, tuple] = {}
    cand_now: dict[uuid.UUID, list[tuple]] = {}
    for part in _chunks(ids):
        for row in db.execute(select(
                Import.import_id, Import.resolution, Import.target_file_id, Import.target_symbol_id,
                Import.resolution_method, Import.reason_code, Import.candidate_count, Import.resolver_version,
                Import.evidence).where(Import.repo_id == repo_id, Import.import_id.in_(part))):
            current[row[0]] = (row[1], row[2], row[3], row[4], row[5], row[6], row[7], _canon(row[8]))
        for c in db.execute(select(ReferenceCandidate.import_id, ReferenceCandidate.rank,
                                   ReferenceCandidate.candidate_file_id, ReferenceCandidate.candidate_symbol_id,
                                   ReferenceCandidate.reason).where(
                ReferenceCandidate.repo_id == repo_id, ReferenceCandidate.import_id.in_(part))):
            cand_now.setdefault(c[0], []).append((c[1], c[2], c[3], c[4]))

    def cand_rows(r: Resolution):
        return [(i, c.file_id, c.symbol_id, c.reason) for i, c in enumerate(r.candidates)]

    changed: list[uuid.UUID] = []
    for iid in ids:
        r = results[iid]
        same = current.get(iid) == _signature(r, version) and sorted(
            cand_now.get(iid, []), key=lambda t: t[0]) == cand_rows(r)
        if same:
            stats.unchanged += 1
        else:
            changed.append(iid)
    stats.changed = len(changed)

    if changed:
        table = Import.__table__            # a Core statement: the ORM would treat executemany as a bulk update by primary key
        stmt = (update(table).where(table.c.repo_id == repo_id, table.c.import_id == bindparam("b_id"))
                .values(resolution=bindparam("v_resolution"), target_file_id=bindparam("v_file"),
                        target_symbol_id=bindparam("v_symbol"), resolution_method=bindparam("v_method"),
                        reason_code=bindparam("v_reason"), candidate_count=bindparam("v_count"),
                        evidence=bindparam("v_evidence", type_=table.c.evidence.type),
                        resolver_version=bindparam("v_version"), resolved_at=func.now()))
        for part in _chunks(changed):
            db.execute(delete(ReferenceCandidate).where(
                ReferenceCandidate.repo_id == repo_id, ReferenceCandidate.import_id.in_(part)))
            db.execute(stmt, [dict(b_id=i, v_resolution=results[i].status, v_file=results[i].target_file_id,
                                   v_symbol=results[i].target_symbol_id, v_method=results[i].method,
                                   v_reason=results[i].reason, v_count=results[i].candidate_count,
                                   v_evidence=results[i].evidence, v_version=version) for i in part])
            rows = [dict(repo_id=repo_id, import_id=i, rank=rank, candidate_file_id=fid, candidate_symbol_id=sid,
                         reason=reason)
                    for i in part for rank, fid, sid, reason in cand_rows(results[i])]
            if rows:
                db.execute(ReferenceCandidate.__table__.insert(), rows)
                stats.candidates_written += len(rows)
    return stats
