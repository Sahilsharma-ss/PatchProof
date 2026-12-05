import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class GithubInstallation(Base):
    """What the reconciler last saw of an installation (migration 0013)."""
    __tablename__ = "github_installations"
    __table_args__ = (CheckConstraint("state IN ('ACTIVE','SUSPENDED','DELETED')", name="github_installations_state_check"),)

    installation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int | None] = mapped_column(BigInteger)
    account_login: Mapped[str | None] = mapped_column(Text)
    account_type: Mapped[str | None] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(10), nullable=False, server_default=text("'ACTIVE'"))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class AccessEvent(Base):
    """Append-only audit trail of authorization transitions."""
    __tablename__ = "access_events"
    __table_args__ = (Index("ix_access_events_at", text("at DESC")),)

    event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    event: Mapped[str] = mapped_column(String(24), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    repo_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    installation_id: Mapped[int | None] = mapped_column(BigInteger)
    source: Mapped[str | None] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
