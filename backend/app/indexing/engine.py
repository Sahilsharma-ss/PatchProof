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
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.impact import service as impact_service
from app.indexing import overlay as overlay_mod
from app.indexing import queue
from app.indexing.plan import Plan, build_plan, db_entries
from app.indexing.canonical import tree_digest
from app.public_errors import new_ref, public_error
from app.resolution.service import (ChangeSet, coverage_counts, previous_resolution_failed, refresh_statistics,
                                    resolve_incremental)
from app.services.parse_stage import BULK_CHANGE_FILES, ScanAlreadyRunning, _summary, ensure_main_snapshot, record_failed_scan
from app.services.parser.availability import ExtractorUnavailable
from app.services.parser.isolation import ExtractionBudget, resolve_budget
from app.services.parser.parser_manager import ParserManager
from app.services.repository_persistence import PersistStats, delete_paths, persist_parse_result
from database.models import Repository, Scan, Snapshot

logger = logging.getLogger("patchproof.indexing")

# Fallback to a full rebuild (docs/23, section 11): when more than this share of the files changed, a shadow rebuild is
# cheaper and safer than one very large transaction. Overridable for tests and tuning.
REBUILD_SHARE = float(os.getenv("INDEX_REBUILD_SHARE", "0.5"))
REBUILD_MIN_FILES = int(os.getenv("INDEX_REBUILD_MIN_FILES", "200"))
IMPACT_ENABLED = os.getenv("INDEX_IMPACT", "1").lower() not in ("0", "off", "false", "no")   # impact runs (docs/23, section 6)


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
    rebuilt: str | None = None                 # reason, when a full shadow rebuild replaced the incremental path
    impact_run: object | None = None           # run_id of the impact analysis of this change, when one was made
    seconds: dict = field(default_factory=dict)
    extraction: dict = field(default_factory=dict)
    persist: PersistStats | None = None
    resolution_failed: bool = False            # facts published, references left as they were (see _apply)
    resolution_retried: bool = False           # the previous scan's resolver failure was retried with a full re-resolution


def _lock_snapshot(db: Session, snapshot_id, expected_generation: int) -> None:
    row = db.execute(text("SELECT index_generation FROM snapshots WHERE snapshot_id = :s FOR UPDATE"),
                     {"s": snapshot_id}).first()
    if row is None or row[0] != expected_generation:
        raise StaleBase(f"snapshot generation is {row[0] if row else None}, the plan was made at {expected_generation}")


def rebuild_reason(plan: Plan, full: bool) -> str | None:
    """Why this run must be a full shadow rebuild instead of an incremental apply (None: incremental)."""
    if full:
        return "requested"
    if plan.baseline_untrusted:
        return "stored tree digest no longer matches the database (changed outside the engine)"
    total = max(len(plan.entries), 1)
    changed = len(plan.added) + len(plan.modified) + len(plan.deleted)
    if plan.db_digest is not None and plan.stored_digest is not None and changed >= REBUILD_MIN_FILES \
            and changed / total > REBUILD_SHARE:
        return f"{changed} of {total} files changed (more than {REBUILD_SHARE:.0%})"
    return None


def _requeue_overlays(session_factory, repo_id) -> None:
    """After MAIN advanced: stale PR layers are rebuilt against the new base. Never blocks indexing."""
    try:
        with session_factory() as db:
            available = bool(db.scalar(text("SELECT to_regclass('public.pr_resolution_overrides') IS NOT NULL")))
        if available:
            overlay_mod.requeue_stale_overlays(session_factory, repo_id)
    except Exception:                                      # noqa: BLE001
        logger.exception("could not schedule the rebuild of stale pull request layers for %s", repo_id)


def _set_health(session_factory, repo_id, state: str) -> None:
    with session_factory() as db:
        db.execute(update(Repository).where(Repository.repo_id == repo_id).values(index_health=state))
        db.commit()


