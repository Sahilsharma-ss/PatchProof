"""
Scan orchestration: parse a cloned repository and store it in a snapshot.

One scan = one transaction. Readers keep seeing the previous state of the
snapshot until the scan commits, and a failed scan rolls back to it, so a MAIN
snapshot is never left half-updated.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.public_errors import new_ref, public_error
from app.resolution.service import (ChangeSet, coverage_counts, previous_resolution_failed, refresh_statistics,
                                    resolve_incremental)
from app.services.parser.isolation import CRASH_PREFIX, TIMEOUT_PREFIX, ExtractionBudget, resolve_budget
from app.services.parser.availability import guard_extractors
from app.services.parser.parser_manager import ParseResult, ParserManager
from app.services.repository_persistence import PersistStats, persist_parse_result
from database.connection import SessionLocal
from database.models.file import File
from database.models.repository import Repository
from database.models.snapshot import Scan, Snapshot

logger = logging.getLogger(__name__)

# A scan that adds/removes at least this many files (or rewrites 5x as many) refreshes planner statistics.
BULK_CHANGE_FILES = 10

# A RUNNING scan older than this is assumed to belong to a crashed worker.
STALE_SCAN_AFTER = "1 hour"


class ScanAlreadyRunning(RuntimeError):
    """Another scan is already running on this snapshot."""


def _git_head(workspace: Path) -> tuple[str, str | None]:
    def git(*args: str) -> str | None:
        try:
            return subprocess.run(["git", "-C", str(workspace), *args],
                                  capture_output=True, text=True, check=True,
                                  timeout=30).stdout.strip()
        except Exception:
            return None
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    return git("rev-parse", "HEAD") or "0" * 40, (None if branch == "HEAD" else branch)


def _summary(stats: PersistStats, result: ParseResult, resolution_error: str | None = None) -> str | None:
    parts = []
    if resolution_error:
        parts.append(f"reference resolution failed (references stay unresolved until the next scan): {resolution_error}")
    timed_out = [p for p, r in stats.failed if r.startswith(TIMEOUT_PREFIX)]
    lost = [p for p, r in stats.failed if r.startswith(CRASH_PREFIX)]
    if timed_out:
        parts.append(f"{len(timed_out)} file(s) exceeded the extraction time budget and were not extracted: "
                     + ", ".join(timed_out[:20]))
    if lost:
        parts.append(f"{len(lost)} file(s) lost their extraction worker and were not extracted: " + ", ".join(lost[:20]))
    if stats.facts_discarded:
        parts.append(f"previous facts of {len(stats.facts_discarded)} changed file(s) were removed because the new version "
                     "could not be extracted: " + ", ".join(stats.facts_discarded[:20]))
    if stats.failed:
        head = "; ".join(f"{p}: {r}" for p, r in stats.failed[:20])
        parts.append(f"{len(stats.failed)} file(s) failed. {head}")
    if stats.partial:
        head = "; ".join(f"{p}: {r}" for p, r in stats.partial[:20])
        parts.append(f"{len(stats.partial)} file(s) parsed partially. {head}")
    if result.unavailable_languages:
        parts.append("no extractor for: " + ", ".join(
            f"{k} ({v})" for k, v in result.unavailable_languages.items()))
    return " | ".join(parts)[:4000] or None


def ensure_main_snapshot(db: Session, repo_id, commit_sha: str,
                         branch_name: str | None = None) -> Snapshot:
    """The repository's MAIN snapshot, created (status BUILDING) on first use."""
    snap = db.scalar(select(Snapshot).where(
        Snapshot.repo_id == repo_id, Snapshot.kind == "MAIN"))
    if snap is not None:
        return snap
    try:
        with db.begin_nested():
            snap = Snapshot(repo_id=repo_id, kind="MAIN", commit_sha=commit_sha,
                            branch_name=branch_name, status="BUILDING")
            db.add(snap)
            db.flush()
    except IntegrityError:
        # Another worker created it first (one MAIN per repository is enforced).
        snap = db.scalar(select(Snapshot).where(
            Snapshot.repo_id == repo_id, Snapshot.kind == "MAIN"))
    return snap


