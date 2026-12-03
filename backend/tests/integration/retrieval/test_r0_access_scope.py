"""R0 integration tests: authorization, sealed objects, scope resolution, read-only transactions."""
import copy
import logging
import pickle
import uuid

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, InternalError, OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.retrieval import (InvalidArgument, NotFound, RepoAccess, RetrievalService, SnapshotNotReady,
                           SnapshotScope, authorize_repository, begin_read_transaction, read_transaction,
                           resolve_scope, system_access)
from app.retrieval.scope import layer_files
from database.models.file import File
from database.models.user import User
from tests.integration.retrieval.helpers import (SHA_B, add_file, add_main_snapshot, add_pr_snapshot, add_repo,
                                                 add_user, link)


# ------------------------------------------------------------------ authorization

def test_owner_gets_access(db, world):
    a = authorize_repository(db, world.alice, world.repo_a.github_repo_id)
    assert (a.repo_id, a.github_repo_id, a.role, a.kind) == (world.repo_a.repo_id, world.repo_a.github_repo_id, "OWNER", "USER")
    assert a.user_id == world.alice and a.full_name == world.repo_a.full_name


def test_another_user_cannot_see_the_repository(db, world):
    with pytest.raises(NotFound):
        authorize_repository(db, world.bob, world.repo_a.github_repo_id)
    with pytest.raises(NotFound):
        authorize_repository(db, world.alice, world.repo_b.github_repo_id)


def test_unknown_and_unlinked_repositories_look_identical(db, world):
    errors = []
    for gid in (world.repo_b.github_repo_id, 987654321012):               # exists but not hers / unknown
        with pytest.raises(NotFound) as exc:
            authorize_repository(db, world.alice, gid)
        errors.append(exc.value.to_dict())
    assert errors[0] == errors[1]


@pytest.mark.parametrize("bad", ["12", 1.5, True, None, 2 ** 70, -(2 ** 70), [1]])
def test_invalid_repository_ids_are_rejected_not_crashed(db, world, bad):
    with pytest.raises(InvalidArgument):
        authorize_repository(db, world.alice, bad)


@pytest.mark.parametrize("bad", ["not-a-uuid", None, 5])
def test_invalid_user_ids_are_rejected(db, world, bad):
    with pytest.raises(InvalidArgument):
        authorize_repository(db, bad, world.repo_a.github_repo_id)


def test_negative_and_zero_ids_are_just_unknown(db, world):
    for gid in (0, -1):
        with pytest.raises(NotFound):
            authorize_repository(db, world.alice, gid)


def test_system_access_requires_a_reason_and_a_real_repository(db, world, caplog):
    with caplog.at_level(logging.INFO, logger="app.retrieval.access"):
        a = system_access(db, world.repo_a.repo_id, reason="review job 42")
    assert (a.kind, a.role, a.user_id) == ("SYSTEM", "SYSTEM", None)
    assert any("review job 42" in r.message for r in caplog.records)
    for bad in ("", "   ", None, "x" * 300):
        with pytest.raises(InvalidArgument):
            system_access(db, world.repo_a.repo_id, reason=bad)
    with pytest.raises(NotFound):
        system_access(db, uuid.uuid4(), reason="x")
    with pytest.raises(InvalidArgument):
        system_access(db, "not-a-uuid", reason="x")


def test_routes_never_import_system_access():
    import pathlib
    routes = pathlib.Path(__file__).resolve().parents[3] / "app" / "routes"
    for f in routes.glob("*.py"):
        assert "system_access" not in f.read_text(), f"{f.name} must not use system_access"


# ----------------------------------------------------------------------- sealing

def test_issued_access_is_inert(db, world):
    a = authorize_repository(db, world.alice, world.repo_a.github_repo_id)
    with pytest.raises(AttributeError):
        a.repo_id = world.repo_b.repo_id                                  # cannot be repointed
    for fn in (copy.copy, copy.deepcopy, pickle.dumps):
        with pytest.raises(TypeError):
            fn(a)
    with pytest.raises(TypeError):
        RepoAccess(_issuer=object(), user_id=world.alice, repo_id=world.repo_b.repo_id,
                   github_repo_id=1, full_name="x", role="OWNER", kind="USER")


