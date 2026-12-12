"""
Pinned, read-only access to one pull request layer for the whole duration of a review.

    pinned = PinnedPr.pin(access, pr_number)                  # records head sha + base generation once
    with pinned.read() as view:                               # one short REPEATABLE READ, READ ONLY transaction
        view.pr.list_changed_symbols()                        # PullRequestRetrieval, constructed WITH the pins
        view.base.get_symbol_source(base_symbol_id)           # MAIN = the pinned base (see below)

Why this is consistent without changing the retrieval layer: inside each `read()`, `PullRequestRetrieval` is constructed first,
with `head_sha` and `base_generation` pinned. Its scope check proves, in this transaction's snapshot, that the layer is READY,
at the pinned head, and that MAIN's current generation IS the pinned base generation. The MAIN service is then created in the
same transaction (and checked to be the layer's base snapshot), so every base read sees exactly the pinned base. If anything
moved (a push, a merge into MAIN, a rebuild), the construction raises and `read()` raises StaleSnapshot: a review never mixes
two versions.

One transaction per `read()`, never one for a whole review: LLM turns take seconds to minutes and the database ends sessions
left idle in a transaction (DB_IDLE_IN_TRANSACTION_TIMEOUT_MS).

Each retrieval call runs inside a SAVEPOINT. A statement that hits the timeout would otherwise abort the whole transaction
(every later read in it would fail); with the savepoint only that call fails, as a RetrievalError with code QUERY_TIMEOUT,
which the context builder records on the symbol it was reading and moves on.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator, Optional

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.agents.core.errors import StaleSnapshot
from app.retrieval import RepoAccess, RetrievalService, read_transaction, resolve_scope
from app.retrieval.errors import PinMismatch, RetrievalError, SnapshotNotReady, StaleOverlay
from app.retrieval.pr_service import PullRequestRetrieval

DEFAULT_STATEMENT_TIMEOUT_MS = 15_000         # the API's 5 s is tuned for interactive requests; context reads are batch work


class QueryTimeout(RetrievalError):
    code = "QUERY_TIMEOUT"
    http_status = 504


@dataclass(frozen=True)
class Pins:
    pr_number: int
    head_sha: str
    base_commit_sha: Optional[str]
    base_generation: int

    def as_dict(self) -> dict:
        return {"pr_number": self.pr_number, "head_sha": self.head_sha, "base_commit_sha": self.base_commit_sha,
                "base_generation": self.base_generation}


def _quiet_rollback(sp) -> None:
    try:
        sp.rollback()
    except Exception:                                # noqa: BLE001 - the original error is the one that matters
        pass


def _is_statement_timeout(exc: OperationalError) -> bool:
    orig = getattr(exc, "orig", None)
    return getattr(orig, "sqlstate", None) == "57014" or "statement timeout" in str(exc).lower()


class _Savepointed:
    """Proxy: every method call of the wrapped retrieval object runs in a savepoint; a statement timeout becomes QueryTimeout."""

    def __init__(self, db: Session, target):
        self._db, self._t = db, target

    def __getattr__(self, name):
        attr = getattr(self._t, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            sp = self._db.begin_nested()
            try:
                out = attr(*args, **kwargs)
            except OperationalError as exc:
                if _is_statement_timeout(exc):
                    sp.rollback()
                    raise QueryTimeout(f"{name} exceeded the statement timeout.") from exc
                _quiet_rollback(sp)                  # the connection itself failed: the rollback may fail too
                raise
            except Exception:
                _quiet_rollback(sp)
                raise
            sp.commit()
            return out
        return call


@dataclass
class PinnedView:
    pr: PullRequestRetrieval                  # (proxied) layer view, pinned
    base: RetrievalService                    # (proxied) MAIN = the pinned base
    db: Session


SessionFactory = Callable[[], Session]


def _default_sf() -> SessionFactory:
    from database.connection import SessionLocal
    return SessionLocal


class PinnedPr:
    def __init__(self, access: RepoAccess, pins: Pins, *, session_factory: SessionFactory | None = None,
                 statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS):
        access.assert_issued()
        self.access, self.pins = access, pins
        self._sf = session_factory or _default_sf()
        self._timeout = statement_timeout_ms

    @property
    def repo_id(self):
        return self.access.repo_id

    @classmethod
    def pin(cls, access: RepoAccess, pr_number: int, *, session_factory: SessionFactory | None = None,
            statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS) -> "PinnedPr":
        """Read the layer's current head and base generation and fix them for the review. Raises StaleSnapshot if not servable."""
        sf = session_factory or _default_sf()
        with sf() as db:
            with read_transaction(db, statement_timeout_ms):
                try:
                    ref = PullRequestRetrieval(db, access, pr_number).snapshot_ref()
                except (StaleOverlay, SnapshotNotReady) as e:
                    raise StaleSnapshot(f"Pull request #{pr_number} has no servable layer ({e.code}).", retrieval_code=e.code)
        return cls(access, Pins(pr_number, ref.head_sha, ref.base_commit_sha, ref.base_generation), session_factory=sf,
                   statement_timeout_ms=statement_timeout_ms)

    @contextmanager
    def read(self) -> Iterator[PinnedView]:
        with self._sf() as db:
            with read_transaction(db, self._timeout):
                try:
                    pr = PullRequestRetrieval(db, self.access, self.pins.pr_number, head_sha=self.pins.head_sha,
                                              base_generation=self.pins.base_generation)
                    main = resolve_scope(db, self.access)
                except (StaleOverlay, PinMismatch, SnapshotNotReady) as e:
                    raise StaleSnapshot(f"Pull request #{self.pins.pr_number} changed after the review pinned it ({e.code}).",
                                        retrieval_code=e.code, **self.pins.as_dict())
                if main.snapshot_id != pr.scope.base_snapshot_id:              # cannot happen after the scope check; kept explicit
                    raise StaleSnapshot("MAIN is not the pull request layer's base snapshot.", **self.pins.as_dict())
                base = RetrievalService(db, self.access, main)
                yield PinnedView(pr=_Savepointed(db, pr), base=_Savepointed(db, base), db=db)
