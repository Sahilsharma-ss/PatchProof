"""
PR overlays (docs/23, section 9; corrections 2, 3, 6, 9).

A PR is a snapshot of kind PR that stores ONLY the files the pull request adds, modifies or deletes (a deleted file is a
tombstone row). Everything else is read from MAIN through `effective_files`. MAIN is never written by a PR job.

Resolution is exact, not approximated: the WHOLE layered view (MAIN files the PR did not replace, plus the overlay files) is
resolved from scratch, and each result is routed by who owns the row:
  * rows of the overlay's own files are written in place (they are new rows);
  * a row of a MAIN file (including files the PR did not touch) whose result differs from what MAIN stores is NOT written:
    it becomes an override (`pr_resolution_overrides` / `pr_edge_overrides`), which the effective view applies (correction 2).
So the effective view equals a fresh full index of the PR's tree (proved by the differential tests), and a call in an unchanged
file that now reaches a new symbol, or an import whose module the PR deleted, is represented, not missed.

Consistent base (correction 3): the overlay records MAIN's `index_generation`. The build takes a share lock on MAIN's snapshot
row (MAIN publication takes the exclusive lock first, so it waits) and refuses to publish if the generation moved. When MAIN
later advances, the overlay is STALE: `require_current` refuses to serve it and `requeue_stale_overlays` schedules a rebuild
against the new base. A base commit sha alone would not do: the stored facts are mutable.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.orm import Session

from app.impact import service as impact_service
from app.indexing import queue
from app.indexing.canonical import tree_digest
from app.indexing.plan import build_plan
from app.resolution.overlay_ctx import OverlayCtx
from app.resolution.service import resolve_incremental
from app.services.parser.isolation import resolve_budget
from app.services.parser.parser_manager import ParserManager
from app.services.repository_persistence import persist_parse_result
from database.models import PrEdgeOverride, PrResolutionOverride, Snapshot

logger = logging.getLogger("patchproof.overlay")


class OverlayError(RuntimeError):
    pass


class BaseUntrusted(OverlayError):
    """MAIN's stored tree digest does not match its rows: a PR cannot be layered on it until MAIN is repaired."""


class StaleBase(OverlayError):
    """MAIN moved while the overlay was being built (or since): rebuild against the new base."""


class StaleOverlay(OverlayError):
    """The overlay was built against an older MAIN generation and must not be served."""


class TreeMismatch(OverlayError):
    pass


@dataclass
class OverlayOutcome:
    pr_snapshot_id: object = None
    base_generation: int = 0
    added: int = 0
    modified: int = 0
    deleted: int = 0
    resolution_overrides: int = 0
    edge_overrides: int = 0
    impact_run: object | None = None
    seconds: dict = field(default_factory=dict)


_TOMBSTONE = ("repo_id", "file_path", "file_name", "extension", "language", "content_hash", "parser_version", "git_blob_sha",
              "size_bytes", "line_count", "is_test", "parse_status", "module_name", "package_name")


