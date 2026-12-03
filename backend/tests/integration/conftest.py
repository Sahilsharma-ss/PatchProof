"""
Integration tests need a real PostgreSQL (15+) that already has the schema:

    export DATABASE_URL_TEST=postgresql+psycopg://postgres@localhost:5432/patchproof_test
    export DB_SSLMODE=disable          # not needed for Supabase
    DATABASE_URL=$DATABASE_URL_TEST alembic upgrade head
    pytest tests/integration

They are skipped when DATABASE_URL_TEST is not set. Never point this at a
database you care about: tests create and delete their own repositories only,
but they do write.
"""
from __future__ import annotations

import itertools
import os
import textwrap
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session

TEST_URL = os.getenv("DATABASE_URL_TEST")

# The application engine (database.connection) reads DATABASE_URL at import time.
if TEST_URL:
    os.environ["DATABASE_URL"] = TEST_URL

_counter = itertools.count(int(uuid.uuid4().int % 10**9) * 1000)


@pytest.fixture(scope="session")
def engine():
    if not TEST_URL:
        pytest.skip("DATABASE_URL_TEST is not set")
    eng = create_engine(
        TEST_URL, future=True,
        connect_args={"sslmode": os.getenv("DB_SSLMODE", "require")},
    )
    yield eng
    eng.dispose()


@pytest.fixture()
def db(engine):
    from database.models.repository import Repository

    session = Session(engine)
    created: list[uuid.UUID] = []
    session.info["created_repos"] = created
    yield session
    session.rollback()
    if created:
        session.execute(delete(Repository).where(Repository.repo_id.in_(created)))
        session.commit()
    session.close()


@pytest.fixture()
def make_repo(db):
    from database.models.repository import Repository

    def _make(name: str = "demo") -> uuid.UUID:
        n = next(_counter)
        repo = Repository(github_repo_id=n, repo_name=name, full_name=f"test/{name}-{n}",
                          clone_url=f"https://example.invalid/{name}-{n}.git")
        db.add(repo)
        db.flush()
        db.info["created_repos"].append(repo.repo_id)
        return repo.repo_id

    return _make


@pytest.fixture()
def write_tree(tmp_path):
    """write_tree({"pkg/a.py": "code"}, root=None) -> Path of the written tree."""

    def _write(files: dict[str, str], root: Path | None = None) -> Path:
        base = root or tmp_path / f"tree-{uuid.uuid4().hex[:8]}"
        for rel, code in files.items():
            target = base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(textwrap.dedent(code))
        return base

    return _write


SAMPLE_TREE = {
    "pricing.py": """
        def apply_discount(price, pct):
            return price * (1 - pct / 100)

        class Cart:
            def total(self, items):
                return sum(items)
    """,
    "checkout.py": """
        from pricing import apply_discount

        def checkout(price):
            return apply_discount(price, 10)
    """,
    "tests/test_pricing.py": """
        from pricing import apply_discount

        def test_discount():
            assert apply_discount(100, 10) == 90
    """,
}
