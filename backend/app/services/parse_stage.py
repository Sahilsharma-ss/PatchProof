from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.services.parser.parser_manager import ParseResult, ParserManager
from app.services.repository_persistence import PersistStats, persist_parse_result
from database.connection import SessionLocal
from database.models.file import File
from database.models.repository_version import RepositoryVersion
from database.models.scan_history import ScanHistory

logger = logging.getLogger(__name__)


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
    if result.unavailable_languages:
        parts.append("no extractor for: " + ", ".join(
            f"{k} ({v})" for k, v in result.unavailable_languages.items()))
    return " | ".join(parts)[:4000] or None


def run_parse_stage(db: Session, *, repo_id, version_id, workspace_path,
                    commit_sha: str, branch_name: str | None = None) -> PersistStats:
    has_files = db.scalar(select(func.count()).select_from(File)
                          .where(File.repo_id == repo_id)) > 0
    scan = ScanHistory(repo_id=repo_id, version_id=version_id, commit_sha=commit_sha,
                       branch_name=branch_name,
                       scan_type="RESCAN" if has_files else "FULL",
                       scan_status="RUNNING")
    db.add(scan)
    db.execute(update(RepositoryVersion)
               .where(RepositoryVersion.repo_id == repo_id,
                      RepositoryVersion.version_id == version_id)
               .values(scan_status="RUNNING", started_at=func.now()))
    db.commit()                       # RUNNING row survives a later crash
    scan_id = scan.scan_id

    try:
        result = ParserManager(repo_root=workspace_path).parse_repository()
        stats = persist_parse_result(db, repo_id, result, Path(workspace_path))
        status = "COMPLETED_WITH_ERRORS" if stats.failed else "COMPLETED"

        db.execute(update(ScanHistory).where(ScanHistory.scan_id == scan_id).values(
            scan_status=status, completed_at=func.now(),
            error_message=_summary(stats, result)))
        db.execute(update(RepositoryVersion)
                   .where(RepositoryVersion.repo_id == repo_id)
                   .values(is_active=False))
        db.execute(update(RepositoryVersion)
                   .where(RepositoryVersion.repo_id == repo_id,
                          RepositoryVersion.version_id == version_id)
                   .values(scan_status=status, is_active=True, completed_at=func.now()))
        db.commit()
        logger.info("Scan %s: %s files by language %s, +%d ~%d =%d -%d, %d failed",
                    scan_id, len(result.files), result.count_by_language(),
                    stats.added, stats.updated, stats.unchanged, stats.deleted,
                    len(stats.failed))
        return stats
    except Exception as exc:
        db.rollback()
        db.execute(update(ScanHistory).where(ScanHistory.scan_id == scan_id).values(
            scan_status="FAILED", completed_at=func.now(),
            error_message=f"{type(exc).__name__}: {exc}"[:4000]))
        db.execute(update(RepositoryVersion)
                   .where(RepositoryVersion.repo_id == repo_id,
                          RepositoryVersion.version_id == version_id)
                   .values(scan_status="FAILED", completed_at=func.now()))
        db.commit()
        raise


def run_scan_job(repo_id, workspace_path: str | Path) -> None:
    """Entry point for a background task or worker. Owns its session."""
    workspace = Path(workspace_path).resolve()
    sha, branch = _git_head(workspace)
    with SessionLocal() as db:
        version = db.scalar(select(RepositoryVersion).where(
            RepositoryVersion.repo_id == repo_id,
            RepositoryVersion.commit_sha == sha))
        if version is None:
            version = RepositoryVersion(repo_id=repo_id, commit_sha=sha,
                                        branch_name=branch, scan_status="PENDING")
            db.add(version)
            db.flush()
        version_id = version.version_id
        db.commit()
        try:
            run_parse_stage(db, repo_id=repo_id, version_id=version_id,
                            workspace_path=workspace, commit_sha=sha, branch_name=branch)
        except Exception:
            logger.exception("Scan failed for repo %s", repo_id)