import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKeyConstraint, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base
from database.enums import UNRESOLVED_REFERENCE_STATUSES, in_check


class UnresolvedReference(Base):
    """A free name the parser could not classify. Kept so nothing is silently dropped."""

    __tablename__ = "unresolved_references"
    __table_args__ = (
        ForeignKeyConstraint(
            ["repo_id", "source_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            ondelete="CASCADE",
            name="fk_unresolved_reference_symbol",
        ),
        in_check("resolution_status", UNRESOLVED_REFERENCE_STATUSES,
                 "unresolved_references_status_check"),
        Index("ix_unresolved_repo_symbol", "repo_id", "source_symbol_id"),
    )

    reference_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_symbol_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    reference_name: Mapped[str] = mapped_column(String(255), nullable=False)
    reference_type: Mapped[str | None] = mapped_column(String(50))
    line_number: Mapped[int | None] = mapped_column(Integer)
    resolution_status: Mapped[str] = mapped_column(
        String(30), nullable=False, server_default=text("'UNRESOLVED'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
