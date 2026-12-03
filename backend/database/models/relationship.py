
import uuid

from sqlalchemy import (
    String,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class Relationship(Base):
    __tablename__ = "relationships"

    __table_args__ = (
        ForeignKeyConstraint(
            ["repo_id", "source_file_id"],
            ["files.repo_id", "files.file_id"],
            name="fk_relationship_source_file",
        ),
        ForeignKeyConstraint(
            ["repo_id", "target_file_id"],
            ["files.repo_id", "files.file_id"],
            name="fk_relationship_target_file",
        ),
        ForeignKeyConstraint(
            ["repo_id", "source_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            name="fk_relationship_source_symbol",
        ),
        ForeignKeyConstraint(
            ["repo_id", "target_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            name="fk_relationship_target_symbol",
        ),
    )

    relationship_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )

    source_file_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )

    target_file_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )

    source_symbol_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )

    target_symbol_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )

    relationship_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "repositories.repo_id",
            name="relationships_repo_id_fkey",
        ),
        nullable=False,
    )

    created_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=True,
    )
