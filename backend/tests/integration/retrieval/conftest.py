import sys
import types

import pytest
from sqlalchemy.orm import Session

# routes/repositories.py imports the GitHub App module, which needs real credentials; tests only need it to exist.
if "app.services.github_app" not in sys.modules:
    _stub = types.ModuleType("app.services.github_app")

    async def _unused(*a, **k):
        raise AssertionError("GitHub must not be called in tests")

    _stub.get_user_installation_repositories = _unused
    _stub.create_installation_token = _unused
    sys.modules["app.services.github_app"] = _stub

from tests.integration.conftest import TEST_URL  # noqa: E402
from tests.integration.retrieval.helpers import (ALPHA_TREE, BETA_TREE, add_main_snapshot, add_repo,  # noqa: E402
                                                 add_user, delete_users, ingest_repo, link)


@pytest.fixture(autouse=True)
def _app_engine_is_the_test_database():
    import database.connection as conn
    assert conn.DATABASE_URL == TEST_URL, "app engine is not using DATABASE_URL_TEST"


@pytest.fixture()
def workspace_root(monkeypatch, tmp_path):
    root = tmp_path / "workspaces"
    monkeypatch.setenv("WORKSPACE_ROOT", str(root))
    return root


@pytest.fixture()
def world(db, engine):
    """Two users, each with their own repository; alice's repository has a READY MAIN snapshot (no files)."""
    made_users = []

    class World:
        pass

    w = World()
    w.alice = add_user(db, "alice")
    w.bob = add_user(db, "bob")
    made_users += [w.alice, w.bob]
    w.repo_a = add_repo(db, "alpha")
    w.repo_b = add_repo(db, "beta")
    link(db, w.alice, w.repo_a, "OWNER")
    link(db, w.bob, w.repo_b)
    w.snap_a = add_main_snapshot(db, w.repo_a)
    db.commit()
    yield w
    db.rollback()
    cleanup = Session(engine)
    delete_users(cleanup, made_users)       # repositories are removed by the parent `db` fixture
    cleanup.close()


@pytest.fixture()
def real(db, engine, workspace_root, tmp_path):
    """alice owns ALPHA (real ingestion), bob owns BETA; both scanned by the real pipeline."""
    made_users = []

    class Real:
        pass

    r = Real()
    r.alice = add_user(db, "alice")
    r.bob = add_user(db, "bob")
    made_users += [r.alice, r.bob]
    db.commit()
    r.alpha = ingest_repo(db, tmp_path, r.alice, ALPHA_TREE, "alpha")
    r.beta = ingest_repo(db, tmp_path, r.bob, BETA_TREE, "beta")
    yield r
    db.rollback()
    cleanup = Session(engine)
    delete_users(cleanup, made_users)
    cleanup.close()


@pytest.fixture()
def client(real):
    """HTTP clients: alice and bob (logged in with real DB sessions) and an anonymous one."""
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services import session_store
    from database.connection import SessionLocal
    from database.models.user import User

    def login(user_id):
        with SessionLocal() as s:
            token = session_store.create_session(s, s.get(User, user_id))
            s.commit()
        c = TestClient(app)
        c.cookies.set("patchproof_session", token)
        return c

    return type("C", (), {"alice": login(real.alice), "bob": login(real.bob), "anon": TestClient(app)})


@pytest.fixture()
def no_java_resolver(monkeypatch):
    """Every extractor language now has a resolver; tests of the PENDING state ingest a language that has none."""
    from app.resolution import registry
    monkeypatch.delitem(registry.RESOLVER_CLASSES, "java")
