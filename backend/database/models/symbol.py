
# import uuid

# from sqlalchemy import (
#     String,
#     Text,
#     Integer,
#     DateTime,
#     ForeignKey,
#     ForeignKeyConstraint,
#     UniqueConstraint,
#     text,
# )
# from sqlalchemy.dialects.postgresql import UUID
# from sqlalchemy.orm import Mapped, mapped_column

# from database.base import Base


# class Symbol(Base):
#     __tablename__ = "symbols"

#     __table_args__ = (
#         UniqueConstraint(
#             "repo_id",
#             "symbol_id",
#             name="unique_repo_symbol_id",
#         ),
#         ForeignKeyConstraint(
#             ["repo_id", "file_id"],
#             ["files.repo_id", "files.file_id"],
#             name="fk_symbols_repository_file",
#         ),
#         ForeignKeyConstraint(
#             ["repo_id", "parent_symbol_id"],
#             ["symbols.repo_id", "symbols.symbol_id"],
#             name="fk_symbols_parent_same_repo",
#         ),
#     )

#     symbol_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         primary_key=True,
#         server_default=text("gen_random_uuid()"),
#     )

#     file_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         nullable=False,
#     )

#     parent_symbol_id: Mapped[uuid.UUID | None] = mapped_column(
#         UUID(as_uuid=True),
#         nullable=True,
#     )

#     symbol_name: Mapped[str] = mapped_column(
#         String(255),
#         nullable=False,
#     )

#     qualified_name: Mapped[str] = mapped_column(
#         Text,
#         nullable=False,
#     )

#     symbol_type: Mapped[str] = mapped_column(
#         String(50),
#         nullable=False,
#     )

#     signature: Mapped[str | None] = mapped_column(
#         Text,
#         nullable=True,
#     )

#     return_type: Mapped[str | None] = mapped_column(
#         Text,
#         nullable=True,
#     )

#     start_line: Mapped[int | None] = mapped_column(
#         Integer,
#         nullable=True,
#     )

#     end_line: Mapped[int | None] = mapped_column(
#         Integer,
#         nullable=True,
#     )

#     visibility: Mapped[str | None] = mapped_column(
#         String(30),
#         nullable=True,
#     )

#     docstring: Mapped[str | None] = mapped_column(
#         Text,
#         nullable=True,
#     )

#     repo_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         ForeignKey(
#             "repositories.repo_id",
#             name="symbols_repo_id_fkey",
#         ),
#         nullable=False,
#     )

#     created_at: Mapped[DateTime | None] = mapped_column(
#         DateTime(timezone=True),
#         server_default=text("now()"),
#         nullable=True,
#     )

#     updated_at: Mapped[DateTime | None] = mapped_column(
#         DateTime(timezone=True),
#         server_default=text("now()"),
#         nullable=True,
#     )




import uuid

from sqlalchemy import (
    String,
    Text,
    Integer,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class Symbol(Base):
    __tablename__ = "symbols"

    __table_args__ = (
        UniqueConstraint(
            "repo_id",
            "symbol_id",
            name="unique_repo_symbol_id",
        ),
        ForeignKeyConstraint(
            ["repo_id", "file_id"],
            ["files.repo_id", "files.file_id"],
            name="fk_symbols_repository_file",
        ),
        ForeignKeyConstraint(
            ["repo_id", "parent_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            name="fk_symbols_parent_same_repo",
        ),
    )

    symbol_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )

    parser_symbol_id: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    file_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )

    parent_symbol_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )

    symbol_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    qualified_name: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    symbol_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    signature: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    return_type: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    start_line: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    end_line: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    visibility: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
    )

    docstring: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "repositories.repo_id",
            name="symbols_repo_id_fkey",
        ),
        nullable=False,
    )

    created_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=True,
    )

    updated_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=True,
    )

    extra: Mapped[dict | None] = mapped_column(
        JSONB,
        nullable=True,
    )
