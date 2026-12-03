
from sqlalchemy import ForeignKey, ForeignKeyConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base


class UserRepository(Base):
    __tablename__ = "user_repositories"

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "users.user_id",
            name="user_repositories_user_id_fkey",
        ),
        primary_key=True,
    )

    repo_id: Mapped[str] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "repositories.repo_id",
            name="user_repositories_repo_id_fkey",
        ),
        primary_key=True,
    )
