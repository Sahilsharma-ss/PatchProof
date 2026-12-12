"""
Step 1: GitHub -> workspace -> database -> scan -> status.

GitHub itself is never contacted: the "remote" is a local git repository and
the GitHub App calls are replaced by fakes. Needs DATABASE_URL_TEST (see conftest).
"""
from __future__ import annotations

import subprocess
import sys
import textwrap
import threading
import types
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, text

from tests.integration.conftest import SAMPLE_TREE, TEST_URL

pytestmark = pytest.mark.skipif(not TEST_URL, reason="DATABASE_URL_TEST is not set")

# routes/repositories.py imports the GitHub App module, which needs real
# credentials at import time. Tests only need the module to exist.
if "app.services.github_app" not in sys.modules:
    _stub = types.ModuleType("app.services.github_app")

    async def _unused(*a, **k):
        raise AssertionError("GitHub must not be called in tests")

    _stub.get_user_installation_repositories = _unused
    _stub.create_installation_token = _unused
    sys.modules["app.services.github_app"] = _stub

from app.services import git_workspace, ingest, repo_registry, session_store  # noqa: E402
from database.connection import SessionLocal  # noqa: E402
from database.models.file import File  # noqa: E402
from database.models.repository import Repository  # noqa: E402
from database.models.snapshot import Scan, Snapshot  # noqa: E402
from database.models.symbol import Symbol  # noqa: E402
from database.models.user import User, UserSession  # noqa: E402
from database.models.user_repository import UserRepository  # noqa: E402


@pytest.fixture(autouse=True)
def _never_touch_real_database():
    """The app's own engine must point at the test database, or nothing runs."""
    import database.connection as conn
    assert conn.DATABASE_URL == TEST_URL, "app engine is not using DATABASE_URL_TEST"


# ----------------------------------------------------------------- helpers

def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=cwd, check=True, capture_output=True, text=True)
    return r.stdout.strip()


def commit_all(path: Path, message: str = "c") -> str:
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", message)
    return git(path, "rev-parse", "HEAD")


def write(path: Path, files: dict[str, str]) -> None:
    for rel, code in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(textwrap.dedent(code))


@pytest.fixture()
def source_repo(tmp_path):
    """A local git repository standing in for the GitHub remote."""
    path = tmp_path / "source"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    write(path, SAMPLE_TREE)
    commit_all(path, "initial")
    return path


@pytest.fixture()
def cleanup():
    """Rows created through the app (not through the `db` fixture) are removed afterwards."""
    box = {"github_ids": [], "user_ids": []}
    yield box
    with SessionLocal() as s:
        if box["github_ids"]:
            s.execute(delete(Repository).where(Repository.github_repo_id.in_(box["github_ids"])))
        if box["user_ids"]:
            s.execute(delete(User).where(User.user_id.in_(box["user_ids"])))
        s.commit()


@pytest.fixture()
def make_user(cleanup):
    def _make(login="octo", github_id=None):
        gid = github_id or int(uuid.uuid4().int % 10**12)
        with SessionLocal() as s:
            user = session_store.upsert_user(s, github_id=gid, login=login, avatar_url="a.png")
            s.commit()
            cleanup["user_ids"].append(user.user_id)
            return user.user_id, gid
    return _make


@pytest.fixture()
def make_ingest_repo(cleanup):
    def _make(clone_url: str, name: str = "demo") -> uuid.UUID:
        gid = int(uuid.uuid4().int % 10**12)
        with SessionLocal() as s:
            repo = Repository(github_repo_id=gid, repo_name=name,
                              full_name=f"test/{name}-{gid}", clone_url=clone_url,
                              default_branch="main")
            s.add(repo)
            s.commit()
            cleanup["github_ids"].append(gid)
            return repo.repo_id
    return _make


def main_snapshot(repo_id):
    with SessionLocal() as s:
        return s.scalar(select(Snapshot).where(Snapshot.repo_id == repo_id, Snapshot.kind == "MAIN"))


def scans(repo_id):
    with SessionLocal() as s:
        return list(s.scalars(select(Scan).where(Scan.repo_id == repo_id).order_by(Scan.started_at)))


def counts(repo_id):
    with SessionLocal() as s:
        snap_id = s.scalar(select(Snapshot.snapshot_id).where(
            Snapshot.repo_id == repo_id, Snapshot.kind == "MAIN"))
        files = s.scalar(select(func.count()).select_from(File).where(
            File.repo_id == repo_id, File.snapshot_id == snap_id))
        syms = s.scalar(select(func.count()).select_from(Symbol).where(Symbol.repo_id == repo_id))
        return files, syms


def status(repo_id):
    with SessionLocal() as s:
        return repo_registry.get_status(s, s.get(Repository, repo_id))


# ---------------------------------------------------------------- sessions