def build_overlay(repo_id, *, pr_number: int, workspace: Path, head_sha: str, claim: queue.Claim | None = None,
                  budget="env", session_factory=None, with_impact: bool = True) -> OverlayOutcome:
    """Build (or rebuild) the overlay of pull request `pr_number` whose head is checked out in `workspace`."""
    if session_factory is None:
        from database.connection import SessionLocal as session_factory
    t0 = time.perf_counter()
    out = OverlayOutcome()
    manager = ParserManager(repo_root=workspace, budget=resolve_budget() if budget == "env" else budget)

    with session_factory() as db:
        main = db.scalar(select(Snapshot).where(Snapshot.repo_id == repo_id, Snapshot.kind == "MAIN"))
        if main is None or main.status != "READY":
            raise OverlayError("the repository has no READY MAIN snapshot to layer a pull request on")
        main_id, base_generation, base_sha = main.snapshot_id, main.index_generation, main.commit_sha
        plan = build_plan(db, repo_id, main_id, manager, workspace)
    if plan.baseline_untrusted:
        raise BaseUntrusted("MAIN's stored tree digest does not match its rows")
    changed = sorted({*plan.added, *plan.modified})
    out.added, out.modified, out.deleted = len(plan.added), len(plan.modified), len(plan.deleted)
    out.base_generation = base_generation
    result = manager.parse_repository(only=changed) if changed else None
    out.seconds["parse"] = time.perf_counter() - t0

    with session_factory() as db:
        try:
            t1 = time.perf_counter()
            # MAIN publication takes this row FOR UPDATE before it writes anything, so holding it FOR SHARE keeps MAIN's rows
            # still while the layered view is resolved against them.
            gen = db.execute(text("SELECT index_generation FROM snapshots WHERE snapshot_id = :m FOR SHARE"), {"m": main_id}).scalar()
            if gen != base_generation:
                raise StaleBase(f"MAIN moved from generation {base_generation} to {gen} during the overlay build")
            if claim is not None and not queue.verify_lease(db, claim):
                raise queue.LeaseLost("job lease lost before publication")

            db.execute(delete(Snapshot).where(Snapshot.repo_id == repo_id, Snapshot.kind == "PR", Snapshot.pr_number == pr_number))
            pr = Snapshot(repo_id=repo_id, kind="PR", commit_sha=head_sha, head_sha=head_sha, base_snapshot_id=main_id,
                          base_commit_sha=base_sha, pr_number=pr_number, base_generation=base_generation, status="BUILDING")
            db.add(pr)
            db.flush()
            pr_id = pr.snapshot_id
            out.pr_snapshot_id = pr_id

            if result is not None:
                persist_parse_result(db, repo_id, pr_id, result, workspace, detect_deletions=False)
            for kind, paths in (("MODIFIED", plan.modified), ("ADDED", plan.added)):
                if paths:
                    db.execute(text("UPDATE files SET change_type = :k WHERE snapshot_id = :s AND file_path = ANY(:p)"),
                               {"k": kind, "s": pr_id, "p": list(paths)})
            if plan.deleted:
                cols = ", ".join(_TOMBSTONE)
                db.execute(text(f"""INSERT INTO files ({cols}, snapshot_id, change_type)
                                    SELECT {cols}, :pr, 'DELETED' FROM files WHERE snapshot_id = :m AND file_path = ANY(:p)"""),
                           {"pr": pr_id, "m": main_id, "p": list(plan.deleted)})

            ctx = _owned(db, repo_id, pr_id)
            resolve_incremental(db, repo_id, pr_id, full=True, overlay=ctx)
            out.resolution_overrides, out.edge_overrides = len(ctx.resolution_overrides), len(ctx.edge_overrides)
            _store_overrides(db, pr_id, ctx)

            effective = {p: b for p, b in db.execute(text("SELECT file_path, git_blob_sha FROM effective_files(:s)"), {"s": pr_id})}
            if tree_digest({p: (b or "") for p, b in effective.items()}) != plan.digest:
                raise TreeMismatch("the effective files of the overlay differ from the pull request's tree")
            db.execute(update(Snapshot).where(Snapshot.snapshot_id == pr_id).values(
                status="READY", ready_at=func.now(), tree_digest=plan.digest))
            db.commit()
            out.seconds["apply"] = time.perf_counter() - t1
        except Exception:
            db.rollback()
            raise

    if with_impact and (changed or plan.deleted):
        out.impact_run = _impact(session_factory, repo_id, main_id, base_generation, pr_id, changed, plan.deleted, workspace,
                                 base_sha, head_sha, pr_number)
    out.seconds["total"] = time.perf_counter() - t0
    return out


def _owned(db: Session, repo_id, pr_id) -> OverlayCtx:
    ctx = OverlayCtx(pr_snapshot_id=pr_id)
    own = "SELECT file_id FROM files WHERE snapshot_id = :s"
    for kind, sql in (("CALL", f"SELECT call_id FROM function_calls WHERE source_file_id IN ({own})"),
                      ("IMPORT", f"SELECT import_id FROM imports WHERE file_id IN ({own})"),
                      ("REFERENCE", f"SELECT ref_id FROM entity_references WHERE file_id IN ({own})")):
        ctx.owned_rows[kind] = {r[0] for r in db.execute(text(sql), {"s": pr_id})}
    ctx.owned_symbols = {r[0] for r in db.execute(text(f"SELECT symbol_id FROM symbols WHERE file_id IN ({own})"), {"s": pr_id})}
    return ctx


