import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    SmallInteger,
    Boolean,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base
from database.enums import CHANGE_TYPES, PARSE_STATUSES, in_check


class File(Base):
    """
    A source file inside one snapshot.

    MAIN rows have change_type = 'BASE'. A PR layer only holds the files the
    pull request touches; a deleted file is a row with change_type = 'DELETED'
    and no children.
    """

    __tablename__ = "files"
    __table_args__ = (
        UniqueConstraint("repo_id", "file_id", name="unique_repo_file_id"),
        UniqueConstraint("repo_id", "snapshot_id", "file_path", name="unique_repo_snapshot_file_path"),
        ForeignKeyConstraint(
            ["repo_id", "snapshot_id"],
            ["snapshots.repo_id", "snapshots.snapshot_id"],
            ondelete="CASCADE",
            name="fk_files_snapshot",
        ),
        in_check("change_type", CHANGE_TYPES, "files_change_type_check"),
        in_check("parse_status", PARSE_STATUSES, "files_parse_status_check"),
        Index("ix_files_repo_snapshot_language", "repo_id", "snapshot_id", "language"),
        Index("ix_files_repo_snapshot_tests", "repo_id", "snapshot_id",
              postgresql_where=text("is_test")),
        Index("ix_files_path_trgm", "file_path", postgresql_using="gin",
              postgresql_ops={"file_path": "gin_trgm_ops"}),
    )

    file_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    old_path: Mapped[str | None] = mapped_column(Text)  # set when change_type = 'RENAMED'
    change_type: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default=text("'BASE'")
    )
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    extension: Mapped[str | None] = mapped_column(String(50))
    language: Mapped[str | None] = mapped_column(String(100))
    content_hash: Mapped[str | None] = mapped_column(String(64))
    # Version of the extractor that produced this file's facts (app/services/parser/versions.py);
    # NULL = stored before the marker existed (counts as 1). A lower value than the current one makes
    # the next scan re-extract the file even though its content is unchanged.
    parser_version: Mapped[int | None] = mapped_column(SmallInteger)
    git_blob_sha: Mapped[str | None] = mapped_column(String(40))
    interface_digest: Mapped[str | None] = mapped_column(String(64))
    parse_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("0"))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    line_count: Mapped[int | None] = mapped_column(Integer)
    is_test: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    parse_status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'PARSED'")
    )
    parse_error: Mapped[str | None] = mapped_column(Text)
    module_name: Mapped[str | None] = mapped_column(Text)
    package_name: Mapped[str | None] = mapped_column(Text)
    extra: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