def test_upsert_user_is_idempotent_and_refreshes_profile(cleanup):
    gid = int(uuid.uuid4().int % 10**12)
    with SessionLocal() as s:
        u1 = session_store.upsert_user(s, github_id=gid, login="old", avatar_url="1.png")
        s.commit()
        cleanup["user_ids"].append(u1.user_id)
        u2 = session_store.upsert_user(s, github_id=gid, login="new", avatar_url="2.png")
        s.commit()
        assert u1.user_id == u2.user_id
        assert (u2.github_username, u2.avatar_url) == ("new", "2.png")
        assert s.scalar(select(func.count()).select_from(User).where(User.github_id == gid)) == 1
        assert u2.last_login_at is not None


def test_session_roundtrip_stores_only_a_hash(make_user):
    user_id, _ = make_user()
    with SessionLocal() as s:
        user = s.get(User, user_id)
        token = session_store.create_session(s, user)
        s.commit()
        row = s.scalar(select(UserSession).where(UserSession.user_id == user_id))
        assert row.token_hash != token and len(row.token_hash) == 64
        assert token not in str(s.execute(text("select * from sessions")).all())
        assert session_store.get_user_for_token(s, token).user_id == user_id
        session_store.delete_session(s, token)
        s.commit()
        assert session_store.get_user_for_token(s, token) is None


def test_expired_unknown_and_missing_tokens_are_rejected(make_user):
    user_id, _ = make_user()
    with SessionLocal() as s:
        token = session_store.create_session(s, s.get(User, user_id), ttl=timedelta(seconds=-1))
        s.commit()
        assert session_store.get_user_for_token(s, token) is None
        assert session_store.get_user_for_token(s, "not-a-real-token") is None
        assert session_store.get_user_for_token(s, None) is None
        assert session_store.get_user_for_token(s, "") is None
        assert session_store.purge_expired(s) >= 1


def test_deleting_a_user_removes_their_sessions(make_user):
    user_id, _ = make_user()
    with SessionLocal() as s:
        session_store.create_session(s, s.get(User, user_id))
        s.commit()
        s.execute(delete(User).where(User.user_id == user_id))
        s.commit()
        assert s.scalar(select(func.count()).select_from(UserSession)
                        .where(UserSession.user_id == user_id)) == 0


# ---------------------------------------------------------------- registry

GH = {"id": 0, "name": "demo", "full_name": "octo/demo", "private": True, "description": "d",
      "default_branch": "main", "html_url": "https://github.com/octo/demo", "installation_id": 7}


def test_upsert_repository_is_idempotent_and_refreshes_metadata(cleanup):
    gid = int(uuid.uuid4().int % 10**12)
    cleanup["github_ids"].append(gid)
    with SessionLocal() as s:
        r1 = repo_registry.upsert_repository(s, {**GH, "id": gid})
        s.commit()
        r2 = repo_registry.upsert_repository(s, {**GH, "id": gid, "name": "renamed",
                                                  "full_name": "octo/renamed", "private": False})
        s.commit()
        assert r1.repo_id == r2.repo_id
        assert (r2.repo_name, r2.full_name, r2.visibility) == ("renamed", "octo/renamed", "public")
        assert s.scalar(select(func.count()).select_from(Repository)
                        .where(Repository.github_repo_id == gid)) == 1


def test_link_user_and_access_check(make_user, make_ingest_repo):
    alice, _ = make_user("alice")
    bob, _ = make_user("bob")
    repo_id = make_ingest_repo("x")
    with SessionLocal() as s:
        repo_registry.link_user(s, alice, repo_id)
        repo_registry.link_user(s, alice, repo_id)          # idempotent
        s.commit()
        assert repo_registry.user_can_access(s, alice, repo_id)
        assert not repo_registry.user_can_access(s, bob, repo_id)
        assert s.scalar(select(func.count()).select_from(UserRepository)
                        .where(UserRepository.repo_id == repo_id)) == 1


def test_status_before_anything_ran(make_ingest_repo):
    st = status(make_ingest_repo("x"))
    assert st["state"] == "NOT_STARTED" and st["counts"] is None and st["last_scan"] is None


# ---------------------------------------------------------------- workspace

@pytest.mark.parametrize("bad", ["../x", "a/b/c", "/abs/x", "a/..", "a/../b", "", "a", "a/b c", ".hidden/x"])
def test_repo_path_rejects_unsafe_names(bad, tmp_path):
    with pytest.raises(ValueError):
        git_workspace.repo_path(bad, root=tmp_path)


def test_repo_path_accepts_normal_names(tmp_path):
    p = git_workspace.repo_path("Ashirwad-K.1/City_Match.js", root=tmp_path)
    assert p == (tmp_path / "Ashirwad-K.1" / "City_Match.js").resolve()


def test_sync_clones_then_updates_to_new_commits(source_repo, tmp_path):
    dest = tmp_path / "ws" / "o" / "r"
    sha1, branch = git_workspace.sync_repository(str(source_repo), dest, branch="main")
    assert sha1 == git(source_repo, "rev-parse", "HEAD") and branch == "main"
    assert (dest / "pricing.py").is_file()

    write(source_repo, {"new.py": "x = 1\n"})
    sha2 = commit_all(source_repo, "second")
    got, _ = git_workspace.sync_repository(str(source_repo), dest, branch="main")
    assert got == sha2 != sha1 and (dest / "new.py").is_file()


