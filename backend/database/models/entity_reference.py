import uuid
from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, SmallInteger, String,
                        Text, UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base
from database.enums import RESOLUTIONS, in_check


class EntityReference(Base):
    """
    A reference made by an entity that is neither an import nor a call: HTML `<script src>` / `<label for>` / fragment
    links, CSS `var()` / `@import` / `animation-name`, SQL foreign keys / table and column references, DOM lookups
    and embedded SQL in programming languages. Same shape as `imports`: the extractor's facts (kind, name, qualifier,
    line, extra) and the resolver's result (target, resolution, evidence, ...) live on one row; a re-extraction of the
    file replaces the row, a change under its target puts it back to PENDING.

    `ref_kind` is free text validated against `app.resolution.reference_kinds` (a new language registers kinds without a
    migration, like `reason_code`).
    """

    __tablename__ = "entity_references"
    __table_args__ = (
        ForeignKeyConstraint(["repo_id", "file_id"], ["files.repo_id", "files.file_id"],
                             ondelete="CASCADE", name="fk_entity_refs_file"),
        ForeignKeyConstraint(["repo_id", "source_symbol_id"], ["symbols.repo_id", "symbols.symbol_id"],
                             ondelete="CASCADE", name="fk_entity_refs_source_symbol"),
        ForeignKeyConstraint(["repo_id", "target_file_id"], ["files.repo_id", "files.file_id"],
                             ondelete="SET NULL (target_file_id)", name="fk_entity_refs_target_file"),
        ForeignKeyConstraint(["repo_id", "target_symbol_id"], ["symbols.repo_id", "symbols.symbol_id"],
                             ondelete="SET NULL (target_symbol_id)", name="fk_entity_refs_target_symbol"),
        in_check("resolution", RESOLUTIONS, "entity_references_resolution_check"),
        UniqueConstraint("repo_id", "ref_id", name="unique_repo_ref_id"),
        CheckConstraint(
            "(resolution IN ('EXACT', 'INFERRED')) = (target_file_id IS NOT NULL OR target_symbol_id IS NOT NULL)",
            name="entity_references_linked_iff_target"),
        CheckConstraint("resolution = 'PENDING' OR (evidence IS NOT NULL AND jsonb_typeof(evidence) = 'object')",
                        name="entity_references_evidence_present"),
        Index("ix_entity_refs_repo_file", "repo_id", "file_id"),
        Index("ix_entity_refs_repo_source_symbol", "repo_id", "source_symbol_id"),
        Index("ix_entity_refs_repo_target_symbol", "repo_id", "target_symbol_id"),
        Index("ix_entity_refs_repo_target_file", "repo_id", "target_file_id"),
        Index("ix_entity_refs_repo_kind", "repo_id", "ref_kind"),
        Index("ix_entity_refs_pending", "repo_id", postgresql_where=text("resolution = 'PENDING'")),
    )

    ref_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))   # NULL = the file itself
    ref_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    ref_name: Mapped[str] = mapped_column(Text, nullable=False)
    qualifier: Mapped[str | None] = mapped_column(Text)
    line_number: Mapped[int | None] = mapped_column(Integer)
    is_dynamic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    target_file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    resolution: Mapped[str] = mapped_column(String(20), nullable=False, server_default=text("'PENDING'"))
    resolution_method: Mapped[str | None] = mapped_column(String(50))
    candidate_count: Mapped[int | None] = mapped_column(Integer)
    evidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    reason_code: Mapped[str | None] = mapped_column(String(40))
    resolver_version: Mapped[int | None] = mapped_column(SmallInteger)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    extra: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)