def index_workspace(repo_id, *, workspace: Path, commit_sha: str, branch: str | None = None,
                    claim: queue.Claim | None = None, budget="env", session_factory=None,
                    full: bool = False) -> IndexOutcome:
    """
    Bring MAIN to the tree in `workspace` (already at `commit_sha`). Parses only what changed, or, when the plan says the
    incremental path is not trustworthy or not worthwhile (see `rebuild_reason`), builds a shadow snapshot from scratch
    and swaps it in atomically. `claim`: the job's lease; the publishing transaction fails if it was lost.
    """
    if session_factory is None:
        from database.connection import SessionLocal as session_factory
    out = IndexOutcome(commit_sha=commit_sha)
    t0 = time.perf_counter()
    manager = ParserManager(repo_root=workspace, budget=resolve_budget() if budget == "env" else budget)

    with session_factory() as db:
        snap = ensure_main_snapshot(db, repo_id, commit_sha, branch)
        db.commit()
        main_id = snap.snapshot_id
        was_ready = snap.status == "READY"
        try:
            plan = build_plan(db, repo_id, main_id, manager, workspace)
        except ExtractorUnavailable as exc:                 # nothing was written; leave a scan record and a health flag
            db.rollback()
            record_failed_scan(db, repo_id=repo_id, snapshot_id=main_id, message=str(exc), to_commit_sha=commit_sha)
            _set_health(session_factory, repo_id, "DEGRADED")
            raise
        from_commit = snap.commit_sha if was_ready else None
        commit_differs = snap.commit_sha != commit_sha
        reason = rebuild_reason(plan, full) if was_ready else None
        out.seconds["plan"] = time.perf_counter() - t0

    if reason is not None:
        out.rebuilt = reason
        logger.warning("repository %s: full shadow rebuild (%s)", repo_id, reason)
        return _rebuild(repo_id, out, main_id=main_id, base_generation=plan.base_generation, workspace=workspace,
                        commit_sha=commit_sha, branch=branch, claim=claim, manager=manager, session_factory=session_factory,
                        from_commit=from_commit, t0=t0)
    return _run(repo_id, out, snapshot_id=main_id, plan=plan, workspace=workspace, commit_sha=commit_sha, branch=branch,
                claim=claim, manager=manager, session_factory=session_factory, was_ready=was_ready,
                from_commit=from_commit, commit_differs=commit_differs, publish=None, t0=t0)


