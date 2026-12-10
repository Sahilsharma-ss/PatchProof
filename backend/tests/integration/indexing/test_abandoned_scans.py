"""A worker that loses its database connection mid-scan must not block the repository forever.

Reproduces the 2026-12-08 incident: the worker hung on a dead pooler connection after committing its RUNNING scan row,
so its job lease expired but the RUNNING scan kept the one-running-scan-per-snapshot slot. Reaping the expired job now
fails that scan, and the requeued job indexes normally. Also: database connections carry TCP keepalives and an
idle-in-transaction timeout, so a dead connection fails fast and an orphaned session releases its locks.
"""
import threading
import time

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.indexing import queue
from app.indexing.engine import ScanAlreadyRunning
from database.models import Scan, Snapshot
from tests.integration.conftest import SAMPLE_TREE

from .harness import commit_all, engine_index, init_git, main_snapshot


@pytest.fixture()
def workspace(tmp_path):
    root = tmp_path / "ws"
    init_git(root)
    for rel, code in SAMPLE_TREE.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(code)
    commit_all(root)
    return root


@pytest.fixture()
def repo(db, make_repo):
    rid = make_repo()
    db.commit()
    return rid


def expired_claim(db, repo, lane="MAIN", kind="INCREMENTAL"):
    queue.enqueue(db, repo, kind, lane=lane)
    db.commit()
    claim = queue.claim(db, "w-lost", lease_seconds=0.2)
    assert claim and claim.lane == lane
    return claim


def lost_worker_scan(db, repo, snapshot_id) -> Scan:
    """The RUNNING row a worker commits before it parses (engine._run), left behind when the worker dies."""
    scan = Scan(repo_id=repo, snapshot_id=snapshot_id, scan_type="INCREMENTAL", status="RUNNING", to_commit_sha="c" * 40)
    db.add(scan)
    db.commit()
    return scan


def pr_snapshot(db, repo, base, number, head=0) -> Snapshot:
    sha = f"{number:020d}{head:020d}"
    snap = Snapshot(repo_id=repo, kind="PR", base_snapshot_id=base, pr_number=number, head_sha=sha, commit_sha=sha,
                    status="READY")
    db.add(snap)
    db.commit()
    return snap


def status(db, scan_id):
    db.rollback()
    return db.scalar(select(Scan.status).where(Scan.scan_id == scan_id))


def test_reaping_a_lost_worker_fails_its_scan_and_the_requeued_job_indexes(db, engine, repo, workspace):
    engine_index(db, engine, repo, workspace)
    main = main_snapshot(db, repo)
    claim = expired_claim(db, repo)
    stuck = lost_worker_scan(db, repo, main)
    time.sleep(0.35)

    with pytest.raises(ScanAlreadyRunning):                     # before the fix: blocked until someone edits the database
        engine_index(db, engine, repo, workspace)

    assert queue.reap_expired(db, backoff_base=0) == 1
    db.rollback()
    row = db.get(Scan, stuck.scan_id)
    assert (row.status, row.error_message) == ("FAILED", queue.ABANDONED_SCAN_MESSAGE) and row.completed_at
    job = db.execute(text("SELECT status, last_error FROM index_jobs WHERE job_id = :j"), {"j": claim.job_id}).one()
    assert tuple(job) == ("QUEUED", "lease expired (worker lost)")
    db.rollback()

    again = queue.claim(db, "w-new")
    out = engine_index(db, engine, repo, workspace, claim=again)
    assert out.scan_id and status(db, out.scan_id) == "COMPLETED"
    assert db.get(Snapshot, main).status == "READY"


def test_exhausted_attempts_also_free_the_scan_slot(db, engine, repo, workspace):
    engine_index(db, engine, repo, workspace)
    queue.enqueue(db, repo, "INCREMENTAL", max_attempts=1)
    db.commit()
    claim = queue.claim(db, "w-lost", lease_seconds=0.2)
    stuck = lost_worker_scan(db, repo, main_snapshot(db, repo))
    time.sleep(0.35)
    assert queue.reap_expired(db, backoff_base=0) == 1
    assert status(db, stuck.scan_id) == "FAILED"
    assert db.scalar(text("SELECT status FROM index_jobs WHERE job_id = :j"), {"j": claim.job_id}) == "FAILED"
    db.rollback()


def test_only_the_lost_lane_and_attempt_are_touched(db, engine, repo, workspace):
    engine_index(db, engine, repo, workspace)
    main = main_snapshot(db, repo)
    pr7, pr8, pr8_old = (pr_snapshot(db, repo, main, 7), pr_snapshot(db, repo, main, 8),
                         pr_snapshot(db, repo, main, 8, head=1))
    older = lost_worker_scan(db, repo, pr8_old.snapshot_id)      # same lane, started before the job was claimed
    time.sleep(0.05)
    claim = expired_claim(db, repo, lane="PR:8", kind="PR_OVERLAY")
    mine = lost_worker_scan(db, repo, pr8.snapshot_id)
    on_main = lost_worker_scan(db, repo, main)                   # other lanes' layers
    on_pr7 = lost_worker_scan(db, repo, pr7.snapshot_id)
    time.sleep(0.35)

    assert queue.reap_expired(db, backoff_base=0) == 1
    assert status(db, mine.scan_id) == "FAILED"
    for other in (older, on_main, on_pr7):
        assert status(db, other.scan_id) == "RUNNING"
    assert claim.lane == "PR:8"


def test_a_scan_still_locked_by_a_live_session_waits_for_a_later_reap(db, engine, repo, workspace):
    engine_index(db, engine, repo, workspace)
    claim = expired_claim(db, repo)
    stuck = lost_worker_scan(db, repo, main_snapshot(db, repo))
    time.sleep(0.35)

    zombie = Session(engine)                                     # a half-dead worker still holding the scan row
    zombie.execute(text("SELECT 1 FROM scans WHERE scan_id = :s FOR UPDATE"), {"s": stuck.scan_id})
    try:
        done = []
        def reap():
            with Session(engine) as s:
                done.append(queue.reap_expired(s, backoff_base=0))
        t = threading.Thread(target=reap)
        t.start()
        t.join(10)
        assert done == [0], "the reaper must neither block on the lock nor requeue past the locked scan"
        assert status(db, stuck.scan_id) == "RUNNING"
        assert db.scalar(text("SELECT status FROM index_jobs WHERE job_id = :j"), {"j": claim.job_id}) == "RUNNING"
        db.rollback()
    finally:
        zombie.rollback()                                        # the session ends (idle timeout, or the worker dies)
        zombie.close()

    assert queue.reap_expired(db, backoff_base=0) == 1
    assert status(db, stuck.scan_id) == "FAILED"


def test_connections_carry_keepalives_and_an_idle_in_transaction_timeout():
    from database import connection

    with connection.engine.connect() as conn:
        params = conn.connection.dbapi_connection.info.get_parameters()
        timeout = conn.execute(text("SELECT current_setting('idle_in_transaction_session_timeout')")).scalar()
    assert params["keepalives"] == "1" and params["keepalives_idle"] == "30"
    assert params["keepalives_interval"] == "10" and params["keepalives_count"] == "5"
    assert params["connect_timeout"] == "10"
    assert timeout == "15min"