def test_sync_discards_local_junk(source_repo, tmp_path):
    dest = tmp_path / "ws" / "o" / "r"
    git_workspace.sync_repository(str(source_repo), dest, branch="main")
    (dest / "pricing.py").write_text("tampered")
    (dest / "junk.txt").write_text("junk")
    git_workspace.sync_repository(str(source_repo), dest, branch="main")
    assert "tampered" not in (dest / "pricing.py").read_text() and not (dest / "junk.txt").exists()


def test_symlinks_in_a_repository_are_not_followed(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET\n")
    src = tmp_path / "evil"
    src.mkdir()
    git(src, "init", "-q", "-b", "main")
    (src / "ok.py").write_text("x = 1\n")
    (src / "leak.py").symlink_to(secret)
    commit_all(src)

    dest = tmp_path / "ws" / "o" / "evil"
    git_workspace.sync_repository(str(src), dest, branch="main")
    leak = dest / "leak.py"
    assert not leak.is_symlink()
    assert "TOP SECRET" not in leak.read_text()


def test_checkouts_keep_the_committed_bytes_under_a_global_autocrlf(tmp_path, monkeypatch):
    """Regression (2026-12-12): a repository indexed on a Windows machine (autocrlf=true) stored blob ids of CRLF bytes, so
    every later read from Git was reported as an integrity MISMATCH."""
    import hashlib
    import subprocess
    cfg = tmp_path / "gitconfig"
    cfg.write_text("[core]\n\tautocrlf = true\n")
    src = tmp_path / "src"
    src.mkdir()
    git(src, "init", "-q", "-b", "main")
    (src / "a.py").write_bytes(b"def f():\n    return 1\n")
    commit_all(src)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    blob = lambda b: hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()   # noqa: E731
    committed = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD:a.py"], capture_output=True, text=True).stdout.strip()

    control = tmp_path / "plain"
    subprocess.run(["git", "clone", "-q", str(src), str(control)], check=True)
    assert b"\r\n" in (control / "a.py").read_bytes()               # what a plain clone does under this config

    dest = tmp_path / "ws" / "o" / "r"
    git_workspace.sync_repository(str(src), dest, branch="main")               # first clone
    assert blob((dest / "a.py").read_bytes()) == committed
    (src / "a.py").write_bytes(b"def f():\n    return 2\n")
    commit_all(src)
    git_workspace.sync_repository(str(src), dest, branch="main")               # fetch + reset
    data = (dest / "a.py").read_bytes()
    assert b"\r" not in data and blob(data) == subprocess.run(
        ["git", "-C", str(src), "rev-parse", "HEAD:a.py"], capture_output=True, text=True).stdout.strip()


def test_clone_failure_is_reported_without_leaking_the_token(tmp_path):
    with pytest.raises(git_workspace.GitSyncError) as exc:
        git_workspace.sync_repository(str(tmp_path / "missing"), tmp_path / "ws" / "o" / "r",
                                      token="ghs_SECRETTOKEN123")
    assert "ghs_SECRETTOKEN123" not in str(exc.value)
    assert not (tmp_path / "ws" / "o" / "r").exists()
    assert not list((tmp_path / "ws" / "o").glob(".*.tmp-*"))      # temp clone removed


def test_two_simultaneous_clones_of_one_repository_both_succeed(source_repo, tmp_path):
    dest = tmp_path / "ws" / "o" / "r"
    barrier, results, errors = threading.Barrier(2), [], []

    def worker():
        try:
            barrier.wait()
            results.append(git_workspace.sync_repository(str(source_repo), dest, branch="main"))
        except Exception as exc:                                   # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and len(results) == 2 and results[0][0] == results[1][0]
    assert (dest / ".git").exists() and not list((tmp_path / "ws" / "o").glob(".*.tmp-*"))


def test_many_simultaneous_updates_of_an_existing_clone_do_not_collide(source_repo, tmp_path):
    dest = tmp_path / "ws" / "o" / "r"
    git_workspace.sync_repository(str(source_repo), dest, branch="main")
    write(source_repo, {"new.py": "x = 1\n"})
    new_sha = commit_all(source_repo, "second")

    n = 6
    barrier, shas, errors = threading.Barrier(n), [], []

    def worker():
        try:
            barrier.wait()
            shas.append(git_workspace.sync_repository(str(source_repo), dest, branch="main")[0])
        except Exception as exc:                                   # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and shas == [new_sha] * n


# ------------------------------------------------------------------ ingest

def test_first_ingest_clones_scans_and_publishes(source_repo, make_ingest_repo, tmp_path):
    repo_id = make_ingest_repo(str(source_repo))
    ingest.ingest_repository(repo_id, workspace=tmp_path / "ws" / "demo")

    snap = main_snapshot(repo_id)
    assert snap.status == "READY"
    assert snap.commit_sha == git(source_repo, "rev-parse", "HEAD")
    assert snap.branch_name == "main" and snap.ready_at is not None

    (scan,) = scans(repo_id)
    assert (scan.scan_type, scan.status, scan.files_added, scan.files_failed) == ("FULL", "COMPLETED", 3, 0)

    files, syms = counts(repo_id)
    assert files == 3 and syms >= 5
    st = status(repo_id)
    assert st["state"] == "READY" and st["commit_sha"] == snap.commit_sha
    assert st["counts"] == {"files": 3, "symbols": syms}
    assert st["last_fetched_at"] is not None


def test_reingest_without_changes_writes_nothing(source_repo, make_ingest_repo, tmp_path):
    repo_id = make_ingest_repo(str(source_repo))
    ws = tmp_path / "ws" / "demo"
    ingest.ingest_repository(repo_id, workspace=ws)
    before = counts(repo_id)
    ingest.ingest_repository(repo_id, workspace=ws)

    first, second = scans(repo_id)
    assert second.scan_type == "INCREMENTAL" and second.status == "COMPLETED"
    assert (second.files_added, second.files_updated, second.files_deleted, second.files_unchanged) == (0, 0, 0, 3)
    assert counts(repo_id) == before


def test_new_commit_adds_updates_and_deletes_only_what_changed(source_repo, make_ingest_repo, tmp_path):
    repo_id = make_ingest_repo(str(source_repo))
    ws = tmp_path / "ws" / "demo"
    ingest.ingest_repository(repo_id, workspace=ws)

    write(source_repo, {
        "pricing.py": textwrap.dedent(SAMPLE_TREE["pricing.py"]) + "\ndef surcharge(price):\n    return price * 2\n",
        "extra.py": "def extra():\n    return 1\n",
    })
    (source_repo / "checkout.py").unlink()
    new_sha = commit_all(source_repo, "change")
    ingest.ingest_repository(repo_id, workspace=ws)

    snap = main_snapshot(repo_id)
    assert snap.commit_sha == new_sha and snap.status == "READY"
    scan = scans(repo_id)[-1]
    assert (scan.files_added, scan.files_updated, scan.files_deleted, scan.files_unchanged) == (1, 1, 1, 1)

    with SessionLocal() as s:
        names = set(s.scalars(select(Symbol.symbol_name).where(Symbol.repo_id == repo_id)))
        paths = set(s.scalars(select(File.file_path).where(File.repo_id == repo_id)))
    assert {"surcharge", "extra"} <= names and "checkout" not in names
    assert paths == {"pricing.py", "extra.py", "tests/test_pricing.py"}


def test_broken_file_does_not_block_publishing(source_repo, make_ingest_repo, tmp_path):
    write(source_repo, {"bad.py": "def (:\n"})
    commit_all(source_repo, "broken")
    repo_id = make_ingest_repo(str(source_repo))
    ingest.ingest_repository(repo_id, workspace=tmp_path / "ws" / "demo")

    assert main_snapshot(repo_id).status == "READY"
    scan = scans(repo_id)[-1]
    assert scan.status == "COMPLETED_WITH_ERRORS" and scan.files_failed == 1
    assert "bad.py" in scan.error_message
    st = status(repo_id)
    assert st["state"] == "READY" and st["last_scan"]["files_failed"] == 1


def test_first_clone_failure_is_recorded_and_can_be_retried(source_repo, make_ingest_repo, tmp_path):
    repo_id = make_ingest_repo(str(tmp_path / "does-not-exist"))
    ws = tmp_path / "ws" / "demo"
    ingest.ingest_repository(repo_id, workspace=ws)

    assert main_snapshot(repo_id).status == "FAILED"
    (scan,) = scans(repo_id)
    assert scan.status == "FAILED" and "clone/update failed" in scan.error_message
    st = status(repo_id)
    assert st["state"] == "FAILED" and st["last_scan"]["error"] and st["counts"] is None

    with SessionLocal() as s:                                   # the remote is fixed
        s.get(Repository, repo_id).clone_url = str(source_repo)
        s.commit()
    ingest.ingest_repository(repo_id, workspace=ws)
    assert main_snapshot(repo_id).status == "READY"
    assert status(repo_id)["state"] == "READY" and counts(repo_id)[0] == 3


def test_failed_refresh_keeps_serving_the_previous_data(source_repo, make_ingest_repo, tmp_path):
    repo_id = make_ingest_repo(str(source_repo))
    ws = tmp_path / "ws" / "demo"
    ingest.ingest_repository(repo_id, workspace=ws)
    good_sha, before = main_snapshot(repo_id).commit_sha, counts(repo_id)

    with SessionLocal() as s:                                   # remote disappears
        s.get(Repository, repo_id).clone_url = str(tmp_path / "gone")
        s.commit()
    (ws / "extra_local.txt").write_text("x")
    ingest.ingest_repository(repo_id, workspace=ws)

    snap = main_snapshot(repo_id)
    assert snap.status == "READY" and snap.commit_sha == good_sha
    assert counts(repo_id) == before
    st = status(repo_id)
    assert st["state"] == "READY" and st["last_scan"]["status"] == "FAILED"


def test_concurrent_ingest_of_one_repository_is_safe(source_repo, make_ingest_repo, tmp_path):
    repo_id = make_ingest_repo(str(source_repo))
    ws = tmp_path / "ws" / "demo"
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait()
        ingest.ingest_repository(repo_id, workspace=ws)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert main_snapshot(repo_id).status == "READY"
    done = scans(repo_id)
    assert 1 <= len(done) <= 2 and all(s.status == "COMPLETED" for s in done)
    assert counts(repo_id)[0] == 3                                # never duplicated


def test_failed_batch_insert_rolls_back_and_falls_back_to_per_file(
        source_repo, make_ingest_repo, tmp_path, monkeypatch):
    from app.services import repository_persistence as rp

    clean = make_ingest_repo(str(source_repo), "clean")
    ingest.ingest_repository(clean, workspace=tmp_path / "ws" / "clean")
    expected = counts(clean)

    real_bulk, state = rp._bulk, {"raised": False}

    def flaky_bulk(db, model, rows):
        # Fail once, on the symbols insert of the batch (after the files insert succeeded).
        if model is Symbol and rows and not state["raised"]:
            state["raised"] = True
            raise RuntimeError("simulated failure half-way through the batch")
        return real_bulk(db, model, rows)

    monkeypatch.setattr(rp, "_bulk", flaky_bulk)
    flaky = make_ingest_repo(str(source_repo), "flaky")
    ingest.ingest_repository(flaky, workspace=tmp_path / "ws" / "flaky")

    assert state["raised"]
    assert counts(flaky) == expected                       # no partial rows, no duplicates
    scan = scans(flaky)[-1]
    assert scan.status == "COMPLETED" and scan.files_added == 3 and scan.files_failed == 0
    assert main_snapshot(flaky).status == "READY"


def test_claimed_repository_is_skipped(source_repo, make_ingest_repo, tmp_path):
    repo_id = make_ingest_repo(str(source_repo))
    assert ingest.try_begin(repo_id) is True
    assert ingest.try_begin(repo_id) is False
    try:
        ingest.ingest_repository(repo_id, workspace=tmp_path / "ws" / "demo")   # claimed -> no-op
        assert main_snapshot(repo_id) is None
    finally:
        ingest._end(repo_id)
    assert ingest.try_begin(repo_id) is True
    ingest._end(repo_id)


# --------------------------------------------------------------------- API

@pytest.fixture()
def api(monkeypatch, tmp_path, source_repo, cleanup):
    from fastapi.testclient import TestClient
    from app.main import app
    import app.routes.repositories as routes

    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path / "ws"))
    gid = int(uuid.uuid4().int % 10**12)
    cleanup["github_ids"].append(gid)
    fake_repo = {"id": gid, "name": "demo", "full_name": f"octo/demo-{gid}", "private": False,
                 "description": "d", "language": "Python", "default_branch": "main",
                 "html_url": str(source_repo), "installation_id": 1}
    calls = {"tokens": []}

    async def fake_list(login):
        return [fake_repo]

    monkeypatch.setattr(routes, "get_user_installation_repositories", fake_list)

    from app.indexing import engine as indexing_engine, worker

    def local_sync(claim, session_factory=None):
        """The worker's GitHub sync, pointed at the local 'remote' (no token, no network)."""
        with SessionLocal() as s:
            repo = s.get(Repository, claim.repo_id)
            url, name = repo.clone_url, repo.full_name
        dest = git_workspace.repo_path(name)
        sha, branch = git_workspace.sync_repository(url, dest, token=None, branch="main")
        return dest, sha, branch

    monkeypatch.setattr(indexing_engine, "_sync", local_sync)

    def run_worker(max_jobs=20):
        """Drain the queue like the worker process would; returns the outcomes."""
        out = []
        for _ in range(max_jobs):
            r = worker.run_once("test-worker")
            if r is None:
                break
            out.append(r)
        return out

    def login(user_id) -> TestClient:
        with SessionLocal() as s:
            token = session_store.create_session(s, s.get(User, user_id))
            s.commit()
        c = TestClient(app)
        c.cookies.set("patchproof_session", token)
        return c

    return types.SimpleNamespace(app=app, repo=fake_repo, gid=gid, login=login, calls=calls,
                                 anon=TestClient(app), source=source_repo, ws=tmp_path / "ws", run_worker=run_worker)


