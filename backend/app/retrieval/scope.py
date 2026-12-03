"""
Snapshot scope: which snapshot (and therefore which commit) a request reads.

`resolve_scope` is the only way to obtain a `SnapshotScope`. It re-checks in the database that the
snapshot belongs to the repository of the given access and is READY, and it binds the scope to that exact
access object. Only the MAIN snapshot is supported in this version.

The anchor fields (`base_snapshot_id`, `base_commit_sha`, `head_sha`, `pr_number`) exist so a future PR scope
can be pinned to the base it was built on (the MAIN row is mutable); they are empty for MAIN.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models.file import File
from database.models.snapshot import Snapshot

from .access import RepoAccess
from .errors import InvalidArgument, SnapshotNotReady

_SEAL = object()


class SnapshotScope:
    __slots__ = ("repo_id", "snapshot_id", "kind", "status", "commit_sha", "branch_name", "ready_at",
                 "base_snapshot_id", "base_commit_sha", "head_sha", "pr_number", "_access", "_seal")

    def __init__(self, *, _issuer, access: RepoAccess, snapshot: Snapshot):
        if _issuer is not _SEAL:
            raise TypeError("SnapshotScope is issued by resolve_scope() only")
        values = {
            "repo_id": snapshot.repo_id, "snapshot_id": snapshot.snapshot_id, "kind": snapshot.kind,
            "status": snapshot.status, "commit_sha": snapshot.commit_sha,
            "branch_name": snapshot.branch_name, "ready_at": snapshot.ready_at,
            "base_snapshot_id": snapshot.base_snapshot_id, "base_commit_sha": snapshot.base_commit_sha,
            "head_sha": snapshot.head_sha, "pr_number": snapshot.pr_number,
            "_access": access, "_seal": _SEAL,
        }
        for name, value in values.items():
            object.__setattr__(self, name, value)

    def __setattr__(self, name, value):
        raise AttributeError("SnapshotScope is immutable")

    def __delattr__(self, name):
        raise AttributeError("SnapshotScope is immutable")

    def __copy__(self):
        raise TypeError("SnapshotScope cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("SnapshotScope cannot be copied")

    def __reduce_ex__(self, protocol):
        raise TypeError("SnapshotScope cannot be pickled")

    def __repr__(self) -> str:
        return f"<SnapshotScope {self.kind} {str(self.commit_sha)[:8]}>"

    def assert_issued_for(self, access: RepoAccess) -> None:
        """Raises unless this scope was issued by resolve_scope() for exactly this access."""
        if getattr(self, "_seal", None) is not _SEAL:
            raise TypeError("not a SnapshotScope issued by resolve_scope()")
        if self._access is not access or self.repo_id != access.repo_id:
            raise PermissionError("this scope was issued for a different access")


def resolve_scope(db: Session, access: RepoAccess, snapshot: str | None = "main") -> SnapshotScope:
    access.assert_issued()
    if snapshot is not None and (not isinstance(snapshot, str) or snapshot.strip().lower() != "main"):
        raise InvalidArgument("only the MAIN snapshot is supported in this version.")

    snap = db.scalar(select(Snapshot).where(
        Snapshot.repo_id == access.repo_id, Snapshot.kind == "MAIN"))
    if snap is None:
        raise SnapshotNotReady("NOT_STARTED")
    if snap.status != "READY":
        raise SnapshotNotReady(snap.status)
    return SnapshotScope(_issuer=_SEAL, access=access, snapshot=snap)


def layer_files(scope: SnapshotScope):
    """
    The files visible in the scope, as a SELECT. The single seam for layers: today a plain filter on the
    MAIN snapshot; a PR scope will return `effective_files(snapshot_id)` instead, and everything else
    (symbols, calls, imports) joins to this, so it needs no change.
    """
    return select(File).where(File.repo_id == scope.repo_id, File.snapshot_id == scope.snapshot_id)
