from datetime import datetime, timedelta, timezone

from auth.config import SESSION_TTL_SECONDS

def expires_at(now=None):
    now = now or datetime.now(timezone.utc)
    return now + timedelta(seconds=SESSION_TTL_SECONDS)