def test_endpoints_require_login(api):
    assert api.anon.get("/api/auth/me").status_code == 401
    assert api.anon.get("/api/repositories").status_code == 401
    assert api.anon.post(f"/api/repositories/{api.gid}/clone").status_code == 401
    assert api.anon.get(f"/api/repositories/{api.gid}/status").status_code == 401


def test_me_and_logout_use_the_database_session(api, make_user):
    user_id, gid = make_user("octocat")
    c = api.login(user_id)
    body = c.get("/api/auth/me").json()
    assert body["authenticated"] and body["user"]["login"] == "octocat" and body["user"]["id"] == gid
    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/api/auth/me").status_code == 401


def test_clone_endpoint_runs_the_whole_pipeline(api, make_user):
    user_id, _ = make_user()
    c = api.login(user_id)

    r = c.post(f"/api/repositories/{api.gid}/clone")
    assert r.status_code == 202
    body = r.json()
    assert body["repository"] == api.repo["full_name"] and "local_path" not in str(body) and body["job_id"]
    assert body["status"]["state"] == "PREPARING" and body["status"]["job"]["status"] == "QUEUED"   # nothing ran in the request
    assert api.run_worker() == ["SUCCEEDED"]

    st = c.get(f"/api/repositories/{api.gid}/status").json()
    assert st["state"] == "READY"
    assert st["commit_sha"] == git(api.source, "rev-parse", "HEAD")
    assert st["counts"]["files"] == 3 and st["last_scan"]["status"] == "COMPLETED"
    assert (api.ws / "octo" / f"demo-{api.gid}" / ".git").exists()