def _rebuild(repo_id, out: IndexOutcome, *, main_id, base_generation: int, workspace: Path, commit_sha: str,
             branch: str | None, claim, manager, session_factory, from_commit, t0) -> IndexOutcome:
    """Build a REBUILD snapshot from the tree, verify it, then swap it in for MAIN in one transaction."""
    with session_factory() as db:
        previous_health = db.scalar(select(Repository.index_health).where(Repository.repo_id == repo_id)) or "OK"
    _set_health(session_factory, repo_id, "REBUILDING")
    with session_factory() as db:
        stale = db.scalars(select(Snapshot.snapshot_id).where(Snapshot.repo_id == repo_id, Snapshot.kind == "REBUILD")).all()
        for sid in stale:                                   # a crashed earlier rebuild
            db.execute(text("DELETE FROM snapshots WHERE snapshot_id = :s"), {"s": sid})
        shadow = Snapshot(repo_id=repo_id, kind="REBUILD", commit_sha=commit_sha, branch_name=branch, status="BUILDING")
        db.add(shadow)
        db.commit()
        shadow_id = shadow.snapshot_id
        plan = build_plan(db, repo_id, shadow_id, manager, workspace)

    def swap(db: Session) -> None:
        _lock_snapshot(db, main_id, base_generation)
        if claim is not None and not queue.verify_lease(db, claim):
            raise queue.LeaseLost("job lease lost before publication")
        db.execute(update(Snapshot).where(Snapshot.snapshot_id == main_id).values(kind="RETIRED", status="DISCARDED"))
        db.execute(update(Snapshot).where(Snapshot.snapshot_id == shadow_id).values(
            kind="MAIN", status="READY", commit_sha=commit_sha, ready_at=func.now(), index_generation=base_generation + 1,
            tree_digest=plan.digest, **({"branch_name": branch} if branch else {})))
        # Scan history belongs to the repository, not to a row that is about to be reclaimed (scans cascade with their
        # snapshot): re-point it, in the same transaction, at the snapshot that replaces it.
        db.execute(text("UPDATE scans SET snapshot_id = :new WHERE snapshot_id = :old AND status <> 'RUNNING'"),
                   {"new": shadow_id, "old": main_id})
        out.generation = base_generation + 1

    try:
        out = _run(repo_id, out, snapshot_id=shadow_id, plan=plan, workspace=workspace, commit_sha=commit_sha, branch=branch,
                   claim=None, manager=manager, session_factory=session_factory, was_ready=False, from_commit=from_commit,
                   commit_differs=True, publish=swap, t0=t0)
    except Exception:
        with session_factory() as db:                       # MAIN is untouched; drop the half-built shadow
            db.execute(text("DELETE FROM snapshots WHERE snapshot_id = :s AND kind = 'REBUILD'"), {"s": shadow_id})
            db.commit()
        lost_race = sys.exc_info()[0] in (StaleBase, queue.LeaseLost)   # not a fault of the data: keep the old state
        _set_health(session_factory, repo_id, previous_health if lost_race else "DEGRADED")
        raise
    _requeue_overlays(session_factory, repo_id)               # PR layers built on the old MAIN must be rebuilt
    with session_factory() as db:                           # the old MAIN is no longer reachable: reclaim its rows
        db.execute(text("DELETE FROM snapshots WHERE base_snapshot_id = :s AND kind = 'PR'"), {"s": main_id})
        db.execute(text("DELETE FROM snapshots WHERE snapshot_id = :s AND kind = 'RETIRED'"), {"s": main_id})
        db.commit()
    return out


