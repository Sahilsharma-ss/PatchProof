"""Repository metadata, snapshot information and summary counts."""
from __future__ import annotations

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from database.models.file import File
from database.models.function_call import FunctionCall
from database.models.import_model import Import
from database.models.repository import Repository
from database.models.symbol import Symbol

from ..access import RepoAccess
from ..errors import NotFound
from ..schemas import Counts, RepositoryInfo, RepositorySummary, SnapshotInfo, SourceProbe
from ..scope import resolve_scope
from . import resolution as q_resolution
from ._common import main_snapshot, public_sha
from .scans import latest_scan_for_snapshot


def repository_info(db: Session, access: RepoAccess) -> RepositoryInfo:
    access.assert_issued()
    repo = db.get(Repository, access.repo_id)
    if repo is None:
        raise NotFound("Repository not found.")
    return RepositoryInfo(
        github_repo_id=repo.github_repo_id, full_name=repo.full_name, name=repo.repo_name,
        description=repo.description, default_branch=repo.default_branch,
        visibility=repo.visibility, last_fetched_at=repo.last_fetched_at, index_health=repo.index_health,
    )


def _grouped(db: Session, *columns, joins=None, where) -> list:
    q = select(*columns, func.count())
    if joins is not None:
        q = q.join(*joins)
    return db.execute(q.where(*where).group_by(*columns)).all()


def counts_for(db: Session, repo_id, snapshot_id) -> Counts:
    """Four grouped aggregates, each scoped by repository and snapshot through the file."""
    in_snapshot = (File.repo_id == repo_id, File.snapshot_id == snapshot_id)

    file_rows = _grouped(db, File.language, File.parse_status, where=in_snapshot)
    by_language: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for language, status, n in file_rows:
        by_language[language or "unknown"] = by_language.get(language or "unknown", 0) + n
        by_status[status] = by_status.get(status, 0) + n

    symbols = dict(_grouped(
        db, Symbol.symbol_type,
        joins=(File, and_(File.repo_id == Symbol.repo_id, File.file_id == Symbol.file_id)), where=in_snapshot))
    calls = dict(_grouped(
        db, FunctionCall.resolution,
        joins=(File, and_(File.repo_id == FunctionCall.repo_id, File.file_id == FunctionCall.source_file_id)),
        where=in_snapshot))
    imports = dict(_grouped(
        db, Import.resolution,
        joins=(File, and_(File.repo_id == Import.repo_id, File.file_id == Import.file_id)), where=in_snapshot))

    return Counts(
        files_total=sum(by_status.values()), files_by_language=by_language, files_by_parse_status=by_status,
        symbols_total=sum(symbols.values()), symbols_by_type=symbols,
        calls_total=sum(calls.values()), calls_by_resolution=calls,
        imports_total=sum(imports.values()), imports_by_resolution=imports,
    )


def repository_summary(db: Session, access: RepoAccess) -> RepositorySummary:
    info = repository_info(db, access)
    snap = main_snapshot(db, access)
    if snap is None:
        return RepositorySummary(repository=info, snapshot_state="NOT_STARTED")
    ready = snap.status == "READY"
    counts = counts_for(db, access.repo_id, snap.snapshot_id) if ready else None
    coverage = q_resolution.coverage(db, resolve_scope(db, access)) if ready else None
    return RepositorySummary(
        repository=info, snapshot_state=snap.status, counts=counts, resolution=coverage,
        last_scan=latest_scan_for_snapshot(db, access, snap.snapshot_id),
    )


def snapshot_info(db: Session, access: RepoAccess) -> SnapshotInfo | None:
    snap = main_snapshot(db, access)
    if snap is None:
        return None
    ready = snap.status == "READY"
    return SnapshotInfo(
        snapshot_id=str(snap.snapshot_id), kind=snap.kind, status=snap.status,
        commit_sha=public_sha(snap.commit_sha) if ready else None, branch_name=snap.branch_name,
        created_at=snap.created_at, ready_at=snap.ready_at,
        last_scan=latest_scan_for_snapshot(db, access, snap.snapshot_id),
        source=SourceProbe(),
    )