def test_clicking_again_refreshes_instead_of_failing(api, make_user):
    user_id, _ = make_user()
    c = api.login(user_id)
    assert c.post(f"/api/repositories/{api.gid}/clone").status_code == 202
    api.run_worker()

    write(api.source, {"later.py": "def later():\n    return 1\n"})
    new_sha = commit_all(api.source, "later")
    assert c.post(f"/api/repositories/{api.gid}/clone").status_code == 202
    api.run_worker()

    st = c.get(f"/api/repositories/{api.gid}/status").json()
    assert st["commit_sha"] == new_sha and st["counts"]["files"] == 4
    assert st["last_scan"]["type"] == "INCREMENTAL" and st["last_scan"]["files_added"] == 1


def test_two_users_share_one_repository_row_and_one_clone(api, make_user):
    alice, _ = make_user("alice")
    bob, _ = make_user("bob")
    ca, cb = api.login(alice), api.login(bob)
    assert ca.post(f"/api/repositories/{api.gid}/clone").status_code == 202
    api.run_worker()
    assert cb.post(f"/api/repositories/{api.gid}/clone").status_code == 202
    api.run_worker()

    with SessionLocal() as s:
        rows = s.scalars(select(Repository).where(Repository.github_repo_id == api.gid)).all()
        assert len(rows) == 1
        assert s.scalar(select(func.count()).select_from(UserRepository)
                        .where(UserRepository.repo_id == rows[0].repo_id)) == 2
    assert ca.get(f"/api/repositories/{api.gid}/status").json()["state"] == "READY"
    assert cb.get(f"/api/repositories/{api.gid}/status").json()["state"] == "READY"
    clones = [d for d in (api.ws / "octo").iterdir() if not d.name.startswith(".")]   # hidden = lock files
    assert len(clones) == 1                                     # one shared clone


