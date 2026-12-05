"""
The incremental indexing engine (docs/23, sections 3 to 5 and 11).

    plan      tree on disk vs the files recorded in the database                    (plan.py)
    parse     only added, modified and retried files, isolated and budgeted          (outside any transaction)
    apply     ONE transaction: lock + compare-and-swap on the snapshot generation, lease fencing, replace the delta's
              facts, delete removed files, re-resolve the dirty set, verify the tree digest, publish
    publish   the commit itself: readers see the old state or the new one, never a mixture

Facts are a deterministic function of the tree and the parser/resolver versions; `tests/integration/indexing` proves
that by comparing every incremental result with a fresh full index (canonical dump, exact equality).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.indexing import queue
from app.indexing.plan import Plan, build_plan, db_entries
from app.indexing.canonical import tree_digest
from app.resolution.service import ChangeSet, coverage_counts, refresh_statistics, resolve_incremental
from app.services.parse_stage import BULK_CHANGE_FILES, ScanAlreadyRunning, _summary, ensure_main_snapshot
from app.services.parser.isolation import ExtractionBudget, resolve_budget
from app.services.parser.parser_manager import ParserManager
from app.services.repository_persistence import PersistStats, delete_paths, persist_parse_result
from database.models import Repository, Scan, Snapshot

logger = logging.getLogger("patchproof.indexing")


class StaleBase(RuntimeError):
    """The snapshot moved since the plan was made (compare-and-swap failed); the job is retried from a fresh plan."""


class TreeMismatch(RuntimeError):
    """After applying the delta the database tree differs from the tree on disk: nothing is published."""


@dataclass
class IndexOutcome:
    scan_id: object = None
    commit_sha: str = ""
    generation: int = 0
    added: int = 0
    modified: int = 0
    retried: int = 0
    deleted: int = 0
    unchanged: int = 0
    parsed: int = 0
    failed: int = 0
    noop: bool = False
    seconds: dict = field(default_factory=dict)
    extraction: dict = field(default_factory=dict)
    persist: PersistStats | None = None


def _lock_snapshot(db: Session, snapshot_id, expected_generation: int) -> None:
    row = db.execute(text("SELECT index_generation FROM snapshots WHERE snapshot_id = :s FOR UPDATE"),
                     {"s": snapshot_id}).first()
    if row is None or row[0] != expected_generation:
        raise StaleBase(f"snapshot generation is {row[0] if row else None}, the plan was made at {expected_generation}")


def index_workspace(repo_id, *, workspace: Path, commit_sha: str, branch: str | None = None,
                    claim: queue.Claim | None = None, budget="env", session_factory=None,
                    full: bool = False) -> IndexOutcome:
    """
    Bring MAIN to the tree in `workspace` (already at `commit_sha`). Parses only what changed.
    `claim`: the job's lease; the publishing transaction fails if it was lost. `full=True` re-extracts everything.
    """
    if session_factory is None:
        from database.connection import SessionLocal as session_factory
    out = IndexOutcome(commit_sha=commit_sha)
    t0 = time.perf_counter()
    manager = ParserManager(repo_root=workspace, budget=resolve_budget() if budget == "env" else budget)

    with session_factory() as db:
        snap = ensure_main_snapshot(db, repo_id, commit_sha, branch)
        db.commit()
        snapshot_id = snap.snapshot_id
        was_ready = snap.status == "READY"
        plan = build_plan(db, repo_id, snapshot_id, manager, workspace)
        if full:
            plan.modified = sorted(set(plan.modified) | (set(plan.entries) - set(plan.added)))
            plan.retry, plan.unchanged = [], 0
        out.seconds["plan"] = time.perf_counter() - t0
        from_commit = snap.commit_sha if was_ready else None
        commit_differs = snap.commit_sha != commit_sha

        scan = Scan(repo_id=repo_id, snapshot_id=snapshot_id, scan_type="INCREMENTAL" if plan.entries and was_ready else "FULL",
                    status="RUNNING", from_commit_sha=from_commit, to_commit_sha=commit_sha)
        db.add(scan)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise ScanAlreadyRunning(f"snapshot {snapshot_id} is already being scanned") from exc
        out.scan_id = scan_id = scan.scan_id

    try:
        t1 = time.perf_counter()
        parse_set = plan.parse_set
        result = manager.parse_repository(only=parse_set) if parse_set else None
        out.seconds["parse"] = time.perf_counter() - t1
        if result is not None:
            out.extraction = result.extraction

        with session_factory() as db:
            try:
                t2 = time.perf_counter()
                stats = _apply(db, repo_id, snapshot_id, plan, result, claim, scan_id, commit_sha, branch, workspace,
                               commit_differs, out)
                out.seconds["apply"] = time.perf_counter() - t2
                out.persist = stats
                db.commit()
            except Exception:
                db.rollback()
                raise
    except Exception as exc:
        with session_factory() as db:
            db.execute(update(Scan).where(Scan.scan_id == scan_id).values(
                status="FAILED", completed_at=func.clock_timestamp(), error_message=f"{type(exc).__name__}: {exc}"[:4000]))
            if not was_ready:
                db.execute(update(Snapshot).where(Snapshot.snapshot_id == snapshot_id).values(status="FAILED"))
            db.commit()
        raise
    out.seconds["total"] = time.perf_counter() - t0
    return out


def _apply(db: Session, repo_id, snapshot_id, plan: Plan, result, claim, scan_id, commit_sha, branch, workspace: Path,
           commit_differs: bool, out: IndexOutcome) -> PersistStats:
    _lock_snapshot(db, snapshot_id, plan.base_generation)
    if claim is not None and not queue.verify_lease(db, claim):
        raise queue.LeaseLost("job lease lost before publication")

    stats = PersistStats()
    tp = time.perf_counter()
    if result is not None:
        stats = persist_parse_result(db, repo_id, snapshot_id, result, workspace, detect_deletions=False)
    removed = delete_paths(db, repo_id, snapshot_id, plan.deleted, stats.changed_names)
    out.seconds["persist"] = time.perf_counter() - tp
    stats.deleted += len(removed)
    stats.removed += removed
    stats.unchanged = plan.unchanged
    out.added, out.modified, out.retried = len(plan.added), len(plan.modified), len(plan.retry)
    out.deleted, out.unchanged = len(plan.deleted), plan.unchanged
    out.parsed = len(plan.parse_set)
    out.failed = len(stats.failed)

    if stats.added + stats.deleted >= BULK_CHANGE_FILES or len(stats.changed) >= BULK_CHANGE_FILES * 5:
        refresh_statistics(db)

    resolution_error, resolution_json = None, None
    tr = time.perf_counter()
    if stats.changed or stats.removed or stats.deleted:
        try:
            with db.begin_nested():
                resolution_json = resolve_incremental(
                    db, repo_id, snapshot_id,
                    changes=ChangeSet({fid for fid, _ in stats.changed}, bool(stats.added or stats.deleted),
                                      interface_changed_file_ids=set(stats.interface_changed),
                                      changed_names=set(stats.changed_names))).as_json()
        except Exception as exc:                                              # noqa: BLE001
            logger.exception("Reference resolution failed for snapshot %s", snapshot_id)
            resolution_error = f"{type(exc).__name__}: {exc}"[:500]
    else:
        resolution_json = {}
    out.seconds["resolve"] = time.perf_counter() - tr

    # Verification: the database tree must be exactly the tree on disk, or nothing is published.
    if tree_digest(db_entries(db, repo_id, snapshot_id)) != plan.digest:
        raise TreeMismatch("database tree differs from the tree on disk after applying the delta")

    counts = coverage_counts(db, repo_id, snapshot_id)
    calls = counts.get("calls", {})
    resolution_json = dict(resolution_json or {}, snapshot=counts, **({"error": resolution_error} if resolution_error else {}))
    status = "COMPLETED_WITH_ERRORS" if (stats.failed or stats.partial or resolution_error) else "COMPLETED"
    summary_result = result if result is not None else type("R", (), {"unavailable_languages": plan.unavailable})()
    db.execute(update(Scan).where(Scan.scan_id == scan_id).values(
        status=status, completed_at=func.clock_timestamp(),
        files_added=stats.added, files_updated=stats.updated, files_unchanged=stats.unchanged, files_deleted=stats.deleted,
        files_failed=len(stats.failed),
        calls_resolved=calls.get("EXACT", 0) + calls.get("INFERRED", 0),
        calls_unresolved=calls.get("UNRESOLVED", 0) + calls.get("AMBIGUOUS", 0) + calls.get("PENDING", 0),
        resolution_stats=resolution_json, error_message=_summary(stats, summary_result, resolution_error)))
    published = db.execute(update(Snapshot).where(Snapshot.snapshot_id == snapshot_id,
                                                  Snapshot.index_generation == plan.base_generation).values(
        status="READY", commit_sha=commit_sha, ready_at=func.now(), index_generation=Snapshot.index_generation + 1,
        tree_digest=plan.digest, **({"branch_name": branch} if branch else {}))).rowcount
    if published != 1:
        raise StaleBase("snapshot changed during the apply")
    db.execute(update(Repository).where(Repository.repo_id == repo_id).values(last_synced_at=func.now(),
                                                                              last_fetched_at=func.now()))
    out.generation = plan.base_generation + 1
    out.noop = plan.is_empty and not commit_differs
    return stats


# ------------------------------------------------------------------ job handlers (used by the worker)

def _sync(claim: queue.Claim, session_factory=None):
    """Fetch the tracked branch into the repository workspace; returns (workspace, sha, branch)."""
    import asyncio
    from app.services import git_workspace
    from app.services.github_app import create_installation_token
    if session_factory is None:
        from database.connection import SessionLocal as session_factory
    with session_factory() as db:
        repo = db.get(Repository, claim.repo_id)
        if repo is None:
            raise queue.LeaseLost("repository no longer exists")
        clone_url, full_name = repo.clone_url, repo.full_name
        branch = repo.tracked_branch or repo.default_branch
        installation_id, github_repo_id = repo.installation_id, repo.github_repo_id
    token = None
    if installation_id:
        token = asyncio.run(create_installation_token(installation_id, [github_repo_id]))["token"]
    dest = git_workspace.repo_path(full_name)
    sha, head_branch = git_workspace.sync_repository(clone_url, dest, token=token, branch=branch)
    try:
        git_workspace.pin_commit(dest, sha)
    except git_workspace.GitSyncError as exc:
        logger.warning("Could not pin %s: %s", sha[:8], exc)
    return dest, sha, head_branch or branch


def handle_incremental(claim: queue.Claim) -> None:
    dest, sha, branch = _sync(claim)
    index_workspace(claim.repo_id, workspace=dest, commit_sha=sha, branch=branch, claim=claim)


def handle_full(claim: queue.Claim) -> None:
    dest, sha, branch = _sync(claim)
    index_workspace(claim.repo_id, workspace=dest, commit_sha=sha, branch=branch, claim=claim, full=True)


def handle_reconcile(claim: queue.Claim) -> None:
    handle_incremental(claim)
