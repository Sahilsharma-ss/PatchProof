"""
Database-backed login sessions (replaces the in-memory dict in routes/auth.py).

Only a SHA-256 hash of the cookie token is stored, so a copy of the table cannot
be used to log in. The GitHub user access token is deliberately NOT stored: the
app never uses it after login (repository access goes through the GitHub App).
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from database.models.user import User, UserSession

SESSION_TTL = timedelta(days=1)
# `last_seen_at` is refreshed at most this often, so reads stay read-only.
TOUCH_EVERY = timedelta(minutes=5)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def upsert_user(db: Session, *, github_id: int, login: str,
                avatar_url: str | None = None, email: str | None = None) -> User:
    """Create the user on first login, refresh their profile on later ones."""
    values = dict(github_id=github_id, github_username=login, avatar_url=avatar_url,
                  last_login_at=func.now())
    if email:
        values["email"] = email
    update_cols = {k: v for k, v in values.items() if k != "github_id"}
    update_cols["updated_at"] = func.now()
    stmt = (
        pg_insert(User).values(**values)
        .on_conflict_do_update(constraint="users_github_id_key", set_=update_cols)
        .returning(User.user_id)
    )
    user_id = db.execute(stmt).scalar_one()
    db.flush()
    user = db.get(User, user_id)
    db.refresh(user)
    return user


def create_session(db: Session, user: User, ttl: timedelta = SESSION_TTL) -> str:
    """Returns the raw token for the cookie; only its hash is stored."""
    token = secrets.token_urlsafe(32)
    db.add(UserSession(token_hash=hash_token(token), user_id=user.user_id,
                       expires_at=datetime.now(timezone.utc) + ttl))
    db.flush()
    return token


def get_user_for_token(db: Session, token: str | None) -> User | None:
    """The logged-in user, or None for a missing, unknown or expired token."""
    if not token:
        return None
    row = db.execute(
        select(UserSession, User)
        .join(User, User.user_id == UserSession.user_id)
        .where(UserSession.token_hash == hash_token(token),
               UserSession.expires_at > func.now())
    ).first()
    if row is None:
        return None
    session, user = row
    now = datetime.now(timezone.utc)
    if session.last_seen_at is None or now - session.last_seen_at > TOUCH_EVERY:
        db.execute(update(UserSession)
                   .where(UserSession.session_id == session.session_id)
                   .values(last_seen_at=now))
    return user


def delete_session(db: Session, token: str | None) -> None:
    if token:
        db.execute(delete(UserSession).where(UserSession.token_hash == hash_token(token)))


def purge_expired(db: Session) -> int:
    return db.execute(delete(UserSession).where(UserSession.expires_at <= func.now())).rowcount
