import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKeyConstraint, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class Variable(Base):
    __tablename__ = "variables"
    __table_args__ = (
        ForeignKeyConstraint(
            ["repo_id", "file_id"],
            ["files.repo_id", "files.file_id"],
            ondelete="CASCADE",
            name="fk_variables_file",
        ),
        ForeignKeyConstraint(
            ["repo_id", "symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            ondelete="CASCADE",
            name="fk_variables_symbol",
        ),
        Index("ix_variables_repo_file", "repo_id", "file_id"),
        Index("ix_variables_repo_symbol", "repo_id", "symbol_id"),
    )

    variable_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    variable_name: Mapped[str] = mapped_column(String, nullable=False)
    variable_type: Mapped[str | None] = mapped_column(Text)
    scope: Mapped[str | None] = mapped_column(String)
    line_number: Mapped[int | None] = mapped_column(Integer)
    extra: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
