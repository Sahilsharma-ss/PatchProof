
import uuid

from sqlalchemy import (
    String,
    Integer,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class UnresolvedReference(Base):
    __tablename__ = "unresolved_references"

    __table_args__ = (
        ForeignKeyConstraint(
            ["repo_id", "source_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            name="fk_unresolved_reference_same_repo",
        ),
    )

    reference_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )

    source_symbol_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )

    reference_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    reference_type: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    line_number: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    resolution_status: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
        server_default=text("'UNRESOLVED'"),
    )

    created_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=True,
    )

    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "repositories.repo_id",
            name="unresolved_references_repo_id_fkey",
        ),
        nullable=False,
    )