def test_service_rejects_forged_objects(db, world):
    forged = object.__new__(RepoAccess)
    with pytest.raises(TypeError):
        RetrievalService(db, forged)
    a = authorize_repository(db, world.alice, world.repo_a.github_repo_id)
    with pytest.raises(TypeError):
        RetrievalService(db, a, scope=object.__new__(SnapshotScope))


def test_scope_is_bound_to_the_exact_access_it_was_issued_for(db, world):
    first = authorize_repository(db, world.alice, world.repo_a.github_repo_id)
    second = authorize_repository(db, world.alice, world.repo_a.github_repo_id)   # same user, new object
    scope = resolve_scope(db, first)
    RetrievalService(db, first, scope)                                    # fine
    with pytest.raises(PermissionError):
        RetrievalService(db, second, scope)


def test_scope_issued_for_one_repository_cannot_serve_another(db, world):
    snap_b = add_main_snapshot(db, world.repo_b)
    db.commit()
    a = authorize_repository(db, world.alice, world.repo_a.github_repo_id)
    b = authorize_repository(db, world.bob, world.repo_b.github_repo_id)
    scope_a = resolve_scope(db, a)
    with pytest.raises(PermissionError):
        RetrievalService(db, b, scope_a)
    assert resolve_scope(db, b).snapshot_id == snap_b.snapshot_id != scope_a.snapshot_id


def test_scope_is_immutable(db, world):
    scope = resolve_scope(db, authorize_repository(db, world.alice, world.repo_a.github_repo_id))
    with pytest.raises(AttributeError):
        scope.snapshot_id = uuid.uuid4()
    with pytest.raises(TypeError):
        copy.copy(scope)


# ------------------------------------------------------------------------- scope

def test_ready_main_snapshot_resolves(db, world):
    a = authorize_repository(db, world.alice, world.repo_a.github_repo_id)
    s = resolve_scope(db, a)
    assert (s.kind, s.status, s.commit_sha, s.branch_name) == ("MAIN", "READY", world.snap_a.commit_sha, "main")
    assert s.repo_id == world.repo_a.repo_id and s.snapshot_id == world.snap_a.snapshot_id
    assert s.base_snapshot_id is None and s.head_sha is None and s.pr_number is None
    assert resolve_scope(db, a, "MAIN").snapshot_id == s.snapshot_id and resolve_scope(db, a, None)


def test_repository_without_a_snapshot_is_not_ready(db, world):
    repo = add_repo(db, "empty")
    link(db, world.alice, repo)
    db.commit()
    a = authorize_repository(db, world.alice, repo.github_repo_id)
    with pytest.raises(SnapshotNotReady) as exc:
        resolve_scope(db, a)
    assert exc.value.to_dict()["state"] == "NOT_STARTED" and exc.value.http_status == 409


@pytest.mark.parametrize("state", ["BUILDING", "FAILED"])
def test_unpublished_snapshots_are_not_served(db, world, state):
    repo = add_repo(db, state.lower())
    link(db, world.alice, repo)
    add_main_snapshot(db, repo, status=state, commit="0" * 40)            # placeholder commit while building
    db.commit()
    a = authorize_repository(db, world.alice, repo.github_repo_id)
    with pytest.raises(SnapshotNotReady) as exc:
        resolve_scope(db, a)
    assert exc.value.to_dict()["state"] == state


@pytest.mark.parametrize("which", ["pr-1", "pr:7", "latest", "", "MAIN2", 5, ["main"]])
def test_only_main_is_supported_for_now(db, world, which):
    a = authorize_repository(db, world.alice, world.repo_a.github_repo_id)
    with pytest.raises(InvalidArgument):
        resolve_scope(db, a, which)


def test_a_snapshot_id_from_another_repository_is_not_accepted(db, world):
    snap_b = add_main_snapshot(db, world.repo_b)
    db.commit()
    a = authorize_repository(db, world.alice, world.repo_a.github_repo_id)
    with pytest.raises(InvalidArgument):
        resolve_scope(db, a, str(snap_b.snapshot_id))


