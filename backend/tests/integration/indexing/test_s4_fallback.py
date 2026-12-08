"""S4: fallback to a full shadow rebuild, atomic swap, failure cleanup, recovery handlers, request-wide consistency."""
import threading

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.indexing import engine as eng
from app.indexing import queue
from app.indexing.canonical import dump_snapshot
from database.models import Repository, Snapshot

from .harness import commit_all, engine_index, git, init_git, main_snapshot, assert_equivalent
from .test_s2_engine import check, repo, workspace, write  # noqa: F401  (fixtures)
from tests.integration.conftest import SAMPLE_TREE


def health(db, repo):
    db.rollback()
    return db.scalar(select(Repository.index_health).where(Repository.repo_id == repo))


def kinds(db, repo):
    db.rollback()
    return sorted(db.scalars(select(Snapshot.kind).where(Snapshot.repo_id == repo)).all())


def seed(db, engine, repo, workspace):
    write(workspace, SAMPLE_TREE)
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)


def test_forced_full_rebuilds_swaps_atomically_and_equals_fresh(db, engine, make_repo, repo, workspace):
    seed(db, engine, repo, workspace)
    old = main_snapshot(db, repo)
    out = engine_index(db, engine, repo, workspace, full=True)
    assert out.rebuilt == "requested" and out.generation == 2
    new = main_snapshot(db, repo)
    assert new != old and kinds(db, repo) == ["MAIN"]          # old MAIN reclaimed, no shadow left
    assert health(db, repo) == "OK"
    check(db, make_repo, repo, workspace)
    assert db.get(Snapshot, new).tree_digest


def test_untrusted_baseline_triggers_rebuild(db, engine, make_repo, repo, workspace):
    seed(db, engine, repo, workspace)
    db.execute(text("UPDATE files SET git_blob_sha = 'deadbeef' WHERE repo_id = :r AND file_path = 'pricing.py'"), {"r": repo})
    db.commit()
    out = engine_index(db, engine, repo, workspace)
    assert out.rebuilt and "digest" in out.rebuilt
    check(db, make_repo, repo, workspace)


def test_large_delta_triggers_rebuild(db, engine, make_repo, repo, workspace, monkeypatch):
    seed(db, engine, repo, workspace)
    monkeypatch.setattr(eng, "REBUILD_MIN_FILES", 1)
    monkeypatch.setattr(eng, "REBUILD_SHARE", 0.3)
    write(workspace, {"pricing.py": SAMPLE_TREE["pricing.py"] + "\ndef more():\n    return 3\n",
                      "new_a.py": "def a():\n    return 1\n"})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    assert out.rebuilt and "files changed" in out.rebuilt
    check(db, make_repo, repo, workspace)


def test_small_delta_stays_incremental(db, engine, make_repo, repo, workspace):
    seed(db, engine, repo, workspace)
    write(workspace, {"pricing.py": SAMPLE_TREE["pricing.py"] + "\ndef more():\n    return 3\n"})
    commit_all(workspace)
    out = engine_index(db, engine, repo, workspace)
    assert out.rebuilt is None and out.generation == 2
    check(db, make_repo, repo, workspace)


def test_failed_rebuild_leaves_main_untouched_and_marks_degraded(db, engine, make_repo, repo, workspace, monkeypatch):
    seed(db, engine, repo, workspace)
    before = dump_snapshot(db, repo, main_snapshot(db, repo))
    old = main_snapshot(db, repo)

    def boom(*a, **k):
        raise RuntimeError("injected failure during rebuild")
    monkeypatch.setattr(eng, "resolve_incremental", boom, raising=False)
    import app.indexing.engine as e
    monkeypatch.setattr(e.ParserManager, "parse_repository", boom)
    with pytest.raises(RuntimeError):
        engine_index(db, engine, repo, workspace, full=True)
    assert main_snapshot(db, repo) == old and kinds(db, repo) == ["MAIN"]
    assert dump_snapshot(db, repo, old) == before
    assert health(db, repo) == "DEGRADED"
    monkeypatch.undo()
    engine_index(db, engine, repo, workspace, full=True)          # recovery: health returns to OK
    assert health(db, repo) == "OK"
    check(db, make_repo, repo, workspace)


