"""
Read transactions. One retrieval request = one `REPEATABLE READ, READ ONLY` transaction, so every query in a
response sees the same database state even if a scan commits meanwhile, and a bug cannot write.

This covers database rows only. It says nothing about Git, which can change or fail independently
(see git_source).
"""
from __future__ import annotations

from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import limits


def begin_read_transaction(db: Session, statement_timeout_ms: int = limits.STATEMENT_TIMEOUT_MS) -> None:
    """
    Start a fresh transaction with the retrieval characteristics. Must run before any query of the
    request: PostgreSQL does not allow changing the isolation level after the first statement. Any
    transaction already open on the session is ended first.
    """
    db.rollback()
    db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    db.execute(text(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}"))


@contextmanager
def read_transaction(db: Session, statement_timeout_ms: int = limits.STATEMENT_TIMEOUT_MS):
    """For callers outside HTTP (agents, jobs): `with read_transaction(db): service.something()`."""
    begin_read_transaction(db, statement_timeout_ms)
    try:
        yield db
    finally:
        db.rollback()
