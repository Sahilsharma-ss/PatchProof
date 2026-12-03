
# import uuid

# from sqlalchemy import (
#     String,
#     Text,
#     Integer,
#     DateTime,
#     ForeignKey,
#     ForeignKeyConstraint,
#     text,
# )
# from sqlalchemy.dialects.postgresql import UUID, JSONB
# from sqlalchemy.orm import Mapped, mapped_column

# from database.base import Base


# class FunctionCall(Base):
#     __tablename__ = "function_calls"

#     __table_args__ = (
#         ForeignKeyConstraint(
#             ["repo_id", "source_file_id"],
#             ["files.repo_id", "files.file_id"],
#             name="fk_calls_source_file",
#         ),
#         ForeignKeyConstraint(
#             ["repo_id", "source_symbol_id"],
#             ["symbols.repo_id", "symbols.symbol_id"],
#             name="fk_calls_source_symbol",
#         ),
#         ForeignKeyConstraint(
#             ["repo_id", "target_symbol_id"],
#             ["symbols.repo_id", "symbols.symbol_id"],
#             name="fk_calls_target_symbol",
#         ),
#     )

#     call_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         primary_key=True,
#         server_default=text("gen_random_uuid()"),
#     )

#     repo_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         ForeignKey(
#             "repositories.repo_id",
#             name="fk_calls_repository",
#         ),
#         nullable=False,
#     )

#     source_file_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         nullable=False,
#     )

#     source_symbol_id: Mapped[uuid.UUID | None] = mapped_column(
#         UUID(as_uuid=True),
#         nullable=True,
#     )

#     target_symbol_id: Mapped[uuid.UUID | None] = mapped_column(
#         UUID(as_uuid=True),
#         nullable=True,
#     )

#     called_name: Mapped[str] = mapped_column(
#         String,
#         nullable=False,
#     )

#     arguments: Mapped[list] = mapped_column(
#         JSONB,
#         nullable=False,
#         server_default=text("'[]'::jsonb"),
#     )

#     line_number: Mapped[int | None] = mapped_column(
#         Integer,
#         nullable=True,
#     )

#     created_at: Mapped[DateTime | None] = mapped_column(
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
    text,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class FunctionCall(Base):
    __tablename__ = "function_calls"

    __table_args__ = (
        ForeignKeyConstraint(
            ["repo_id", "source_file_id"],
            ["files.repo_id", "files.file_id"],
            name="fk_calls_source_file",
        ),
        ForeignKeyConstraint(
            ["repo_id", "source_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            name="fk_calls_source_symbol",
        ),
        ForeignKeyConstraint(
            ["repo_id", "target_symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            name="fk_calls_target_symbol",
        ),
    )

    call_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )

    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "repositories.repo_id",
            name="fk_calls_repository",
        ),
        nullable=False,
    )

    source_file_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )

    source_symbol_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )

    target_symbol_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )

    called_name: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )

    arguments: Mapped[list] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )

    line_number: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    created_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=True,
    )

    extra: Mapped[dict | None] = mapped_column(
        JSONB,
        nullable=True,
    )
