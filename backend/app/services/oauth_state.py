"""
OAuth `state` values for the GitHub login redirect: bounded, expiring and single-use.

The state is a CSRF token. It is stored server side with an expiry, and the callback must present both the value and the
browser cookie that was set with it. `consume` removes the value atomically, so a replayed callback is refused even
within the validity window.

Memory is bounded by `max_entries`: expired entries are purged first, then the oldest are evicted. The trade-off is that
a flood of login requests can evict a pending legitimate state (that user retries the login); it cannot grow memory.

Limit: the store is per process. With several server processes the callback must reach the process that issued the
state, or the store must move to the database. The deployment design (docs/22) covers this.
"""
from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable


class OAuthStateStore:
    def __init__(self, ttl_seconds: float = 600.0, max_entries: int = 10_000,
                 clock: Callable[[], float] = time.monotonic):
        if ttl_seconds <= 0 or max_entries < 1:
            raise ValueError("ttl_seconds must be positive and max_entries at least 1")
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._clock = clock
        self._entries: OrderedDict[str, float] = OrderedDict()   # state -> expiry, oldest first
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        # Entries are in issue order and share one TTL, so expired ones are always at the front.
        while self._entries:
            state, expires = next(iter(self._entries.items()))
            if expires > now:
                break
            del self._entries[state]

    def issue(self) -> str:
        state = secrets.token_urlsafe(32)
        with self._lock:
            now = self._clock()
            self._purge(now)
            while len(self._entries) >= self.max_entries:
                self._entries.popitem(last=False)
            self._entries[state] = now + self.ttl_seconds
        return state

    def consume(self, state: str) -> bool:
        """True exactly once for a state that was issued here and has not expired."""
        with self._lock:
            expires = self._entries.pop(state, None)
            return expires is not None and expires > self._clock()

    def __len__(self) -> int:
        with self._lock:
            self._purge(self._clock())
            return len(self._entries)
