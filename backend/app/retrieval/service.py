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

from .access import RepoAccess
from .scope import SnapshotScope, resolve_scope
from .schemas import SnapshotRef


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
