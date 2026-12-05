import uuid

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class PrResolutionOverride(Base):
    """A MAIN reference whose result differs under a PR overlay (migration 0012; see app/indexing/overlay_view.py)."""
    __tablename__ = "pr_resolution_overrides"
    __table_args__ = (CheckConstraint("kind IN ('CALL','IMPORT','REFERENCE')", name="pr_resolution_overrides_kind_check"),)

    pr_snapshot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("snapshots.snapshot_id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), primary_key=True)
    ref_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    resolution: Mapped[str] = mapped_column(String(12), nullable=False)
    target_file_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    resolution_method: Mapped[str | None] = mapped_column(String(60))
    reason_code: Mapped[str | None] = mapped_column(String(60))
    candidate_count: Mapped[int | None] = mapped_column(Integer)
    evidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    resolver_version: Mapped[int | None] = mapped_column(Integer)
    candidates: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))


class PrEdgeOverride(Base):
    """The complete edge set of a MAIN symbol under a PR overlay (an empty list means no edges)."""
    __tablename__ = "pr_edge_overrides"

    pr_snapshot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("snapshots.snapshot_id", ondelete="CASCADE"), primary_key=True)
    source_symbol_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    edge_types: Mapped[str] = mapped_column(Text, primary_key=True)     # sorted, comma-separated relationship types replaced
    edges: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    unresolved_bases: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