def test_status_is_hidden_from_users_without_access(api, make_user):
    owner, _ = make_user("owner")
    stranger, _ = make_user("stranger")
    assert api.login(owner).post(f"/api/repositories/{api.gid}/clone").status_code == 202
    api.run_worker()

    s = api.login(stranger)
    assert s.get(f"/api/repositories/{api.gid}/status").status_code == 404
    assert s.get("/api/repositories/999999999/status").status_code == 404   # same answer as unknown


def test_clone_of_a_repository_the_user_cannot_use_is_refused(api, make_user):
    user_id, _ = make_user()
    r = api.login(user_id).post("/api/repositories/123/clone")
    assert r.status_code == 403
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Repository)
                        .where(Repository.github_repo_id == 123)) == 0


def test_unreachable_remote_shows_up_as_failed_status(api, make_user, tmp_path):
    api.repo["html_url"] = str(tmp_path / "nowhere")
    user_id, _ = make_user()
    c = api.login(user_id)
    assert c.post(f"/api/repositories/{api.gid}/clone").status_code == 202
    assert api.run_worker(max_jobs=1) == ["QUEUED"]                      # the attempt failed and was scheduled for a retry
    st = c.get(f"/api/repositories/{api.gid}/status").json()
    assert st["state"] == "PREPARING" and st["job"]["status"] == "QUEUED" and st["job"]["attempts"] == 1
    assert "git" in st["job"]["error"].lower()


# --------------------------------------------------------- partially parsed files

PARTIAL_TREE = {
    "ok.py": "def fine():\n    return 1\n",
    "legacy.py": "def old():\n    print 'hello'\n    return 1\n\ndef after_old():\n    return helper()\n",
    "view.jsx": (
        'export function Ok() { return 1; }\n'
        'export function Label() {\n  return <div class=>Distance</div>;\n}\n'
        'export function AfterBroken() { return helper(); }\n'
    ),
    "hopeless.py": "def (:\n",
}


def file_rows(repo_id):
    with SessionLocal() as s:
        return {r.file_path: r for r in s.scalars(select(File).where(File.repo_id == repo_id))}


