import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKeyConstraint, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base
from database.enums import RESOLUTIONS, in_check


class FunctionCall(Base):
    """A call site (a fact) plus the symbol it was resolved to (derived)."""

    __tablename__ = "function_calls"
    __table_args__ = (
        ForeignKeyConstraint(
            ["repo_id", "source_file_id"],
            ["files.repo_id", "files.file_id"],
            ondelete="CASCADE",
            name="fk_calls_source_file",
        ),
        ForeignKeyConstraint(
            ["repo_id", "source_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            ondelete="CASCADE",
            name="fk_calls_source_symbol",
        ),
        # `SET NULL (col)` (PostgreSQL 15+) only nulls the target column; a plain
        # SET NULL would also try to null repo_id. Safety net only: persistence
        # also marks these rows PENDING explicitly.
        ForeignKeyConstraint(
            ["repo_id", "target_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            ondelete="SET NULL (target_symbol_id)",
            name="fk_calls_target_symbol",
        ),
        in_check("resolution", RESOLUTIONS, "function_calls_resolution_check"),
        Index("ix_calls_repo_target_symbol", "repo_id", "target_symbol_id"),  # callers
        Index("ix_calls_repo_source_symbol", "repo_id", "source_symbol_id"),  # callees
        Index("ix_calls_repo_source_file", "repo_id", "source_file_id"),
        Index("ix_calls_repo_called_name", "repo_id", "called_name"),
        Index("ix_calls_pending", "repo_id", postgresql_where=text("resolution = 'PENDING'")),
    )

    call_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # NULL = module level
    called_name: Mapped[str] = mapped_column(String, nullable=False)
    receiver: Mapped[str | None] = mapped_column(String)
    call_kind: Mapped[str | None] = mapped_column(String(30))
    arguments: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    line_number: Mapped[int | None] = mapped_column(Integer)
    target_symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    resolution: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'PENDING'")
    )
    resolution_method: Mapped[str | None] = mapped_column(String(50))
    candidate_count: Mapped[int | None] = mapped_column(Integer)
    extra: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
