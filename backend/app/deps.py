"""FastAPI dependencies shared by the routes."""
from __future__ import annotations

from typing import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.services.session_store import get_user_for_token
from database.connection import SessionLocal
from database.models.user import User

SESSION_COOKIE = "patchproof_session"


def get_db() -> Iterator[Session]:
    with SessionLocal() as db:
        yield db


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """The logged-in user, or HTTP 401."""
    user = get_user_for_token(db, request.cookies.get(SESSION_COOKIE))
    db.commit()                      # persists the throttled last_seen_at touch
    if user is None:
        raise HTTPException(status_code=401, detail="Please login with GitHub first.")
    return user