def test_recovered_files_are_stored_as_partial_with_their_symbols(source_repo, make_ingest_repo, tmp_path):
    write(source_repo, PARTIAL_TREE)
    commit_all(source_repo, "partial files")
    repo_id = make_ingest_repo(str(source_repo))
    ingest.ingest_repository(repo_id, workspace=tmp_path / "ws" / "demo")

    rows = file_rows(repo_id)
    assert rows["ok.py"].parse_status == "PARSED" and rows["ok.py"].parse_error is None
    for name in ("legacy.py", "view.jsx"):
        assert rows[name].parse_status == "PARTIAL", name
        assert rows[name].parse_error and rows[name].content_hash, name
    assert rows["hopeless.py"].parse_status == "FAILED" and rows["hopeless.py"].content_hash is None

    with SessionLocal() as s:
        names = set(s.scalars(select(Symbol.symbol_name).where(Symbol.repo_id == repo_id)))
    assert {"fine", "old", "after_old", "Ok", "Label", "AfterBroken"} <= names

    scan = scans(repo_id)[-1]
    assert scan.status == "COMPLETED_WITH_ERRORS"
    assert scan.files_failed == 1                                   # only the hopeless file
    assert "parsed partially" in scan.error_message and "legacy.py" in scan.error_message
    assert main_snapshot(repo_id).status == "READY"


def test_partial_files_are_not_rewritten_when_unchanged(source_repo, make_ingest_repo, tmp_path):
    write(source_repo, PARTIAL_TREE)
    commit_all(source_repo, "partial files")
    repo_id = make_ingest_repo(str(source_repo))
    ws = tmp_path / "ws" / "demo"
    ingest.ingest_repository(repo_id, workspace=ws)
    before = counts(repo_id)
    ingest.ingest_repository(repo_id, workspace=ws)

    second = scans(repo_id)[-1]
    assert (second.files_added, second.files_updated) == (0, 0)
    assert second.files_unchanged == 6              # 3 sample files + ok.py + the two partial files
    assert counts(repo_id) == before


def test_fixing_a_partial_file_upgrades_it_to_parsed(source_repo, make_ingest_repo, tmp_path):
    write(source_repo, PARTIAL_TREE)
    commit_all(source_repo, "partial files")
    repo_id = make_ingest_repo(str(source_repo))
    ws = tmp_path / "ws" / "demo"
    ingest.ingest_repository(repo_id, workspace=ws)

    write(source_repo, {"legacy.py": "def old():\n    print('hello')\n    return 1\n\ndef after_old():\n    return helper()\n"})
    commit_all(source_repo, "port to python 3")
    ingest.ingest_repository(repo_id, workspace=ws)

    row = file_rows(repo_id)["legacy.py"]
    assert row.parse_status == "PARSED" and row.parse_error is None
    assert scans(repo_id)[-1].files_updated == 1


def test_a_file_that_becomes_unparseable_no_longer_presents_its_old_facts(source_repo, make_ingest_repo, tmp_path):
    """Its old symbols described other bytes. Keeping them would show them as current (a stale-facts defect fixed in M1b)."""
    write(source_repo, {"legacy.py": PARTIAL_TREE["legacy.py"]})
    commit_all(source_repo, "partial")
    repo_id = make_ingest_repo(str(source_repo))
    ws = tmp_path / "ws" / "demo"
    ingest.ingest_repository(repo_id, workspace=ws)
    before = counts(repo_id)

    write(source_repo, {"legacy.py": "def (:\n"})
    commit_all(source_repo, "now hopeless")
    ingest.ingest_repository(repo_id, workspace=ws)

    row = file_rows(repo_id)["legacy.py"]
    assert row.parse_status == "FAILED" and row.content_hash is None and row.parse_error
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Symbol).where(Symbol.file_id == row.file_id)) == 0
    assert counts(repo_id)[1] < before[1]                          # the file's old symbols are gone
    last = scans(repo_id)[-1]
    assert last.files_failed == 1 and last.status == "COMPLETED_WITH_ERRORS"
    assert "previous facts of 1 changed file" in last.error_message and "legacy.py" in last.error_message
    assert main_snapshot(repo_id).status == "READY"


# --------------------------------------------------- extraction budget (a hostile file must not stall a scan)

HOSTILE = ">" + "x&" * 40_000 + ">\n"      # syntax error with a flat error tree: quadratic extraction, ~20 s unbudgeted


@pytest.fixture()
def budget_env(monkeypatch):
    monkeypatch.setenv("PARSER_ISOLATION", "on")
    monkeypatch.setenv("PARSER_FILE_TIMEOUT_SECONDS", "2")
    monkeypatch.setenv("PARSER_WORKERS", "1")
    monkeypatch.setenv("PARSER_MAX_WORKER_LOSSES", "25")


