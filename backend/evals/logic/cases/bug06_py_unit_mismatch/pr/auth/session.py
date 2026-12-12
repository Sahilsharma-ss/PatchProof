from datetime import datetime, timedelta, timezone

from auth.config import SESSION_TTL_SECONDS

def expires_at(now=None, ttl=SESSION_TTL_SECONDS):
    now = now or datetime.now(timezone.utc)
    return now + timedelta(minutes=ttl)


def is_expired(created, now=None):
    return (now or datetime.now(timezone.utc)) >= expires_at(created)