def test_layer_files_returns_only_this_snapshots_files(db, world):
    snap_b = add_main_snapshot(db, world.repo_b, commit=SHA_B)
    add_file(db, world.snap_a, "src/same.py")
    add_file(db, world.snap_a, "only_a.py")
    add_file(db, snap_b, "src/same.py")                                   # same path, other repository
    db.commit()
    a = authorize_repository(db, world.alice, world.repo_a.github_repo_id)
    scope = resolve_scope(db, a)
    paths = sorted(db.scalars(layer_files(scope).with_only_columns(File.file_path)))
    assert paths == ["only_a.py", "src/same.py"]
    ids = set(db.scalars(layer_files(scope).with_only_columns(File.repo_id)))
    assert ids == {world.repo_a.repo_id}


def test_layer_files_excludes_other_snapshots_of_the_same_repository(db, world):
    pr = add_pr_snapshot(db, world.repo_a, world.snap_a)
    add_file(db, world.snap_a, "main_only.py")
    add_file(db, pr, "pr_only.py")
    add_file(db, pr, "main_only.py")                                      # the PR's replacement of a MAIN file
    db.commit()
    scope = resolve_scope(db, authorize_repository(db, world.alice, world.repo_a.github_repo_id))
    rows = db.execute(layer_files(scope).with_only_columns(File.file_path, File.snapshot_id)).all()
    assert sorted(rows) == [("main_only.py", world.snap_a.snapshot_id)]


# ------------------------------------------------------------------ service shell

def test_service_resolves_scope_lazily_and_reports_the_snapshot(db, world):
    a = authorize_repository(db, world.alice, world.repo_a.github_repo_id)
    svc = RetrievalService(db, a)
    ref = svc.snapshot_ref()
    assert (ref.kind, ref.status, ref.commit_sha, ref.branch_name) == ("MAIN", "READY", world.snap_a.commit_sha, "main")
    assert svc.scope is svc.scope


def test_service_surfaces_not_ready(db, world):
    repo = add_repo(db, "later")
    link(db, world.alice, repo)
    db.commit()
    svc = RetrievalService(db, authorize_repository(db, world.alice, repo.github_repo_id))
    with pytest.raises(SnapshotNotReady):
        svc.snapshot_ref()


# ------------------------------------------------------------------ transactions

def test_read_transaction_characteristics(db, world):
    db.execute(select(1))                                                 # a transaction is already open
    begin_read_transaction(db)
    assert db.scalar(text("SHOW transaction_isolation")) == "repeatable read"
    assert db.scalar(text("SHOW transaction_read_only")) == "on"
    assert db.scalar(text("SHOW statement_timeout")) == "5s"
    db.rollback()


def test_writes_fail_inside_a_read_transaction(db, world):
    begin_read_transaction(db)
    with pytest.raises((InternalError, ProgrammingError, DBAPIError)):
        db.execute(text("UPDATE repositories SET description = 'x'"))
    db.rollback()
    with pytest.raises(Exception):
        with read_transaction(db):
            db.add(User(github_id=1, github_username="nope"))
            db.flush()
    db.rollback()


def test_statement_timeout_is_enforced(db, world):
    begin_read_transaction(db, statement_timeout_ms=100)
    with pytest.raises((OperationalError, DBAPIError)):
        db.execute(text("SELECT pg_sleep(2)"))
    db.rollback()


def test_a_response_sees_one_consistent_state_even_if_a_scan_commits(db, world, engine):
    add_file(db, world.snap_a, "one.py")
    db.commit()
    count = lambda: db.scalar(select(func.count()).select_from(File).where(File.repo_id == world.repo_a.repo_id))

    begin_read_transaction(db)
    assert count() == 1

    writer = Session(engine)                                              # another connection: a scan committing
    writer.add(File(repo_id=world.repo_a.repo_id, snapshot_id=world.snap_a.snapshot_id,
                    file_path="two.py", file_name="two.py", language="python"))
    writer.commit()
    writer.close()

    assert count() == 1                                                   # same transaction: unchanged
    db.rollback()
    begin_read_transaction(db)
    assert count() == 2                                                   # next request sees it
    db.rollback()


def test_read_transaction_context_manager_ends_with_a_rollback(db, world):
    with read_transaction(db):
        assert db.scalar(text("SHOW transaction_read_only")) == "on"
    assert db.scalar(text("SHOW transaction_read_only")) == "off"
