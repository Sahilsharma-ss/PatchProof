# from sqlalchemy.dialects.postgresql import UUID, JSONB
# import uuid

# from sqlalchemy import (
#     String,
#     Text,
#     BigInteger,
#     Boolean,
#     DateTime,
#     ForeignKey,
#     UniqueConstraint,
#     text,
# )
# from sqlalchemy.dialects.postgresql import UUID
# from sqlalchemy.orm import Mapped, mapped_column

# from database.base import Base


# class File(Base):
#     __tablename__ = "files"

#     __table_args__ = (
#         UniqueConstraint(
#             "repo_id",
#             "file_id",
#             name="unique_repo_file_id",
#         ),
#         UniqueConstraint(
#             "repo_id",
#             "file_path",
#             name="unique_repo_file_path",
#         ),
#     )

#     file_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         primary_key=True,
#         server_default=text("gen_random_uuid()"),
#     )

#     repo_id: Mapped[uuid.UUID] = mapped_column(
#         UUID(as_uuid=True),
#         ForeignKey(
#             "repositories.repo_id",
#             name="files_repo_id_fkey",
#         ),
#         nullable=False,
#     )

#     file_path: Mapped[str] = mapped_column(
#         Text,
#         nullable=False,
#     )

#     file_name: Mapped[str] = mapped_column(
#         String(255),
#         nullable=False,
#     )

#     extension: Mapped[str | None] = mapped_column(
#         String(50),
#         nullable=True,
#     )

#     language: Mapped[str | None] = mapped_column(
#         String(100),
#         nullable=True,
#     )

#     content_hash: Mapped[str | None] = mapped_column(
#         String(64),
#         nullable=True,
#     )

#     size_bytes: Mapped[int | None] = mapped_column(
#         BigInteger,
#         nullable=True,
#     )

#     is_deleted: Mapped[bool | None] = mapped_column(
#         Boolean,
#         nullable=True,
#         server_default=text("false"),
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
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class File(Base):
    __tablename__ = "files"

    __table_args__ = (
        UniqueConstraint(
            "repo_id",
            "file_id",
            name="unique_repo_file_id",
        ),
        UniqueConstraint(
            "repo_id",
            "file_path",
            name="unique_repo_file_path",
        ),
    )

    file_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )

    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "repositories.repo_id",
            name="files_repo_id_fkey",
        ),
        nullable=False,
    )

    file_path: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    file_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    extension: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    language: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    content_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    size_bytes: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )

    is_deleted: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        server_default=text("false"),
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