def _store_overrides(db: Session, pr_id, ctx: OverlayCtx) -> None:
    rows = [dict(pr_snapshot_id=pr_id, kind=kind, ref_id=rid, **payload) for (kind, rid), payload in sorted(
        ctx.resolution_overrides.items(), key=lambda kv: (kv[0][0], str(kv[0][1])))]
    for i in range(0, len(rows), 2000):
        db.execute(insert(PrResolutionOverride.__table__), rows[i:i + 2000])
    edges = [dict(pr_snapshot_id=pr_id, source_symbol_id=sid, edge_types=types, **payload)
             for (sid, types), payload in sorted(ctx.edge_overrides.items(), key=lambda kv: (str(kv[0][0]), kv[0][1]))]
    for i in range(0, len(edges), 2000):
        db.execute(insert(PrEdgeOverride.__table__), edges[i:i + 2000])


def _impact(session_factory, repo_id, main_id, base_generation, pr_id, changed, deleted, workspace, base_sha, head_sha, pr_number):
    """Impact of the PR on the base graph. Skipped when MAIN moved meanwhile (the overlay is stale anyway)."""
    try:
        with session_factory() as db:
            if db.scalar(select(Snapshot.index_generation).where(Snapshot.snapshot_id == main_id)) != base_generation:
                return None
            prep = impact_service.prepare(db, repo_id, main_id, sorted({*changed, *deleted}), generation=base_generation,
                                          workspace=workspace)
        if prep is None:
            return None
        return impact_service.run_for_change(session_factory, prep, pr_id, kind="PR", generation=base_generation,
                                             base_commit_sha=base_sha, head_commit_sha=head_sha, pr_number=pr_number,
                                             own_rows_only=True)
    except Exception:                                                  # noqa: BLE001 - impact never blocks the overlay
        logger.exception("PR impact analysis failed for repository %s #%s", repo_id, pr_number)
        return None


# ---- consistency, drift, lifecycle -----------------------------------------------------------------------------------

def is_current(db: Session, pr_snapshot_id) -> bool:
    return bool(db.scalar(text("""SELECT p.status = 'READY' AND p.base_generation = m.index_generation
                                  FROM snapshots p JOIN snapshots m ON m.snapshot_id = p.base_snapshot_id AND m.kind = 'MAIN'
                                  WHERE p.snapshot_id = :p AND p.kind = 'PR'"""), {"p": pr_snapshot_id}))


def require_current(db: Session, pr_snapshot_id) -> None:
    """Raise unless the overlay is READY and was built against MAIN's current generation (correction 3)."""
    if not is_current(db, pr_snapshot_id):
        raise StaleOverlay("the pull request layer was built against an older base and must be rebuilt before use")


def stale_overlays(db: Session, repo_id) -> list[tuple[int, str]]:
    """(pr_number, head sha) of every PR layer of the repository that is not current."""
    return [(r.pr_number, r.head_sha) for r in db.execute(text("""
        SELECT p.pr_number, p.head_sha FROM snapshots p
        LEFT JOIN snapshots m ON m.repo_id = p.repo_id AND m.kind = 'MAIN'
        WHERE p.repo_id = :r AND p.kind = 'PR'
          AND (p.base_snapshot_id IS DISTINCT FROM m.snapshot_id OR p.base_generation IS DISTINCT FROM m.index_generation
               OR p.status <> 'READY')"""), {"r": repo_id})]


def requeue_stale_overlays(session_factory, repo_id) -> int:
    """After MAIN advanced: schedule a rebuild of every stale PR layer (one queued job per pull request)."""
    n = 0
    with session_factory() as db:
        for number, head in stale_overlays(db, repo_id):
            queue.enqueue(db, repo_id, "PR_OVERLAY", lane=f"PR:{number}", target_ref=f"refs/pull/{number}/head",
                          target_sha=head if head and len(head) == 40 else None, payload={"pr_number": number, "action": "sync", "reason": "base moved"})
            n += 1
        db.commit()
    return n


def delete_overlay(db: Session, repo_id, pr_number: int) -> int:
    """Remove a PR layer (closed or merged): its files, their facts and its overrides go with the snapshot (cascade)."""
    n = db.execute(delete(Snapshot).where(Snapshot.repo_id == repo_id, Snapshot.kind == "PR", Snapshot.pr_number == pr_number)).rowcount
    db.commit()
    return n
