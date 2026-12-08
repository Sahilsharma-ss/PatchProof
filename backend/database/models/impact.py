import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class ImpactRun(Base):
    """One impact analysis (migration 0011). Derived data: never read by graph maintenance."""
    __tablename__ = "impact_runs"
    __table_args__ = (
        CheckConstraint("kind IN ('COMMIT','PR')", name="impact_runs_kind_check"),
        CheckConstraint("status IN ('RUNNING','COMPLETED','FAILED')", name="impact_runs_status_check"),
        Index("ix_impact_runs_repo", "repo_id", text("started_at DESC")),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("repositories.repo_id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    generation: Mapped[int | None] = mapped_column(BigInteger)
    base_commit_sha: Mapped[str | None] = mapped_column(String(40))
    head_commit_sha: Mapped[str | None] = mapped_column(String(40))
    pr_number: Mapped[int | None] = mapped_column(Integer)
    analysis_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default=text("'RUNNING'"))
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    budgets: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    seed_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    node_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ImpactNode(Base):
    __tablename__ = "impact_nodes"
    __table_args__ = (
        CheckConstraint("channel IN ('CONTRACT','BEHAVIOR')", name="impact_nodes_channel_check"),
        CheckConstraint("node_kind IN ('SYMBOL','FILE')", name="impact_nodes_kind_check"),
        CheckConstraint("state IN ('UNCERTAIN','IMPACTED')", name="impact_nodes_state_check"),
        Index("ix_impact_nodes_state", "run_id", "state", "distance"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("impact_runs.run_id", ondelete="CASCADE"), primary_key=True)
    node_ref: Mapped[str] = mapped_column(Text, primary_key=True)
    channel: Mapped[str] = mapped_column(String(8), primary_key=True)
    node_kind: Mapped[str] = mapped_column(String(6), nullable=False)
    symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    file_path: Mapped[str | None] = mapped_column(Text)
    qualified_name: Mapped[str | None] = mapped_column(Text)
    symbol_type: Mapped[str | None] = mapped_column(String(50))
    start_line: Mapped[int | None] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(10), nullable=False)
    is_seed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    reason: Mapped[str | None] = mapped_column(Text)
    via: Mapped[str | None] = mapped_column(String(24))
    origin_ref: Mapped[str | None] = mapped_column(Text)
    distance: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
