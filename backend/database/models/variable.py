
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
# from sqlalchemy.dialects.postgresql import UUID
# from sqlalchemy.orm import Mapped, mapped_column

# from database.base import Base


# class Variable(Base):
#     __tablename__ = "variables"

#     __table_args__ = (
#         ForeignKeyConstraint(
#             ["repo_id", "file_id"],
#             ["files.repo_id", "files.file_id"],
#             name="fk_variables_file",
#         ),
#         ForeignKeyConstraint(
#             ["repo_id", "symbol_id"],
#             ["symbols.repo_id", "symbols.symbol_id"],
#             name="fk_variables_symbol",
#         ),
#     )

#     variable_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         primary_key=True,
#         server_default=text("gen_random_uuid()"),
#     )

#     repo_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         ForeignKey(
#             "repositories.repo_id",
#             name="fk_variables_repository",
#         ),
#         nullable=False,
#     )

#     file_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         nullable=False,
#     )

#     symbol_id: Mapped[uuid.UUID | None] = mapped_column(
#         UUID(as_uuid=True),
#         nullable=True,
#     )

#     variable_name: Mapped[str] = mapped_column(
#         String,
#         nullable=False,
#     )

#     variable_type: Mapped[str | None] = mapped_column(
#         Text,
#         nullable=True,
#     )

#     scope: Mapped[str | None] = mapped_column(
#         String,
#         nullable=True,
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


class Variable(Base):
    __tablename__ = "variables"

    __table_args__ = (
        ForeignKeyConstraint(
            ["repo_id", "file_id"],
            ["files.repo_id", "files.file_id"],
            name="fk_variables_file",
        ),
        ForeignKeyConstraint(
            ["repo_id", "symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            name="fk_variables_symbol",
        ),
    )

    variable_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )

    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "repositories.repo_id",
            name="fk_variables_repository",
        ),
        nullable=False,
    )

    file_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )

    symbol_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )

    variable_name: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )

    variable_type: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    scope: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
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
