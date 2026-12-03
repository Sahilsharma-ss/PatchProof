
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


# class Parameter(Base):
#     __tablename__ = "parameters"

#     __table_args__ = (
#         ForeignKeyConstraint(
#             ["repo_id", "symbol_id"],
#             ["symbols.repo_id", "symbols.symbol_id"],
#             name="fk_parameters_symbol",
#         ),
#     )

#     parameter_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         primary_key=True,
#         server_default=text("gen_random_uuid()"),
#     )

#     repo_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         ForeignKey(
#             "repositories.repo_id",
#             name="fk_parameters_repository",
#         ),
#         nullable=False,
#     )

#     symbol_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         nullable=False,
#     )

#     parameter_name: Mapped[str] = mapped_column(
#         String,
#         nullable=False,
#     )

#     parameter_type: Mapped[str | None] = mapped_column(
#         Text,
#         nullable=True,
#     )

#     default_value: Mapped[str | None] = mapped_column(
#         Text,
#         nullable=True,
#     )

#     position: Mapped[int] = mapped_column(
#         Integer,
#         nullable=False,
#     )

#     parameter_kind: Mapped[str | None] = mapped_column(
#         String,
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


class Parameter(Base):
    __tablename__ = "parameters"

    __table_args__ = (
        ForeignKeyConstraint(
            ["repo_id", "symbol_id"],
            ["symbols.repo_id", "symbols.symbol_id"],
            name="fk_parameters_symbol",
        ),
    )

    parameter_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )

    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "repositories.repo_id",
            name="fk_parameters_repository",
        ),
        nullable=False,
    )

    symbol_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )

    parameter_name: Mapped[str] = mapped_column(
        String,
        nullable=False,
    )

    parameter_type: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    default_value: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    position: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    parameter_kind: Mapped[str | None] = mapped_column(
        String,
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
