import uuid
from datetime import datetime

from sqlalchemy import (CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, SmallInteger, String,
                        UniqueConstraint, text)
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
        UniqueConstraint("repo_id", "call_id", name="unique_repo_call_id"),      # composite FK target
        # A link exists exactly when the call is EXACT or INFERRED, and every attempted resolution has
        # evidence (design doc 08, section 8.2). The BEFORE UPDATE trigger in migration 0006 turns a link
        # that loses its target (FK `SET NULL`) back into PENDING so this stays true.
        CheckConstraint("(resolution IN ('EXACT', 'INFERRED')) = (target_symbol_id IS NOT NULL)",
                        name="function_calls_linked_iff_target"),
        CheckConstraint("resolution = 'PENDING' OR (evidence IS NOT NULL AND jsonb_typeof(evidence) = 'object')",
                        name="function_calls_evidence_present"),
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
    # Why and how: ordered proof steps, caveats, external origin, target key (doc 08, section 7).
    evidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))   # None -> SQL NULL, never JSON null
    reason_code: Mapped[str | None] = mapped_column(String(40))      # why UNRESOLVED / AMBIGUOUS
    resolver_version: Mapped[int | None] = mapped_column(SmallInteger)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    extra: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
