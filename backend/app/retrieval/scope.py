"""
Snapshot scope: which snapshot (and therefore which commit) a request reads.

`resolve_scope` is the only way to obtain a `SnapshotScope`. It re-checks in the database that the
snapshot belongs to the repository of the given access and is READY, and it binds the scope to that exact
access object. `resolve_scope` serves MAIN; `resolve_pr_scope` serves a pull request layer (refusing stale ones).

The anchor fields (`base_snapshot_id`, `base_commit_sha`, `base_generation`, `head_sha`, `pr_number`) pin a PR scope to the
base it was built on (the MAIN row is mutable); they are empty for MAIN.
"""
from __future__ import annotations

from sqlalchemy import column, func, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session

from database.models.file import File
from database.models.snapshot import Snapshot

from .access import RepoAccess
from .errors import InvalidArgument, NotFound, PinMismatch, SnapshotNotReady, StaleOverlay

_SEAL = object()


class SnapshotScope:
    __slots__ = ("repo_id", "snapshot_id", "kind", "status", "commit_sha", "branch_name", "ready_at",
                 "base_snapshot_id", "base_commit_sha", "head_sha", "pr_number", "base_generation", "_access", "_seal")

    def __init__(self, *, _issuer, access: RepoAccess, snapshot: Snapshot):
        if _issuer is not _SEAL:
            raise TypeError("SnapshotScope is issued by resolve_scope() only")
        values = {
            "repo_id": snapshot.repo_id, "snapshot_id": snapshot.snapshot_id, "kind": snapshot.kind,
            "status": snapshot.status, "commit_sha": snapshot.commit_sha,
            "branch_name": snapshot.branch_name, "ready_at": snapshot.ready_at,
            "base_snapshot_id": snapshot.base_snapshot_id, "base_commit_sha": snapshot.base_commit_sha,
            "head_sha": snapshot.head_sha, "pr_number": snapshot.pr_number, "base_generation": snapshot.base_generation,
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


def resolve_pr_scope(db: Session, access: RepoAccess, pr_number: int, *, head_sha: str | None = None,
                     base_generation: int | None = None) -> SnapshotScope:
    """
    The scope of one pull request layer of the access's repository.

    Refuses (never serves) a layer that is not READY, whose base generation is not MAIN's current one, or that does not match
    a pin the caller supplied. Callers run this inside the request's REPEATABLE READ transaction, so the check and the reads
    that follow see one consistent database state: the layer cannot become stale halfway through a response.
    """
    access.assert_issued()
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number <= 0 or pr_number > 2 ** 31 - 1:
        raise InvalidArgument("pull request number must be a positive integer.")
    snap = db.scalar(select(Snapshot).where(
        Snapshot.repo_id == access.repo_id, Snapshot.kind == "PR", Snapshot.pr_number == pr_number))
    if snap is None:
        raise NotFound("Pull request layer not found.")           # unknown, closed and not-yet-built look the same
    if snap.status != "READY":
        raise SnapshotNotReady(snap.status)
    main = db.scalar(select(Snapshot).where(Snapshot.repo_id == access.repo_id, Snapshot.kind == "MAIN"))
    if (main is None or main.status != "READY" or snap.base_snapshot_id != main.snapshot_id
            or snap.base_generation != main.index_generation):
        raise StaleOverlay(pr_number=pr_number, head_sha=snap.head_sha)
    if head_sha is not None and head_sha.lower() != (snap.head_sha or ""):
        raise PinMismatch("The pull request layer is at a different head commit than the one pinned.",
                          pinned_head_sha=head_sha, layer_head_sha=snap.head_sha)
    if base_generation is not None and base_generation != snap.base_generation:
        raise PinMismatch("The pull request layer was built against a different base generation than the one pinned.",
                          pinned_base_generation=base_generation, layer_base_generation=snap.base_generation)
    return SnapshotScope(_issuer=_SEAL, access=access, snapshot=snap)


def in_layer(scope: SnapshotScope, files):
    """
    SQL condition "this file (an entity or alias of `File`) belongs to the scope's layer". MAIN: the snapshot's own files.
    PR: `effective_files` (the PR's files plus the base files it did not replace or delete; tombstones are hidden).
    This is the only definition of layer membership in the retrieval queries.
    """
    if scope.kind == "PR":
        ef = func.effective_files(scope.snapshot_id).table_valued(column("file_id", PG_UUID(as_uuid=True)))
        return files.file_id.in_(select(ef.c.file_id))
    return files.snapshot_id == scope.snapshot_id


def layer_files(scope: SnapshotScope):
    """
    The files visible in the scope, as a SELECT. The single seam for layers: today a plain filter on the
    MAIN snapshot, or `effective_files(snapshot_id)` for a PR scope (see `in_layer`); everything else
    (symbols, calls, imports) joins to this, so it needs no change.
    """
    return select(File).where(File.repo_id == scope.repo_id, in_layer(scope, File))
