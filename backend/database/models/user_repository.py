import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base
from database.enums import USER_ROLES, in_check


class UserRepository(Base):
    """A row here is what authorises a user to read a repository."""

    __tablename__ = "user_repositories"
    __table_args__ = (in_check("role", USER_ROLES, "user_repositories_role_check"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.user_id", ondelete="CASCADE", name="user_repositories_user_id_fkey"),
        primary_key=True,
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("repositories.repo_id", ondelete="CASCADE", name="user_repositories_repo_id_fkey"),
        primary_key=True,
        index=True,
    )
    role: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'MEMBER'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
