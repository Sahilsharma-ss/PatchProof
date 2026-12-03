"""
RetrievalService: the single entry point to the retrieval layer, for HTTP routes and for agents.

    access = authorize_repository(db, user_id, github_repo_id)      # or system_access(...) in a job
    with read_transaction(db):                                       # routes do this in a dependency
        service = RetrievalService(db, access)
        service.get_repository_summary()

Query methods are added phase by phase (R1 onward) in the `queries` package and exposed here.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from . import limits
from .access import RepoAccess
from .errors import SnapshotNotReady
from .queries import files as q_files
from .queries import repository as q_repository
from .queries import scans as q_scans
from .queries._common import main_snapshot, snapshot_ref_of
from .schemas import (DirectoryListing, Envelope, FileDetail, FileEntry, ParseProblem, RepositorySummary,
                      ScanDetail, ScanSummary, SnapshotInfo, SnapshotRef)
from .scope import SnapshotScope, resolve_scope


class RetrievalService:
    def __init__(self, db: Session, access: RepoAccess, scope: SnapshotScope | None = None):
        access.assert_issued()
        if scope is not None:
            scope.assert_issued_for(access)
        self._db = db
        self._access = access
        self._scope = scope

    @property
    def access(self) -> RepoAccess:
        return self._access

    @property
    def scope(self) -> SnapshotScope:
        """The MAIN snapshot scope, resolved on first use (raises SnapshotNotReady when there is none)."""
        if self._scope is None:
            self._scope = resolve_scope(self._db, self._access)
        return self._scope

    def snapshot_ref(self) -> SnapshotRef:
        s = self.scope
        return SnapshotRef(kind=s.kind, status=s.status, commit_sha=s.commit_sha,
                           branch_name=s.branch_name, indexed_at=s.ready_at)

    # ------------------------------------------------------------------ R1: repository, snapshot, scans

    def _any_snapshot_ref(self) -> SnapshotRef | None:
        snap = main_snapshot(self._db, self._access)
        return snapshot_ref_of(snap) if snap is not None else None

    def get_repository_summary(self) -> Envelope[RepositorySummary]:
        """Metadata plus counts. Works while the snapshot is not ready (then `counts` is null)."""
        data = q_repository.repository_summary(self._db, self._access)
        return Envelope[RepositorySummary](snapshot=self._any_snapshot_ref(), data=data)

    def get_snapshot_info(self) -> Envelope[SnapshotInfo]:
        data = q_repository.snapshot_info(self._db, self._access)
        if data is None:
            raise SnapshotNotReady("NOT_STARTED")
        return Envelope[SnapshotInfo](snapshot=self._any_snapshot_ref(), data=data)

    def list_scans(self, *, limit: int | None = None, offset: int | None = None,
                   status: str | None = None) -> Envelope[list[ScanSummary]]:
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_scans.list_scans(self._db, self._access, limit, offset, status)
        return Envelope[list[ScanSummary]](snapshot=self._any_snapshot_ref(), data=rows, page=page)

    def get_scan(self, scan_id: str) -> Envelope[ScanDetail]:
        return Envelope[ScanDetail](snapshot=self._any_snapshot_ref(),
                                    data=q_scans.get_scan(self._db, self._access, scan_id))

    def list_parse_problems(self, *, status: str | None = None, limit: int | None = None,
                            offset: int | None = None) -> Envelope[list[ParseProblem]]:
        """PARTIAL and FAILED files of the READY snapshot, with the parser's message."""
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_scans.list_parse_problems(self._db, self.scope, status, limit, offset)
        return Envelope[list[ParseProblem]](snapshot=self.snapshot_ref(), data=rows, page=page)

    # ------------------------------------------------------------------ R2: files

    def list_files(self, *, path_prefix: str | None = None, language: str | None = None,
                   parse_status: str | None = None, is_test: bool | None = None, q: str | None = None,
                   limit: int | None = None, offset: int | None = None) -> Envelope[list[FileEntry]]:
        limit, offset = limits.validate_page(limit, offset)
        rows, page = q_files.list_files(self._db, self.scope, path_prefix=path_prefix, language=language,
                                        parse_status=parse_status, is_test=is_test, q=q,
                                        limit=limit, offset=offset)
        return Envelope[list[FileEntry]](snapshot=self.snapshot_ref(), data=rows, page=page)

    def get_directory(self, path: str | None = None, *, limit: int | None = None,
                      offset: int | None = None) -> Envelope[DirectoryListing]:
        """One level of the tree below `path` ('' / None = repository root)."""
        limit, offset = limits.validate_page(limit, offset)
        listing, page = q_files.get_directory(self._db, self.scope, path, limit, offset)
        return Envelope[DirectoryListing](snapshot=self.snapshot_ref(), data=listing, page=page)

    def get_file(self, path: str) -> Envelope[FileDetail]:
        return Envelope[FileDetail](snapshot=self.snapshot_ref(), data=q_files.get_file(self._db, self.scope, path))
