"""Request-time glue for authorization freshness: the verifier in use, and the call routes make before opening a read transaction."""
from __future__ import annotations

import threading
import time
from typing import Optional

from sqlalchemy.orm import Session

from . import freshness

_verifier: Optional[freshness.Verifier] = None
_lock = threading.Lock()
_backoff: dict[tuple, float] = {}                    # (user, repo) -> monotonic time of the last inconclusive check
BACKOFF_SECONDS = 60.0                               # during a GitHub outage, retry a link at most once a minute (MAX_STALE still bounds it)
_BACKOFF_CAP = 10_000


def set_verifier(verifier: Optional[freshness.Verifier]) -> None:
    """Tests (and alternative deployments) replace the GitHub verifier; None restores the default."""
    global _verifier
    with _lock:
        _verifier = verifier
        _backoff.clear()


def get_verifier() -> freshness.Verifier:
    global _verifier
    with _lock:
        if _verifier is None:
            from .github_verifier import GitHubVerifier
            _verifier = GitHubVerifier()
        return _verifier


def refresh_link(db: Session, user_id, github_repo_id: int) -> str:
    """Re-verify the user's link to the repository when it is older than AUTH_TTL (commits). Call BEFORE the read transaction."""
    key = (user_id, github_repo_id)
    now = time.monotonic()
    with _lock:
        last = _backoff.get(key)
    if last is not None and now - last < BACKOFF_SECONDS:
        db.rollback()
        return "BACKOFF"
    result = freshness.ensure_fresh(db, user_id, github_repo_id, get_verifier())
    with _lock:
        if result == "KEPT_STALE":
            if len(_backoff) >= _BACKOFF_CAP:
                _backoff.clear()
            _backoff[key] = now
        else:
            _backoff.pop(key, None)
    return result
