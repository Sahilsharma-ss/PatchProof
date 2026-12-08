import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base
from database.enums import SCAN_STATUSES, SCAN_TYPES, SNAPSHOT_KINDS, SNAPSHOT_STATUSES, in_check


class Snapshot(Base):
    """
    One logical state of a repository.

    MAIN: the trusted state of the default branch (one per repository, updated
          in place by incremental scans).
    PR:   a small overlay holding only the files a pull request changes. It is
          deleted when the pull request is closed or merged.
    """

    __tablename__ = "snapshots"
    __table_args__ = (
        UniqueConstraint("repo_id", "snapshot_id", name="unique_repo_snapshot_id"),
        ForeignKeyConstraint(
            ["repo_id", "base_snapshot_id"],
            ["snapshots.repo_id", "snapshots.snapshot_id"],
            name="fk_snapshots_base_same_repo",
        ),
        in_check("kind", SNAPSHOT_KINDS, "snapshots_kind_check"),
        in_check("status", SNAPSHOT_STATUSES, "snapshots_status_check"),
        CheckConstraint(
            "(kind IN ('MAIN', 'REBUILD', 'RETIRED') AND base_snapshot_id IS NULL AND pr_number IS NULL)"
            " OR (kind = 'PR' AND base_snapshot_id IS NOT NULL AND pr_number IS NOT NULL)",
            name="snapshots_kind_shape_check",
        ),
        # Exactly one MAIN layer per repository.
        Index("uq_snapshots_one_main_per_repo", "repo_id", unique=True,
              postgresql_where=text("kind = 'MAIN'")),
        # A re-delivered webhook cannot build the same PR layer twice.
        Index("uq_snapshots_pr_head", "repo_id", "pr_number", "head_sha", unique=True,
              postgresql_where=text("kind = 'PR'")),
    )

    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("repositories.repo_id", ondelete="CASCADE", name="snapshots_repo_id_fkey"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    # MAIN: the commit currently indexed (changed only when a scan commits).
    # PR:   the head commit.
    commit_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    branch_name: Mapped[str | None] = mapped_column(String(255))
    base_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    base_commit_sha: Mapped[str | None] = mapped_column(String(40))
    pr_number: Mapped[int | None] = mapped_column(Integer)
    head_sha: Mapped[str | None] = mapped_column(String(40))
    # PR: MAIN's index_generation this overlay was built against (stale when MAIN has moved on; migration 0012).
    base_generation: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'BUILDING'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    index_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    tree_digest: Mapped[str | None] = mapped_column(String(64))


class Scan(Base):
    """One indexing attempt on a snapshot (kept for history and debugging)."""

    __tablename__ = "scans"
    __table_args__ = (
        ForeignKeyConstraint(
            ["repo_id", "snapshot_id"],
            ["snapshots.repo_id", "snapshots.snapshot_id"],
            ondelete="CASCADE",
            name="fk_scans_snapshot",
        ),
        in_check("scan_type", SCAN_TYPES, "scans_type_check"),
        in_check("status", SCAN_STATUSES, "scans_status_check"),
        Index("ix_scans_repo_started", "repo_id", "started_at"),
        # Never two concurrent scans on one layer.
        Index("uq_scans_one_running_per_snapshot", "snapshot_id", unique=True,
              postgresql_where=text("status = 'RUNNING'")),
    )

    scan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("repositories.repo_id", ondelete="CASCADE", name="scans_repo_id_fkey"),
        nullable=False,
    )
    snapshot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    scan_type: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, server_default=text("'QUEUED'")
    )
    from_commit_sha: Mapped[str | None] = mapped_column(String(40))
    to_commit_sha: Mapped[str] = mapped_column(String(40), nullable=False)
    files_added: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    files_updated: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    files_unchanged: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    files_deleted: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    files_failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    calls_resolved: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    calls_unresolved: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    # Reference-resolution coverage of this scan (counts by status and reason; doc 08, section 8.5).
    resolution_stats: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
