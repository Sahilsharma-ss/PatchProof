import uuid
from datetime import datetime

from sqlalchemy import (CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, SmallInteger, String,
                        text)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base
from database.enums import RELATIONSHIP_TYPES, RESOLUTIONS, in_check


class Relationship(Base):
    """
    Derived edges that are not call sites or imports (those have their own
    tables): inheritance, overrides, test coverage, references, exports.

    An edge is either file -> file or symbol -> symbol. The resolver rebuilds
    these for a snapshot on every scan, so the unique indexes keep that
    idempotent.
    """

    __tablename__ = "relationships"
    __table_args__ = (
        ForeignKeyConstraint(["repo_id", "source_file_id"], ["files.repo_id", "files.file_id"],
                             ondelete="CASCADE", name="fk_relationship_source_file"),
        ForeignKeyConstraint(["repo_id", "target_file_id"], ["files.repo_id", "files.file_id"],
                             ondelete="CASCADE", name="fk_relationship_target_file"),
        ForeignKeyConstraint(["repo_id", "source_symbol_id"], ["symbols.repo_id", "symbols.symbol_id"],
                             ondelete="CASCADE", name="fk_relationship_source_symbol"),
        ForeignKeyConstraint(["repo_id", "target_symbol_id"], ["symbols.repo_id", "symbols.symbol_id"],
                             ondelete="CASCADE", name="fk_relationship_target_symbol"),
        CheckConstraint(
            "(source_file_id IS NOT NULL AND target_file_id IS NOT NULL"
            " AND source_symbol_id IS NULL AND target_symbol_id IS NULL)"
            " OR (source_file_id IS NULL AND target_file_id IS NULL"
            " AND source_symbol_id IS NOT NULL AND target_symbol_id IS NOT NULL)",
            name="valid_relationship_endpoints",
        ),
        in_check("relationship_type", RELATIONSHIP_TYPES, "relationships_type_check"),
        in_check("resolution", RESOLUTIONS, "relationships_resolution_check"),
        Index("uq_relationships_file_edge", "repo_id", "source_file_id", "target_file_id",
              "relationship_type", unique=True, postgresql_where=text("source_file_id IS NOT NULL")),
        Index("uq_relationships_symbol_edge", "repo_id", "source_symbol_id", "target_symbol_id",
              "relationship_type", unique=True, postgresql_where=text("source_symbol_id IS NOT NULL")),
        Index("ix_rel_source_symbol", "repo_id", "source_symbol_id", "relationship_type"),
        Index("ix_rel_target_symbol", "repo_id", "target_symbol_id", "relationship_type"),
        Index("ix_rel_source_file", "repo_id", "source_file_id", "relationship_type"),
        Index("ix_rel_target_file", "repo_id", "target_file_id", "relationship_type"),
    )

    relationship_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    source_symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    relationship_type: Mapped[str] = mapped_column(String(50), nullable=False)
    resolution: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'EXACT'")
    )
    resolution_method: Mapped[str | None] = mapped_column(String(50))
    evidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))   # None -> SQL NULL, never JSON null
    resolver_version: Mapped[int | None] = mapped_column(SmallInteger)
    line_number: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
