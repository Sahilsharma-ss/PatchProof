import uuid
from datetime import datetime

from sqlalchemy import (CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, SmallInteger, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base
from database.enums import RESOLUTIONS, in_check


class Import(Base):
    """An import statement (a fact) plus where it was resolved to (derived)."""

    __tablename__ = "imports"
    __table_args__ = (
        ForeignKeyConstraint(
            ["repo_id", "file_id"],
            ["files.repo_id", "files.file_id"],
            ondelete="CASCADE",
            name="fk_imports_file",
        ),
        # Safety net only: persistence also marks these rows PENDING explicitly.
        ForeignKeyConstraint(
            ["repo_id", "target_file_id"],
            ["files.repo_id", "files.file_id"],
            ondelete="SET NULL (target_file_id)",
            name="fk_imports_target_file",
        ),
        ForeignKeyConstraint(
            ["repo_id", "target_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            ondelete="SET NULL (target_symbol_id)",
            name="fk_imports_target_symbol",
        ),
        in_check("resolution", RESOLUTIONS, "imports_resolution_check"),
        UniqueConstraint("repo_id", "import_id", name="unique_repo_import_id"),  # composite FK target
        CheckConstraint(
            "(resolution IN ('EXACT', 'INFERRED')) = (target_file_id IS NOT NULL OR target_symbol_id IS NOT NULL)",
            name="imports_linked_iff_target"),
        CheckConstraint("resolution = 'PENDING' OR (evidence IS NOT NULL AND jsonb_typeof(evidence) = 'object')",
                        name="imports_evidence_present"),
        Index("ix_imports_repo_file", "repo_id", "file_id"),
        Index("ix_imports_repo_target_file", "repo_id", "target_file_id"),
        Index("ix_imports_repo_target_symbol", "repo_id", "target_symbol_id"),
        Index("ix_imports_pending", "repo_id", postgresql_where=text("resolution = 'PENDING'")),
    )

    import_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    module_name: Mapped[str] = mapped_column(Text, nullable=False)
    imported_name: Mapped[str | None] = mapped_column(String)
    alias: Mapped[str | None] = mapped_column(String)
    line_number: Mapped[int | None] = mapped_column(Integer)
    target_file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    resolution: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'PENDING'")
    )
    resolution_method: Mapped[str | None] = mapped_column(String(50))
    candidate_count: Mapped[int | None] = mapped_column(Integer)
    evidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))   # None -> SQL NULL, never JSON null
    reason_code: Mapped[str | None] = mapped_column(String(40))
    resolver_version: Mapped[int | None] = mapped_column(SmallInteger)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    extra: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
