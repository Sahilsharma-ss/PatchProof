import pytest
from sqlalchemy.orm import Session

from tests.integration.retrieval.helpers import add_main_snapshot, add_repo, add_user, delete_users, link


@pytest.fixture()
def world(db, engine):
    """Two users, each with their own repository; alice's repository has a READY MAIN snapshot."""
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
