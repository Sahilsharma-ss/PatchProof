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

from app.services.parser.parser_manager import ParseResult, ParserManager
from app.services.repository_persistence import PersistStats, persist_parse_result
from database.connection import SessionLocal
from database.models.file import File
from database.models.snapshot import Scan, Snapshot

logger = logging.getLogger(__name__)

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


def _summary(stats: PersistStats, result: ParseResult) -> str | None:
    parts = []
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
                    commit_sha: str, branch_name: str | None = None) -> PersistStats:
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
        result = ParserManager(repo_root=workspace_path).parse_repository()
        stats = persist_parse_result(db, repo_id, snapshot_id, result, Path(workspace_path))
        status = "COMPLETED_WITH_ERRORS" if (stats.failed or stats.partial) else "COMPLETED"

        db.execute(update(Scan).where(Scan.scan_id == scan_id).values(
            status=status, completed_at=func.now(),
            files_added=stats.added, files_updated=stats.updated,
            files_unchanged=stats.unchanged, files_deleted=stats.deleted,
            files_failed=len(stats.failed),
            error_message=_summary(stats, result)))
        # A scan with some failed files still publishes; failures are counted.
        db.execute(update(Snapshot).where(Snapshot.snapshot_id == snapshot_id).values(
            status="READY", commit_sha=commit_sha, ready_at=func.now(),
            **({"branch_name": branch_name} if branch_name else {})))
        db.commit()
        logger.info("Scan %s: %s files by language %s, +%d ~%d =%d -%d, %d failed",
                    scan_id, len(result.files), result.count_by_language(),
                    stats.added, stats.updated, stats.unchanged, stats.deleted,
                    len(stats.failed))
        return stats
    except Exception as exc:
        db.rollback()   # snapshot returns to its previous, consistent state
        db.execute(update(Scan).where(Scan.scan_id == scan_id).values(
            status="FAILED", completed_at=func.now(),
            error_message=f"{type(exc).__name__}: {exc}"[:4000]))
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