def run_parse_stage(db: Session, *, repo_id, snapshot_id, workspace_path,
                    commit_sha: str, branch_name: str | None = None,
                    budget: ExtractionBudget | None | str = "env") -> PersistStats:
    """`budget`: the per-file extraction budget; "env" (default) reads PARSER_* from the environment, None disables it."""
    snapshot = db.scalar(select(Snapshot).where(
        Snapshot.repo_id == repo_id, Snapshot.snapshot_id == snapshot_id))
    if snapshot is None:
        raise ValueError("snapshot does not belong to this repository")

    has_files = db.scalar(select(func.count()).select_from(File).where(
        File.repo_id == repo_id, File.snapshot_id == snapshot_id)) > 0
    was_ready = snapshot.status == "READY"
    from_commit = snapshot.commit_sha if was_ready else None

    # Free the "one RUNNING scan per snapshot" slot if a worker died mid-scan.
    db.execute(
        update(Scan)
        .where(Scan.snapshot_id == snapshot_id, Scan.status == "RUNNING",
               Scan.started_at < func.now() - text(f"interval '{STALE_SCAN_AFTER}'"))
        .values(status="FAILED", completed_at=func.now(),
                error_message="abandoned: scan did not finish")
    )

    scan = Scan(repo_id=repo_id, snapshot_id=snapshot_id,
                scan_type="INCREMENTAL" if has_files else "FULL",
                status="RUNNING", from_commit_sha=from_commit, to_commit_sha=commit_sha)
    db.add(scan)
    try:
        db.commit()            # the RUNNING row survives a later crash
    except IntegrityError as exc:
        db.rollback()
        raise ScanAlreadyRunning(f"snapshot {snapshot_id} is already being scanned") from exc
    scan_id = scan.scan_id

    try:
        result = ParserManager(repo_root=workspace_path,
                               budget=resolve_budget() if budget == "env" else budget).parse_repository()
        if result.extraction.get("timeouts") or result.extraction.get("crashes"):
            logger.warning("Scan %s: extraction budget enforced: %s", scan_id, result.extraction)
        guard_extractors(result.unavailable_languages, result.unsupported,
                         db.scalars(select(File.file_path).where(File.repo_id == repo_id, File.snapshot_id == snapshot_id)))
        stats = persist_parse_result(db, repo_id, snapshot_id, result, Path(workspace_path))
        if stats.added + stats.deleted >= BULK_CHANGE_FILES or len(stats.changed) >= BULK_CHANGE_FILES * 5:
            refresh_statistics(db)          # a bulk change leaves the planner statistics stale (see refresh_statistics)

        # Reference resolution runs inside the scan transaction, so the published snapshot never holds facts without
        # their resolution state. A resolver failure must not fail the scan (design doc 08, D3): its writes are rolled
        # back to a savepoint, the facts stay, the references stay PENDING and the next scan picks them up.
        # After a previous resolver failure the whole snapshot is re-resolved (its dependents may be stale too).
        resolution_error, resolution_json = None, None
        retry = previous_resolution_failed(db, repo_id, snapshot_id)
        try:
            with db.begin_nested():
                resolution_json = resolve_incremental(
                    db, repo_id, snapshot_id, full=retry,
                    changes=ChangeSet({fid for fid, _ in stats.changed}, bool(stats.added or stats.deleted))).as_json()
        except Exception as exc:                                   # noqa: BLE001 - deliberately broad, see above
            ref = new_ref()
            logger.exception("Reference resolution failed for snapshot %s (log ref %s)", snapshot_id, ref)
            resolution_error = public_error(exc, ref)
        counts = coverage_counts(db, repo_id, snapshot_id)
        calls = counts.get("calls", {})
        resolution_json = dict(resolution_json or {}, snapshot=counts,
                               **({"error": resolution_error} if resolution_error else {}))
        status = ("COMPLETED_WITH_ERRORS" if (stats.failed or stats.partial or resolution_error) else "COMPLETED")

        db.execute(update(Scan).where(Scan.scan_id == scan_id).values(
            # clock_timestamp(), not now(): now() is the START of this transaction, which begins after the (slow)
            # parse, so the stored duration used to read ~0.01 s for scans that took 20+ s.
            status=status, completed_at=func.clock_timestamp(),
            files_added=stats.added, files_updated=stats.updated,
            files_unchanged=stats.unchanged, files_deleted=stats.deleted,
            files_failed=len(stats.failed),
            # resolved = linked to a symbol; unresolved = could not be decided or is ambiguous. EXTERNAL is neither
            # (it is a definite classification); the full breakdown is in resolution_stats.
            calls_resolved=calls.get("EXACT", 0) + calls.get("INFERRED", 0),
            calls_unresolved=calls.get("UNRESOLVED", 0) + calls.get("AMBIGUOUS", 0) + calls.get("PENDING", 0),
            resolution_stats=resolution_json,
            error_message=_summary(stats, result, resolution_error)))
        # A scan with some failed files still publishes; failures are counted.
        db.execute(update(Snapshot).where(Snapshot.snapshot_id == snapshot_id).values(
            status="READY", commit_sha=commit_sha, ready_at=func.now(),
            **({"branch_name": branch_name} if branch_name else {})))
        db.execute(update(Repository).where(Repository.repo_id == repo_id).values(
            index_health="DEGRADED" if resolution_error else "OK"))
        db.commit()
        logger.info("Scan %s: %s files by language %s, +%d ~%d =%d -%d, %d failed",
                    scan_id, len(result.files), result.count_by_language(),
                    stats.added, stats.updated, stats.unchanged, stats.deleted,
                    len(stats.failed))
        return stats
    except Exception as exc:
        db.rollback()   # snapshot returns to its previous, consistent state
        ref = new_ref()
        logger.error("scan %s failed (log ref %s)", scan_id, ref, exc_info=exc)
        db.execute(update(Scan).where(Scan.scan_id == scan_id).values(
            status="FAILED", completed_at=func.clock_timestamp(), error_message=public_error(exc, ref)))
        if not was_ready:
            db.execute(update(Snapshot).where(Snapshot.snapshot_id == snapshot_id)
                       .values(status="FAILED"))
        db.commit()
        raise


