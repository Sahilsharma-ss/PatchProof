import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    Computed,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base

_SEARCH_VECTOR = (
    "to_tsvector('simple', "
    "coalesce(symbol_name, '') || ' ' || coalesce(qualified_name, '') || ' ' || "
    "coalesce(signature, '') || ' ' || left(coalesce(docstring, ''), 10000))"
)


class Symbol(Base):
    """A function, class, method, ... defined in a file. Nested via parent_symbol_id."""

    __tablename__ = "symbols"
    __table_args__ = (
        UniqueConstraint("repo_id", "symbol_id", name="unique_repo_symbol_id"),
        ForeignKeyConstraint(
            ["repo_id", "file_id"],
            ["files.repo_id", "files.file_id"],
            ondelete="CASCADE",
            name="fk_symbols_file",
        ),
        ForeignKeyConstraint(
            ["repo_id", "parent_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            ondelete="CASCADE",
            name="fk_symbols_parent_same_repo",
        ),
        # The parser's id only has to be unique inside one file, so the same
        # symbol can exist in MAIN and in a PR layer.
        Index("uq_symbols_file_parser_symbol_id", "file_id", "parser_symbol_id", unique=True,
              postgresql_where=text("parser_symbol_id IS NOT NULL")),
        Index("ix_symbols_repo_file", "repo_id", "file_id"),
        Index("ix_symbols_repo_parent", "repo_id", "parent_symbol_id"),
        Index("ix_symbols_repo_qualified_name", "repo_id", "qualified_name"),
        Index("ix_symbols_repo_body_hash", "repo_id", "body_hash"),
        Index("ix_symbols_name_trgm", "symbol_name", postgresql_using="gin",
              postgresql_ops={"symbol_name": "gin_trgm_ops"}),
        Index("ix_symbols_qualified_name_trgm", "qualified_name", postgresql_using="gin",
              postgresql_ops={"qualified_name": "gin_trgm_ops"}),
        Index("ix_symbols_search_vector", "search_vector", postgresql_using="gin"),
    )

    symbol_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    parent_symbol_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    parser_symbol_id: Mapped[str | None] = mapped_column(Text)
    symbol_name: Mapped[str] = mapped_column(String(255), nullable=False)
    qualified_name: Mapped[str] = mapped_column(Text, nullable=False)
    symbol_type: Mapped[str] = mapped_column(String(50), nullable=False)
    signature: Mapped[str | None] = mapped_column(Text)
    return_type: Mapped[str | None] = mapped_column(Text)
    start_line: Mapped[int | None] = mapped_column(Integer)
    end_line: Mapped[int | None] = mapped_column(Integer)
    decorated_start_line: Mapped[int | None] = mapped_column(Integer)
    visibility: Mapped[str | None] = mapped_column(String(30))
    is_public: Mapped[bool | None] = mapped_column(Boolean)
    is_test: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    docstring: Mapped[str | None] = mapped_column(Text)
    body_hash: Mapped[str | None] = mapped_column(String(64))
    complexity: Mapped[int | None] = mapped_column(Integer)
    search_vector = mapped_column(TSVECTOR, Computed(_SEARCH_VECTOR, persisted=True))
    extra: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
