"""
Repository authorization: the only way to obtain a `RepoAccess`.

A `RepoAccess` is proof that someone may read one repository. It cannot be constructed, copied,
modified or pickled by callers; it is issued by `authorize_repository()` (a user) or `system_access()`
(a trusted server-side job) after a database check made at that moment. `RetrievalService` refuses any
object that was not issued here.

Honest limit: Python cannot stop hostile code running inside the same process from forging an object.
The seal prevents accidents and casual misuse; the real boundary is the router dependency that calls
`authorize_repository`, and review of every call to `system_access`.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models.repository import Repository
from database.models.user_repository import UserRepository

from app.authz import freshness

from .errors import InvalidArgument, NotFound

logger = logging.getLogger(__name__)

_ISSUER = object()                      # private to this package; callers never receive it
_BIGINT = (-(2 ** 63), 2 ** 63 - 1)


class RepoAccess:
    __slots__ = ("user_id", "repo_id", "github_repo_id", "full_name", "role", "kind", "_seal")

    def __init__(self, *, _issuer, user_id, repo_id, github_repo_id, full_name, role, kind):
        if _issuer is not _ISSUER:
            raise TypeError("RepoAccess is issued by authorize_repository() or system_access() only")
        for name, value in (("user_id", user_id), ("repo_id", repo_id), ("github_repo_id", github_repo_id),
                            ("full_name", full_name), ("role", role), ("kind", kind), ("_seal", _ISSUER)):
            object.__setattr__(self, name, value)

    def __setattr__(self, name, value):
        raise AttributeError("RepoAccess is immutable")

    def __delattr__(self, name):
        raise AttributeError("RepoAccess is immutable")

    def __copy__(self):
        raise TypeError("RepoAccess cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("RepoAccess cannot be copied")

    def __reduce_ex__(self, protocol):
        raise TypeError("RepoAccess cannot be pickled")

    def __repr__(self) -> str:
        return f"<RepoAccess {self.kind} repo={self.github_repo_id}>"

    def assert_issued(self) -> None:
        if getattr(self, "_seal", None) is not _ISSUER:
            raise TypeError("not a RepoAccess issued by authorize_repository()/system_access()")


def _validate_github_id(github_repo_id) -> int:
    if isinstance(github_repo_id, bool) or not isinstance(github_repo_id, int):
        raise InvalidArgument("repository id must be an integer.")
    if not (_BIGINT[0] <= github_repo_id <= _BIGINT[1]):
        raise InvalidArgument("repository id is out of range.")
    return github_repo_id


def authorize_repository(db: Session, user_id: uuid.UUID, github_repo_id: int, *, now: datetime | None = None) -> RepoAccess:
    """
    The user may read this repository only if a `user_repositories` row links them to it, the link is not revoked, it was last
    verified no longer than AUTH_MAX_STALE ago, and the repository's access is not REVOKED. Unknown, not-yours, revoked and
    too-stale all give the same `NotFound`, so existence is not revealed. This is a database-only check (no network): renewing a
    link older than AUTH_TTL is `app.authz.freshness.ensure_fresh`'s job, done before the request's read transaction starts.
    `now` is injectable for tests.
    """
    if not isinstance(user_id, uuid.UUID):
        raise InvalidArgument("user id must be a UUID.")
    gid = _validate_github_id(github_repo_id)

    row = db.execute(
        select(Repository, UserRepository.role)
        .join(UserRepository, UserRepository.repo_id == Repository.repo_id)
        .where(Repository.github_repo_id == gid, UserRepository.user_id == user_id, UserRepository.revoked_at.is_(None),
               UserRepository.verified_at > (now or freshness.utcnow()) - freshness.max_stale(),
               Repository.access_state == "ACTIVE")
    ).first()
    if row is None:
        raise NotFound("Repository not found.")
    repo, role = row
    return RepoAccess(_issuer=_ISSUER, user_id=user_id, repo_id=repo.repo_id,
                      github_repo_id=repo.github_repo_id, full_name=repo.full_name,
                      role=role, kind="USER")


def system_access(db: Session, repo_id: uuid.UUID, *, reason: str) -> RepoAccess:
    """
    Access for trusted server-side work that acts for no particular user (a review job, a worker).
    Never call this from a request handler: routes must use `authorize_repository`. Every issue is logged.
    """
    if not isinstance(repo_id, uuid.UUID):
        raise InvalidArgument("repository id must be a UUID.")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
        raise InvalidArgument("a short reason is required for system access.")
    repo = db.get(Repository, repo_id)
    if repo is None:
        raise NotFound("Repository not found.")
    logger.info("retrieval system access: repo=%s reason=%s", repo.github_repo_id, reason.strip())
    return RepoAccess(_issuer=_ISSUER, user_id=None, repo_id=repo.repo_id,
                      github_repo_id=repo.github_repo_id, full_name=repo.full_name,
                      role="SYSTEM", kind="SYSTEM")