def record_failed_scan(db: Session, *, repo_id, snapshot_id, message: str,
                       to_commit_sha: str = "0" * 40) -> None:
    """
    Record a failure that happened before parsing could start (e.g. the clone
    failed). A snapshot that was never READY becomes FAILED; a READY one keeps
    serving its previous data and only gains a FAILED scan row.
    """
    snapshot = db.scalar(select(Snapshot).where(
        Snapshot.repo_id == repo_id, Snapshot.snapshot_id == snapshot_id))
    if snapshot is None:
        raise ValueError("snapshot does not belong to this repository")
    was_ready = snapshot.status == "READY"
    db.add(Scan(repo_id=repo_id, snapshot_id=snapshot_id,
                scan_type="INCREMENTAL" if was_ready else "FULL",
                status="FAILED", from_commit_sha=snapshot.commit_sha if was_ready else None,
                to_commit_sha=to_commit_sha, completed_at=func.now(),
                error_message=message[:4000]))
    if not was_ready:
        snapshot.status = "FAILED"
    db.commit()


def run_scan_job(repo_id, workspace_path: str | Path) -> None:
    """Entry point for a background task or worker. Owns its session."""
    workspace = Path(workspace_path).resolve()
    sha, branch = _git_head(workspace)
    with SessionLocal() as db:
        snapshot = ensure_main_snapshot(db, repo_id, sha, branch)
        snapshot_id = snapshot.snapshot_id
        db.commit()
        try:
            run_parse_stage(db, repo_id=repo_id, snapshot_id=snapshot_id,
                            workspace_path=workspace, commit_sha=sha, branch_name=branch)
        except ScanAlreadyRunning:
            logger.warning("Scan already running for repo %s; skipping", repo_id)
        except Exception:
            logger.exception("Scan failed for repo %s", repo_id)
