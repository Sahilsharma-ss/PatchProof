"""Scan history, scan details and parse problems."""
from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from database.enums import SCAN_STATUSES
from database.models.file import File
from database.models.snapshot import Scan, Snapshot

from app.public_errors import scrub

from ..access import RepoAccess
from ..errors import InvalidArgument, NotFound
from ..pagination import make_page
from ..schemas import PageInfo, ParseProblem, ParseQuality, ScanDetail, ScanSummary
from ..scope import SnapshotScope, in_layer
from ._common import public_sha

PROBLEM_STATUSES = ("PARTIAL", "FAILED")


def _problem_order():
    """Most severe first (FAILED, then PARTIAL), then by path; deterministic."""
    return (case((File.parse_status == "FAILED", 0), else_=1), File.file_path)
DETAIL_PROBLEM_FILES = 20


def scan_summary(scan: Scan, snapshot_kind: str, pr_number: Optional[int]) -> ScanSummary:
    duration = None
    if scan.completed_at is not None and scan.started_at is not None:
        duration = round((scan.completed_at - scan.started_at).total_seconds(), 3)
    return ScanSummary(
        scan_id=str(scan.scan_id), scan_type=scan.scan_type, status=scan.status,
        snapshot_kind=snapshot_kind, pr_number=pr_number,
        from_commit_sha=public_sha(scan.from_commit_sha), to_commit_sha=public_sha(scan.to_commit_sha),
        started_at=scan.started_at, completed_at=scan.completed_at, duration_seconds=duration,
        files_added=scan.files_added, files_updated=scan.files_updated,
        files_unchanged=scan.files_unchanged, files_deleted=scan.files_deleted,
        files_failed=scan.files_failed, error_message=scrub(scan.error_message),
        resolution_failed=bool(scan.resolution_stats and scan.resolution_stats.get("error")),
    )


def _scan_query(access: RepoAccess):
    return (
        select(Scan, Snapshot.kind, Snapshot.pr_number)
        .join(Snapshot, and_(Snapshot.repo_id == Scan.repo_id, Snapshot.snapshot_id == Scan.snapshot_id))
        .where(Scan.repo_id == access.repo_id)
    )


def latest_scan_for_snapshot(db: Session, access: RepoAccess, snapshot_id) -> Optional[ScanSummary]:
    row = db.execute(
        _scan_query(access).where(Scan.snapshot_id == snapshot_id)
        .order_by(Scan.started_at.desc(), Scan.scan_id.desc()).limit(1)
    ).first()
    return scan_summary(*row) if row else None


def list_scans(db: Session, access: RepoAccess, limit: int, offset: int,
               status: Optional[str]) -> tuple[list[ScanSummary], PageInfo]:
    access.assert_issued()
    q = _scan_query(access)
    if status is not None:
        if status not in SCAN_STATUSES:
            raise InvalidArgument(f"status must be one of {', '.join(SCAN_STATUSES)}.")
        q = q.where(Scan.status == status)
    rows = db.execute(
        q.order_by(Scan.started_at.desc(), Scan.scan_id.desc()).limit(limit + 1).offset(offset)
    ).all()
    rows, page = make_page(rows, limit, offset)
    return [scan_summary(*r) for r in rows], page


def _problem_of(f: File) -> ParseProblem:
    return ParseProblem(file_path=f.file_path, language=f.language, parse_status=f.parse_status,
                        quality=ParseQuality.of(f.parse_status, f.parse_error), line_count=f.line_count)


def get_scan(db: Session, access: RepoAccess, scan_id: str) -> ScanDetail:
    access.assert_issued()
    try:
        sid = uuid.UUID(str(scan_id))
    except (ValueError, AttributeError, TypeError):
        raise InvalidArgument("scan id must be a UUID.") from None
    row = db.execute(_scan_query(access).where(Scan.scan_id == sid)).first()
    if row is None:
        raise NotFound("Scan not found.")
    scan, kind, pr = row

    base = (File.repo_id == access.repo_id, File.snapshot_id == scan.snapshot_id,
            File.parse_status.in_(PROBLEM_STATUSES))
    counts = dict(db.execute(select(File.parse_status, func.count()).where(*base)
                             .group_by(File.parse_status)).all())
    files = db.scalars(select(File).where(*base).order_by(*_problem_order())
                       .limit(DETAIL_PROBLEM_FILES + 1)).all()
    return ScanDetail(
        scan=scan_summary(scan, kind, pr), current_problem_counts=counts,
        current_problem_files=[_problem_of(f) for f in files[:DETAIL_PROBLEM_FILES]],
        current_problem_files_truncated=len(files) > DETAIL_PROBLEM_FILES,
    )


def list_parse_problems(db: Session, scope: SnapshotScope, status: Optional[str], limit: int,
                        offset: int) -> tuple[list[ParseProblem], PageInfo]:
    if status is not None and status not in PROBLEM_STATUSES:
        raise InvalidArgument("status must be PARTIAL or FAILED.")
    wanted = (status,) if status else PROBLEM_STATUSES
    rows = db.scalars(
        select(File).where(File.repo_id == scope.repo_id, in_layer(scope, File),
                           File.parse_status.in_(wanted))
        .order_by(*_problem_order()).limit(limit + 1).offset(offset)
    ).all()
    rows, page = make_page(rows, limit, offset)
    return [_problem_of(f) for f in rows], page