def test_rebuild_swap_is_fenced_by_lease_and_keeps_health(db, engine, make_repo, repo, workspace):
    seed(db, engine, repo, workspace)
    queue.enqueue(db, repo, "FULL")
    db.commit()
    old = queue.claim(db, "w-old", lease_seconds=0.2)
    db.commit()
    import time
    time.sleep(0.4)
    assert queue.reap_expired(db) == 1
    db.commit()
    before = main_snapshot(db, repo)
    with pytest.raises(queue.LeaseLost):
        engine_index(db, engine, repo, workspace, full=True, claim=old)
    assert main_snapshot(db, repo) == before and kinds(db, repo) == ["MAIN"]
    assert health(db, repo) == "OK"                                # losing a race is not data degradation


def test_crashed_earlier_rebuild_is_cleaned_up(db, engine, make_repo, repo, workspace):
    seed(db, engine, repo, workspace)
    db.add(Snapshot(repo_id=repo, kind="REBUILD", commit_sha="x" * 40, status="BUILDING"))
    db.commit()
    engine_index(db, engine, repo, workspace, full=True)
    assert kinds(db, repo) == ["MAIN"]


def test_reader_sees_one_state_across_queries_while_a_rebuild_is_published(db, engine, make_repo, repo, workspace):
    """A request-wide read transaction must not mix the old and new snapshot (correction 4)."""
    from app.retrieval.transactions import begin_read_transaction
    seed(db, engine, repo, workspace)
    old = main_snapshot(db, repo)
    reader = Session(engine)
    begin_read_transaction(reader)
    first = reader.execute(text("SELECT snapshot_id FROM snapshots WHERE repo_id = :r AND kind = 'MAIN'"), {"r": repo}).scalar()
    n_files = reader.execute(text("SELECT count(*) FROM files WHERE snapshot_id = :s"), {"s": first}).scalar()

    done = threading.Event()
    threading.Thread(target=lambda: (engine_index(Session(engine), engine, repo, workspace, full=True), done.set())).start()
    assert done.wait(60)                                           # the swap committed while the reader was open

    # later queries of the same request still see the OLD snapshot and its rows, never a mixture
    again = reader.execute(text("SELECT snapshot_id FROM snapshots WHERE repo_id = :r AND kind = 'MAIN'"), {"r": repo}).scalar()
    assert again == first == old
    assert reader.execute(text("SELECT count(*) FROM files WHERE snapshot_id = :s"), {"s": first}).scalar() == n_files
    reader.rollback()
    reader.close()
    assert main_snapshot(db, repo) != old                          # a new request sees the new snapshot


# ---- recovery: handlers and worker -------------------------------------------------------------------------------

@pytest.fixture()
def wired(engine, monkeypatch, workspace):
    """Handlers use the module-level SessionLocal and a real git sync; point them at the test database and the workspace."""
    import database.connection as conn
    monkeypatch.setattr(conn, "SessionLocal", lambda: Session(engine))
    state = {}
    monkeypatch.setattr(eng, "_sync", lambda claim, session_factory=None: (workspace, git(workspace, "rev-parse", "HEAD"), "main"))
    return state


def jobs(db, repo):
    db.rollback()
    return sorted((j.kind, j.status) for j in db.execute(text(
        "SELECT kind, status FROM index_jobs WHERE repo_id = :r"), {"r": repo}).all())


def claim_one(db, kind, repo):
    db.execute(text("UPDATE index_jobs SET status = 'SUCCEEDED', lease_owner = NULL, lease_expires_at = NULL WHERE repo_id = :r AND status = 'RUNNING'"), {"r": repo})
    queue.enqueue(db, repo, kind)
    db.commit()
    c = queue.claim(db, "w")
    db.commit()
    assert c is not None
    return c


def test_tree_mismatch_schedules_a_full_rebuild_and_publishes_nothing(db, engine, make_repo, repo, workspace, wired, monkeypatch):
    seed(db, engine, repo, workspace)
    write(workspace, {"pricing.py": SAMPLE_TREE["pricing.py"] + "\ndef more():\n    return 3\n"})
    commit_all(workspace)
    before = dump_snapshot(db, repo, main_snapshot(db, repo))
    gen = db.get(Snapshot, main_snapshot(db, repo)).index_generation

    def mismatch(*a, **k):
        raise eng.TreeMismatch("injected")
    monkeypatch.setattr(eng, "index_workspace", mismatch)
    claim = claim_one(db, "INCREMENTAL", repo)
    eng.handle_incremental(claim)
    assert ("FULL", "QUEUED") in jobs(db, repo)
    assert dump_snapshot(db, repo, main_snapshot(db, repo)) == before
    assert db.get(Snapshot, main_snapshot(db, repo)).index_generation == gen