def _run(repo_id, out: IndexOutcome, *, snapshot_id, plan: Plan, workspace: Path, commit_sha: str, branch, claim, manager,
         session_factory, was_ready: bool, from_commit, commit_differs: bool, publish, t0) -> IndexOutcome:
    if True:
        with session_factory() as db:
            scan = Scan(repo_id=repo_id, snapshot_id=snapshot_id,
                        scan_type="INCREMENTAL" if plan.entries and was_ready else "FULL",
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

        prepared = None
        if IMPACT_ENABLED and publish is None and was_ready and (plan.parse_set or plan.deleted):
            try:                                   # the graph as it is BEFORE the change (its callers are gone afterwards)
                t_i = time.perf_counter()
                with session_factory() as db:
                    prepared = impact_service.prepare(db, repo_id, snapshot_id, sorted({*plan.parse_set, *plan.deleted}),
                                                      workspace=workspace)
                out.seconds["impact_prepare"] = time.perf_counter() - t_i
            except Exception:                      # noqa: BLE001 - impact must never block indexing
                logger.exception("impact preparation failed for repository %s", repo_id)

        with session_factory() as db:
            try:
                t2 = time.perf_counter()
                stats = _apply(db, repo_id, snapshot_id, plan, result, claim, scan_id, commit_sha, branch, workspace,
                               commit_differs, out, publish)
                out.seconds["apply"] = time.perf_counter() - t2
                out.persist = stats
                db.commit()
            except Exception:
                db.rollback()
                raise
    except Exception as exc:
        with session_factory() as db:
            ref = new_ref()
            logger.error("scan %s failed (log ref %s)", scan_id, ref, exc_info=exc)
            db.execute(update(Scan).where(Scan.scan_id == scan_id).values(
                status="FAILED", completed_at=func.clock_timestamp(), error_message=public_error(exc, ref)))
            if not was_ready and publish is None:
                db.execute(update(Snapshot).where(Snapshot.snapshot_id == snapshot_id).values(status="FAILED"))
            db.commit()
        raise
    _set_health(session_factory, repo_id, "DEGRADED" if out.resolution_failed else "OK")
    if publish is None:
        _requeue_overlays(session_factory, repo_id)
    if prepared is not None:
        t_i = time.perf_counter()
        out.impact_run = impact_service.run_for_change(session_factory, prepared, snapshot_id, kind="COMMIT",
                                                       generation=out.generation, head_commit_sha=commit_sha)
        out.seconds["impact"] = time.perf_counter() - t_i
    out.seconds["total"] = time.perf_counter() - t0
    return out


def _apply(db: Session, repo_id, snapshot_id, plan: Plan, result, claim, scan_id, commit_sha, branch, workspace: Path,
           commit_differs: bool, out: IndexOutcome, publish=None) -> PersistStats:
    if publish is None:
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
    # A previous resolver failure rolled its writes back but published the facts: references (and the dependents an
    # incremental change should have re-resolved) can be stale. Retry with a full re-resolution, even with no file change.
    retry = previous_resolution_failed(db, repo_id, snapshot_id)
    out.resolution_retried = retry
    if stats.changed or stats.removed or stats.deleted or retry:
        try:
            with db.begin_nested():
                resolution_json = resolve_incremental(
                    db, repo_id, snapshot_id, full=retry,
                    changes=ChangeSet({fid for fid, _ in stats.changed}, bool(stats.added or stats.deleted),
                                      interface_changed_file_ids=set(stats.interface_changed),
                                      changed_names=set(stats.changed_names))).as_json()
        except Exception as exc:                                              # noqa: BLE001
            ref = new_ref()
            logger.exception("Reference resolution failed for snapshot %s (log ref %s)", snapshot_id, ref)
            resolution_error = public_error(exc, ref)
    else:
        resolution_json = {}
    out.resolution_failed = resolution_error is not None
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
    if publish is not None:
        publish(db)                              # shadow rebuild: swap it in for MAIN (fenced, compare-and-swap)
    else:
        published = db.execute(update(Snapshot).where(Snapshot.snapshot_id == snapshot_id,
                                                      Snapshot.index_generation == plan.base_generation).values(
            status="READY", commit_sha=commit_sha, ready_at=func.now(), index_generation=Snapshot.index_generation + 1,
            tree_digest=plan.digest, **({"branch_name": branch} if branch else {}))).rowcount
        if published != 1:
            raise StaleBase("snapshot changed during the apply")
        out.generation = plan.base_generation + 1
    db.execute(update(Repository).where(Repository.repo_id == repo_id).values(last_synced_at=func.now(),
                                                                              last_fetched_at=func.now()))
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


def _hand_off_to_full(claim: queue.Claim, reason: str) -> None:
    from database.connection import SessionLocal
    with SessionLocal() as db:
        queue.enqueue(db, claim.repo_id, "FULL", payload={"reason": reason[:300]}, priority=50)
        db.commit()


def handle_incremental(claim: queue.Claim) -> None:
    dest, sha, branch = _sync(claim)
    try:
        index_workspace(claim.repo_id, workspace=dest, commit_sha=sha, branch=branch, claim=claim)
    except TreeMismatch as exc:
        logger.error("repository %s: %s; scheduling a full rebuild", claim.repo_id, exc)
        _hand_off_to_full(claim, str(exc))             # nothing was published; the full job rebuilds from the tree


def handle_full(claim: queue.Claim) -> None:
    dest, sha, branch = _sync(claim)
    index_workspace(claim.repo_id, workspace=dest, commit_sha=sha, branch=branch, claim=claim, full=True)


def handle_reconcile(claim: queue.Claim) -> None:
    """Compare the tree with the database without parsing; schedule the repair the drift calls for."""
    from database.connection import SessionLocal
    dest, sha, branch = _sync(claim)
    manager = ParserManager(repo_root=dest)
    with SessionLocal() as db:
        snap = db.scalar(select(Snapshot).where(Snapshot.repo_id == claim.repo_id, Snapshot.kind == "MAIN"))
        if snap is None:
            queue.enqueue(db, claim.repo_id, "INCREMENTAL")
        else:
            plan = build_plan(db, claim.repo_id, snap.snapshot_id, manager, dest)
            if plan.baseline_untrusted:
                queue.enqueue(db, claim.repo_id, "FULL", payload={"reason": "reconcile: tree digest mismatch"}, priority=50)
            elif not plan.is_empty or snap.commit_sha != sha:
                queue.enqueue(db, claim.repo_id, "INCREMENTAL")
        db.commit()


def _sync_pr(claim: queue.Claim, number: int):
    """Context manager yielding (worktree, head sha) of pull request `number` (a seam for tests)."""
    import asyncio
    from app.services import git_workspace
    from app.services.github_app import create_installation_token
    from database.connection import SessionLocal
    with SessionLocal() as db:
        repo = db.get(Repository, claim.repo_id)
        if repo is None:
            raise queue.LeaseLost("repository no longer exists")
        full_name, installation_id, github_repo_id = repo.full_name, repo.installation_id, repo.github_repo_id
    token = None
    if installation_id:
        token = asyncio.run(create_installation_token(installation_id, [github_repo_id]))["token"]
    return git_workspace.checkout_pull_request(git_workspace.repo_path(full_name), number, token=token)


def handle_pr_overlay(claim: queue.Claim, *, retries: int = 3) -> None:
    """Build (or rebuild) a pull request layer, or delete it when the pull request was closed."""
    from database.connection import SessionLocal
    payload = claim.payload or {}
    number = payload.get("pr_number")
    if not isinstance(number, int) or isinstance(number, bool):
        raise ValueError("PR_OVERLAY job without an integer pr_number")
    if payload.get("action") == "closed":
        with SessionLocal() as db:
            queue.cancel_queued(db, claim.repo_id, f"REVIEW:{number}", queue.REVIEW_KIND, "pull request closed")
            overlay_mod.delete_overlay(db, claim.repo_id, number)
            db.commit()
        return
    for attempt in range(retries):
        with _sync_pr(claim, number) as (path, sha):
            try:
                overlay_mod.build_overlay(claim.repo_id, pr_number=number, workspace=path, head_sha=sha, claim=claim)
            except overlay_mod.StaleBase:
                logger.info("MAIN moved while building the overlay of #%s (attempt %s)", number, attempt + 1)
            except overlay_mod.BaseUntrusted as exc:
                logger.error("%s; scheduling a full rebuild of MAIN first", exc)
                _hand_off_to_full(claim, str(exc))
                raise
            else:
                _review_after_overlay(claim.repo_id, number, sha)
                return
    raise overlay_mod.StaleBase("MAIN kept moving; the overlay build will be retried by the queue")


def _review_after_overlay(repo_id, number: int, head_sha: str) -> None:
    """The layer is READY (and its impact run attempted): queue its review when AUTO_REVIEW is on (docs/33). Best effort: the
    overlay job has succeeded whatever happens here; a review missed here is enqueued by the review sweep."""
    try:
        from app.agents.orchestration import jobs
        jobs.maybe_enqueue_after_overlay(repo_id, number, head_sha)
    except Exception:                                      # noqa: BLE001
        logger.exception("could not consider a review for PR #%s of %s; the review sweep will", number, repo_id)


def handle_reconcile_installation(claim: queue.Claim) -> None:
    """RECONCILE_INSTALLATION (docs/23 section 10, mechanism 4): compare an installation's repositories with ours; revoke what is gone."""
    from app.authz import freshness, hook
    from database.connection import SessionLocal
    installation_id = (claim.payload or {}).get("installation_id")
    if not isinstance(installation_id, int) or isinstance(installation_id, bool):
        raise ValueError("RECONCILE_INSTALLATION without an installation id")
    with SessionLocal() as db:
        freshness.reconcile_installation(db, installation_id, hook.get_verifier())
