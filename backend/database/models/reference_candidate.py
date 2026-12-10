import uuid
from datetime import datetime

from sqlalchemy import (CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, Text, text)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class ReferenceCandidate(Base):
    """
    One proven alternative of an AMBIGUOUS reference (doc 08, section 8.3). Exactly one of
    call_id / import_id / ref_id names the reference, exactly one of candidate_symbol_id / candidate_file_id names the
    alternative. Rows vanish with their reference or their candidate (cascade), so a stale candidate cannot
    survive. At most 10 per reference are stored (`candidate_count` on the reference holds the real number).
    """

    __tablename__ = "reference_candidates"
    __table_args__ = (
        ForeignKeyConstraint(["repo_id", "call_id"], ["function_calls.repo_id", "function_calls.call_id"],
                             ondelete="CASCADE", name="fk_candidates_call"),
        ForeignKeyConstraint(["repo_id", "import_id"], ["imports.repo_id", "imports.import_id"],
                             ondelete="CASCADE", name="fk_candidates_import"),
        ForeignKeyConstraint(["repo_id", "ref_id"], ["entity_references.repo_id", "entity_references.ref_id"],
                             ondelete="CASCADE", name="fk_candidates_ref"),
        ForeignKeyConstraint(["repo_id", "candidate_symbol_id"], ["symbols.repo_id", "symbols.symbol_id"],
                             ondelete="CASCADE", name="fk_candidates_symbol"),
        ForeignKeyConstraint(["repo_id", "candidate_file_id"], ["files.repo_id", "files.file_id"],
                             ondelete="CASCADE", name="fk_candidates_file"),
        CheckConstraint("(call_id IS NOT NULL)::int + (import_id IS NOT NULL)::int + (ref_id IS NOT NULL)::int = 1",
                        name="candidates_one_reference"),
        CheckConstraint("(candidate_symbol_id IS NOT NULL) <> (candidate_file_id IS NOT NULL)",
                        name="candidates_one_target"),
        CheckConstraint("rank >= 0 AND rank < 10", name="candidates_rank_range"),
        Index("uq_candidates_call_rank", "call_id", "rank", unique=True, postgresql_where=text("call_id IS NOT NULL")),
        Index("uq_candidates_import_rank", "import_id", "rank", unique=True,
              postgresql_where=text("import_id IS NOT NULL")),
        Index("uq_candidates_ref_rank", "ref_id", "rank", unique=True, postgresql_where=text("ref_id IS NOT NULL")),
        Index("ix_candidates_repo_ref", "repo_id", "ref_id"),
        Index("ix_candidates_repo_call", "repo_id", "call_id"),
        Index("ix_candidates_repo_import", "repo_id", "import_id"),
        Index("ix_candidates_repo_symbol", "repo_id", "candidate_symbol_id"),   # "possible callers of X"
        Index("ix_candidates_repo_file", "repo_id", "candidate_file_id"),
    )

    candidate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    call_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    import_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ref_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    candidate_symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    candidate_file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)     # evidence (paths, lookup routes, names): unbounded, see migration 0014
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False)