def test_full_job_through_the_worker_rebuilds_and_repairs_a_corrupted_database(db, engine, make_repo, repo, workspace, wired):
    from app.indexing.worker import run_once
    seed(db, engine, repo, workspace)
    db.execute(text("DELETE FROM files WHERE repo_id = :r AND file_path = 'pricing.py'"), {"r": repo})   # simulated corruption
    db.commit()
    queue.enqueue(db, repo, "INCREMENTAL")
    db.commit()
    assert run_once("w", session_factory=lambda: Session(engine)) == "SUCCEEDED"
    check(db, make_repo, repo, workspace)                              # untrusted baseline -> shadow rebuild repaired it
    assert health(db, repo) == "OK"


def test_exhausted_job_marks_the_repository_degraded_and_a_later_success_clears_it(db, engine, make_repo, repo, workspace, wired):
    from app.indexing.worker import run_once
    seed(db, engine, repo, workspace)
    queue.enqueue(db, repo, "INCREMENTAL", max_attempts=1)
    db.commit()

    def boom(claim):
        raise RuntimeError("nope")
    assert run_once("w", {"INCREMENTAL": boom}, session_factory=lambda: Session(engine), backoff_base=0) == "FAILED"
    assert health(db, repo) == "DEGRADED"
    queue.enqueue(db, repo, "INCREMENTAL")
    db.commit()
    write(workspace, {"new_b.py": "def b():\n    return 1\n"})
    commit_all(workspace)
    assert run_once("w", session_factory=lambda: Session(engine)) == "SUCCEEDED"
    assert health(db, repo) == "OK"


def test_reconcile_schedules_repairs_only_when_there_is_drift(db, engine, make_repo, repo, workspace, wired):
    seed(db, engine, repo, workspace)
    eng.handle_reconcile(claim_one(db, "RECONCILE_REPO", repo))
    assert not any(k in ("INCREMENTAL", "FULL") and s == "QUEUED" for k, s in jobs(db, repo))   # in sync: nothing to do
    write(workspace, {"new_c.py": "def c():\n    return 1\n"})
    commit_all(workspace)
    eng.handle_reconcile(claim_one(db, "RECONCILE_REPO", repo))
    assert ("INCREMENTAL", "QUEUED") in jobs(db, repo)
    db.execute(text("DELETE FROM index_jobs WHERE repo_id = :r AND status = 'QUEUED'"), {"r": repo})
    db.execute(text("UPDATE files SET git_blob_sha = 'bad' WHERE repo_id = :r AND file_path = 'pricing.py'"), {"r": repo})
    db.commit()
    eng.handle_reconcile(claim_one(db, "RECONCILE_REPO", repo))
    assert ("FULL", "QUEUED") in jobs(db, repo)


def test_rebuild_keeps_the_scan_history_of_the_replaced_main(db, engine, make_repo, repo, workspace):
    """Regression (2026-12-05): scans cascaded away with the retired snapshot, erasing a repository's history."""
    seed(db, engine, repo, workspace)
    write(workspace, {"pricing.py": SAMPLE_TREE["pricing.py"] + "\ndef more():\n    return 3\n"})
    commit_all(workspace)
    engine_index(db, engine, repo, workspace)
    before = db.execute(text("SELECT scan_id FROM scans WHERE repo_id = :r ORDER BY started_at"), {"r": repo}).scalars().all()
    assert len(before) == 2
    old = main_snapshot(db, repo)
    out = engine_index(db, engine, repo, workspace, full=True)
    assert out.rebuilt == "requested"
    new = main_snapshot(db, repo)
    assert new != old
    after = db.execute(text("SELECT scan_id, snapshot_id FROM scans WHERE repo_id = :r ORDER BY started_at"), {"r": repo}).all()
    assert [r.scan_id for r in after][:2] == before and len(after) == 3          # old scans kept, the rebuild's scan added
    assert {r.snapshot_id for r in after} == {new}                               # all attached to the live MAIN
    assert kinds(db, repo) == ["MAIN"]
