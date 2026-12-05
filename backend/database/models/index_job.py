import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class IndexJob(Base):
    """One unit of indexing work (migration 0009; semantics in app/indexing/queue.py)."""
    __tablename__ = "index_jobs"
    __table_args__ = (
        Index("uq_index_jobs_one_running", "repo_id", "lane", unique=True, postgresql_where=text("status = 'RUNNING'")),
        Index("uq_index_jobs_one_queued", "repo_id", "lane", "kind", unique=True, postgresql_where=text("status = 'QUEUED'")),
        Index("ix_index_jobs_claim", "priority", "created_at", postgresql_where=text("status = 'QUEUED'")),
        Index("ix_index_jobs_lease", "lease_expires_at", postgresql_where=text("status = 'RUNNING'")),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("repositories.repo_id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    lane: Mapped[str] = mapped_column(String(40), nullable=False, server_default=text("'MAIN'"))
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default=text("'QUEUED'"))
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("100"))
    target_ref: Mapped[str | None] = mapped_column(Text)
    target_sha: Mapped[str | None] = mapped_column(String(40))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("5"))
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    lease_owner: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WebhookDelivery(Base):
    """The webhook ledger, keyed by GitHub's delivery id (migration 0009)."""
    __tablename__ = "webhook_deliveries"
    __table_args__ = (Index("ix_webhook_deliveries_repo", "github_repo_id", "received_at"),)

    delivery_id: Mapped[str] = mapped_column(Text, primary_key=True)
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    action: Mapped[str | None] = mapped_column(String(40))
    github_repo_id: Mapped[int | None] = mapped_column(BigInteger)
    installation_id: Mapped[int | None] = mapped_column(BigInteger)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    payload_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False, server_default=text("'RECEIVED'"))
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("index_jobs.job_id", ondelete="SET NULL"))
