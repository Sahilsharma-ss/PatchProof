"""What the durable queue guarantees for several workers, independent repositories, PR lanes, retries and stale work."""
import threading

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.indexing import queue
from app.indexing.worker import run_once


@pytest.fixture()
def sf(engine):
    return lambda: Session(engine)


def run_in_threads(sf, n, handler, kinds=("INCREMENTAL", "FULL", "PR_OVERLAY")):
    results, errors = [], []

    def work(i):
        try:
            results.append(run_once(f"w{i}", {k: handler for k in kinds}, session_factory=sf))
        except Exception as exc:                                                    # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert not errors, errors
    return results


def test_workers_run_jobs_of_different_repositories_in_parallel(db, make_repo, sf):
    repos = [make_repo() for _ in range(3)]
    for r in repos:
        queue.enqueue(db, r, "INCREMENTAL")
    db.commit()
    barrier = threading.Barrier(3, timeout=10)              # passes only if all three jobs are running at the same time
    assert run_in_threads(sf, 3, lambda claim: barrier.wait()) == ["SUCCEEDED"] * 3


def test_one_repository_runs_main_and_each_pr_lane_concurrently_but_one_job_per_lane(db, make_repo, sf):
    repo = make_repo()
    queue.enqueue(db, repo, "INCREMENTAL")
    queue.enqueue(db, repo, "PR_OVERLAY", lane="PR:1", payload={"pr_number": 1})
    queue.enqueue(db, repo, "PR_OVERLAY", lane="PR:2", payload={"pr_number": 2})
    db.commit()
    barrier = threading.Barrier(3, timeout=10)
    assert run_in_threads(sf, 3, lambda claim: barrier.wait()) == ["SUCCEEDED"] * 3        # PR builds never wait for MAIN or each other

    # within one lane: a second job waits until the first has finished (PR isolation: no two builds of one PR at once)
    queue.enqueue(db, repo, "PR_OVERLAY", lane="PR:1", payload={"pr_number": 1})
    db.commit()
    first = queue.claim(db, "a")
    db.commit()
    assert first is not None and first.lane == "PR:1"
    queue.enqueue(db, repo, "PR_OVERLAY", lane="PR:1", payload={"pr_number": 1, "head": "newer"})
    db.commit()
    assert queue.claim(db, "b") is None                    # the newer push is queued, not run concurrently
    queue.finish(db, first, "SUCCEEDED")
    second = queue.claim(db, "b")
    db.commit()
    assert second is not None and second.payload["head"] == "newer"


def test_repeated_pushes_to_a_pr_coalesce_and_the_newest_target_wins(db, make_repo):
    repo = make_repo()
    for sha in ("a" * 40, "b" * 40, "c" * 40):
        queue.enqueue(db, repo, "PR_OVERLAY", lane="PR:9", target_sha=sha, payload={"pr_number": 9})
    db.commit()
    rows = db.execute(text("SELECT target_sha, status FROM index_jobs WHERE repo_id = :r AND lane = 'PR:9'"), {"r": repo}).all()
    assert rows == [("c" * 40, "QUEUED")]                  # 3 pushes, one job, newest head


def test_full_request_supersedes_a_queued_incremental_for_the_same_repository_only(db, make_repo):
    a, b = make_repo(), make_repo()
    queue.enqueue(db, a, "INCREMENTAL")
    queue.enqueue(db, b, "INCREMENTAL")
    queue.enqueue(db, a, "FULL")
    db.commit()
    got = dict(db.execute(text("SELECT repo_id::text || kind, status FROM index_jobs WHERE repo_id IN (:a, :b)"),
                          {"a": a, "b": b}).all())
    assert got[f"{a}INCREMENTAL"] == "SUPERSEDED" and got[f"{a}FULL"] == "QUEUED" and got[f"{b}INCREMENTAL"] == "QUEUED"


def test_failure_is_retried_with_backoff_then_fails_and_marks_the_repository_degraded(db, make_repo, sf):
    repo = make_repo()
    queue.enqueue(db, repo, "INCREMENTAL", max_attempts=2)
    db.commit()

    def boom(claim):
        raise RuntimeError("transient")

    assert run_once("w", {"INCREMENTAL": boom}, session_factory=sf, backoff_base=0.0) == "QUEUED"
    assert run_once("w", {"INCREMENTAL": boom}, session_factory=sf, backoff_base=0.0) == "FAILED"
    db.rollback()
    assert db.execute(text("SELECT index_health FROM repositories WHERE repo_id = :r"), {"r": repo}).scalar() == "DEGRADED"
    row = db.execute(text("SELECT status, attempts, last_error FROM index_jobs WHERE repo_id = :r"), {"r": repo}).one()
    assert (row.status, row.attempts) == ("FAILED", 2) and "transient" in row.last_error


def test_a_job_that_is_overtaken_while_it_retries_is_superseded_not_duplicated(db, make_repo, sf):
    repo = make_repo()
    queue.enqueue(db, repo, "INCREMENTAL")
    db.commit()
    c = queue.claim(db, "w")
    db.commit()
    queue.enqueue(db, repo, "INCREMENTAL", target_sha="d" * 40)          # a newer push arrives while the old job runs
    db.commit()
    assert queue.retry_or_fail(db, c, "boom") == "SUPERSEDED"            # the failed old job yields to the newer queued one
    st = db.execute(text("SELECT status FROM index_jobs WHERE repo_id = :r ORDER BY created_at"), {"r": repo}).scalars().all()
    assert sorted(st) == ["QUEUED", "SUPERSEDED"]
