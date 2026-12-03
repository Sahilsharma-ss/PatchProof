from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models.snapshot import Snapshot

from ..access import RepoAccess
from ..schemas import SnapshotRef


def public_sha(sha: Optional[str]) -> Optional[str]:
    """A commit id for display. The all-zero placeholder used before a commit is known is hidden."""
    if not sha or set(sha) == {"0"}:
        return None
    return sha


def main_snapshot(db: Session, access: RepoAccess) -> Optional[Snapshot]:
    """The repository's MAIN snapshot in ANY state (summary and scan views must work while it is not ready)."""
    access.assert_issued()
    return db.scalar(select(Snapshot).where(
        Snapshot.repo_id == access.repo_id, Snapshot.kind == "MAIN"))


def snapshot_ref_of(snap: Snapshot) -> SnapshotRef:
    ready = snap.status == "READY"
    return SnapshotRef(kind=snap.kind, status=snap.status,
                       commit_sha=public_sha(snap.commit_sha) if ready else None,
                       branch_name=snap.branch_name, indexed_at=snap.ready_at)