def test_a_hostile_file_times_out_and_the_rest_of_the_repository_is_indexed(
        source_repo, make_ingest_repo, tmp_path, budget_env):
    import time
    write(source_repo, {"good_before.py": "def before():\n    return 1\n", "z_good_after.py": "def after():\n    return 2\n"})
    (source_repo / "hostile.jsx").write_text(HOSTILE)
    commit_all(source_repo, "add files")
    repo_id = make_ingest_repo(str(source_repo))
    started = time.monotonic()
    ingest.ingest_repository(repo_id, workspace=tmp_path / "ws" / "demo")
    assert time.monotonic() - started < 25                            # unbudgeted this file alone takes about 20 s more

    rows = file_rows(repo_id)
    assert rows["hostile.jsx"].parse_status == "FAILED"
    assert rows["hostile.jsx"].parse_error.startswith("ExtractionTimeout")
    assert rows["good_before.py"].parse_status == rows["z_good_after.py"].parse_status == "PARSED"   # either side of it
    scan = scans(repo_id)[-1]
    assert scan.status == "COMPLETED_WITH_ERRORS" and scan.files_failed == 1
    assert "exceeded the extraction time budget" in scan.error_message and "hostile.jsx" in scan.error_message
    assert main_snapshot(repo_id).status == "READY"                   # the scan still publishes what it extracted


def test_a_changed_file_that_now_times_out_does_not_leave_stale_facts_or_stale_links(
        source_repo, make_ingest_repo, tmp_path, budget_env):
    from database.models.function_call import FunctionCall
    write(source_repo, {"lib.js": "export function helper() { return 1 }\n",
                        "caller.js": "import { helper } from './lib.js';\nexport function run() { return helper() }\n"})
    commit_all(source_repo, "js")
    repo_id = make_ingest_repo(str(source_repo))
    ws = tmp_path / "ws" / "demo"
    ingest.ingest_repository(repo_id, workspace=ws)

    def helper_call():
        with SessionLocal() as s:
            return s.execute(select(FunctionCall.resolution, FunctionCall.target_symbol_id)
                             .where(FunctionCall.repo_id == repo_id, FunctionCall.called_name == "helper")).one()
    assert helper_call().resolution == "EXACT" and helper_call().target_symbol_id is not None

    (source_repo / "lib.js").write_text(HOSTILE)
    commit_all(source_repo, "lib.js becomes hostile")
    ingest.ingest_repository(repo_id, workspace=ws)

    lib = file_rows(repo_id)["lib.js"]
    assert lib.parse_status == "FAILED" and lib.parse_error.startswith("ExtractionTimeout")
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Symbol).where(Symbol.file_id == lib.file_id)) == 0
    call = helper_call()
    assert call.resolution != "EXACT" and call.target_symbol_id is None     # the link into the removed symbol is gone
    last = scans(repo_id)[-1]
    assert last.status == "COMPLETED_WITH_ERRORS" and "previous facts of 1 changed file" in last.error_message
    assert file_rows(repo_id)["caller.js"].parse_status == "PARSED"


def test_a_failure_on_unchanged_bytes_keeps_the_facts_that_still_describe_them(
        source_repo, make_ingest_repo, tmp_path, monkeypatch):
    """A timeout on a busy machine says nothing about the stored facts of a file that has not changed."""
    from app.services import parse_stage
    from app.services.parser.isolation import failure_info
    from app.services.parser.parser_manager import ParserManager
    repo_id = make_ingest_repo(str(source_repo))
    ws = tmp_path / "ws" / "demo"
    ingest.ingest_repository(repo_id, workspace=ws)
    before = counts(repo_id)
    victim = next(iter(sorted(file_rows(repo_id))))

    real = ParserManager.parse_repository

    def parse_with_a_timeout(self, *a, **k):
        result = real(self, *a, **k)
        result.files = [failure_info(Path(f.file_path), f.language, ws.resolve(),
                                     "ExtractionTimeout: simulated") if f.relative_path == victim else f
                        for f in result.files]
        return result
    monkeypatch.setattr(ParserManager, "parse_repository", parse_with_a_timeout)
    ingest.ingest_repository(repo_id, workspace=ws)

    assert counts(repo_id) == before                                   # nothing removed: the bytes are unchanged
    assert file_rows(repo_id)[victim].parse_status == "PARSED"
    last = scans(repo_id)[-1]
    assert last.files_failed == 1 and last.status == "COMPLETED_WITH_ERRORS"
    assert "exceeded the extraction time budget" in last.error_message
    assert "previous facts" not in last.error_message


def test_too_many_hostile_files_fail_the_scan_and_keep_the_previous_state(
        source_repo, make_ingest_repo, tmp_path, budget_env, monkeypatch):
    monkeypatch.setenv("PARSER_FILE_TIMEOUT_SECONDS", "1")
    monkeypatch.setenv("PARSER_MAX_WORKER_LOSSES", "2")
    repo_id = make_ingest_repo(str(source_repo))
    ws = tmp_path / "ws" / "demo"
    ingest.ingest_repository(repo_id, workspace=ws)
    before = counts(repo_id)
    assert main_snapshot(repo_id).status == "READY"

    for name in ("h1.jsx", "h2.jsx", "h3.jsx"):
        (source_repo / name).write_text(HOSTILE)
    commit_all(source_repo, "hostile files")
    ingest.ingest_repository(repo_id, workspace=ws)

    last = scans(repo_id)[-1]
    assert last.status == "FAILED" and "extraction budget" in last.error_message
    assert counts(repo_id) == before                                   # rolled back: the previous state still stands
    assert main_snapshot(repo_id).status == "READY"
