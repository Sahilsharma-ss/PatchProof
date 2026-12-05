"""S1: durable queue (coalescing, claim, leases, fencing, recovery) and the webhook ledger."""
import hashlib
import hmac
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.indexing import queue, webhooks
from app.indexing.queue import LeaseLost
from app.indexing.worker import run_once
from database.models import IndexJob, Repository, WebhookDelivery


@pytest.fixture(autouse=True)
def _clean_ledger(engine):
    def wipe():
        with Session(engine) as s:
            s.execute(text("DELETE FROM webhook_deliveries WHERE delivery_id LIKE 'd-%' OR delivery_id LIKE 'r-%'"))
            s.commit()
    wipe()
    yield
    wipe()


@pytest.fixture()
def factory(engine):
    return lambda: Session(engine)


@pytest.fixture()
def repo(db, make_repo):
    rid = make_repo()
    db.commit()
    return rid


def _jobs(db, repo_id):
    db.expire_all()
    return list(db.scalars(select(IndexJob).where(IndexJob.repo_id == repo_id).order_by(IndexJob.created_at)))


def test_enqueue_coalesces_and_keeps_the_newest_target(db, repo):
    a = queue.enqueue(db, repo, "INCREMENTAL", target_sha="a" * 40, payload={"d": 1})
    b = queue.enqueue(db, repo, "INCREMENTAL", target_sha="b" * 40, payload={"e": 2})
    db.commit()
    assert a == b
    (job,) = _jobs(db, repo)
    assert job.target_sha == "b" * 40 and job.payload == {"d": 1, "e": 2}
    queue.enqueue(db, repo, "INCREMENTAL", lane="PR:7")                      # another lane is independent
    db.commit()
    assert len(_jobs(db, repo)) == 2


def test_full_supersedes_a_queued_incremental(db, repo):
    queue.enqueue(db, repo, "INCREMENTAL")
    queue.enqueue(db, repo, "FULL")
    db.commit()
    assert sorted(j.status for j in _jobs(db, repo)) == ["QUEUED", "SUPERSEDED"]


def test_claim_is_exclusive_per_lane_and_a_push_during_a_job_is_not_lost(db, repo, factory):
    queue.enqueue(db, repo, "INCREMENTAL", target_sha="a" * 40)
    db.commit()
    c1 = queue.claim(db, "w1")
    assert c1 and c1.fence == 1 and c1.attempts == 1
    queue.enqueue(db, repo, "INCREMENTAL", target_sha="b" * 40)              # arrives mid-job: coalesces into ONE queued job
    db.commit()
    assert queue.claim(db, "w2") is None                                     # same lane is busy
    assert queue.finish(db, c1, "SUCCEEDED")
    c2 = queue.claim(db, "w2")
    assert c2 and c2.target_sha == "b" * 40


def test_concurrent_claims_give_each_job_to_exactly_one_worker(db, engine, make_repo):
    repos = [make_repo() for _ in range(6)]
    for r in repos:
        queue.enqueue(db, r, "INCREMENTAL")
    db.commit()
    barrier = threading.Barrier(12)

    def go(i):
        with Session(engine) as s:
            barrier.wait()
            c = queue.claim(s, f"w{i}")
            return c.job_id if c else None

    with ThreadPoolExecutor(12) as pool:
        got = [g for g in pool.map(go, range(12)) if g]
    mine = {j.job_id for r in repos for j in _jobs(db, r)}
    assert len(got) == len(set(got)) and set(got) <= mine
    assert len([g for g in got if g in mine]) == 6


def test_expired_lease_is_requeued_and_the_old_worker_is_fenced_out(db, repo):
    queue.enqueue(db, repo, "INCREMENTAL")
    db.commit()
    old = queue.claim(db, "w-old", lease_seconds=0.2)
    assert queue.verify_lease(db, old)
    db.commit()
    time.sleep(0.35)
    assert not queue.verify_lease(db, old), "an expired worker must not be able to publish"
    db.rollback()
    assert queue.reap_expired(db, backoff_base=0) == 1
    new = queue.claim(db, "w-new")
    assert new and new.fence == old.fence + 1 and new.attempts == 2
    assert not queue.verify_lease(db, old), "the reclaimed job belongs to the new worker"
    assert not queue.heartbeat(db, old)
    assert not queue.finish(db, old, "SUCCEEDED"), "a stale worker cannot overwrite the new owner's state"
    db.rollback()
    assert queue.verify_lease(db, new)
    db.rollback()


def test_heartbeat_keeps_a_slow_job_alive_and_attempts_are_bounded(db, repo, factory):
    queue.enqueue(db, repo, "INCREMENTAL", max_attempts=2)
    db.commit()
    seen = {}

    def slow(claim):
        time.sleep(0.9)                                   # longer than the lease: only the heartbeat keeps it
        seen["ok"] = queue.verify_lease(db, claim)
        db.rollback()

    assert run_once("w", {"INCREMENTAL": slow}, lease_seconds=0.4, session_factory=factory) == "SUCCEEDED"
    assert seen["ok"]
    queue.enqueue(db, repo, "INCREMENTAL", max_attempts=2)
    db.commit()

    def boom(claim):
        raise RuntimeError("nope")

    assert run_once("w", {"INCREMENTAL": boom}, session_factory=factory, backoff_base=0) == "QUEUED"
    assert run_once("w", {"INCREMENTAL": boom}, session_factory=factory, backoff_base=0) == "FAILED"
    assert _jobs(db, repo)[-1].status == "FAILED" and "nope" in _jobs(db, repo)[-1].last_error


def test_worker_that_loses_the_lease_stops_quietly(db, repo, factory):
    queue.enqueue(db, repo, "INCREMENTAL")
    db.commit()

    def lose(claim):
        raise LeaseLost()

    assert run_once("w", {"INCREMENTAL": lose}, session_factory=factory) == "LOST"


# ---- webhooks

SECRET = "s3cret"


def _body(payload):
    return json.dumps(payload).encode()


def _sig(body, secret=SECRET):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _repo_row(db, repo):
    row = db.get(Repository, repo)
    row.default_branch = "main"
    db.commit()
    return row


def test_signature_verification():
    body = b'{"a":1}'
    assert webhooks.verify_signature(SECRET, body, _sig(body))
    assert not webhooks.verify_signature(SECRET, body, _sig(body, "other"))
    assert not webhooks.verify_signature(SECRET, body, None)
    assert not webhooks.verify_signature(SECRET, body, "sha1=" + "0" * 40)
    assert not webhooks.verify_signature("", body, _sig(body, ""))              # no secret configured: nothing is valid


def _deliver(db, did, repo_row, **kw):
    payload = {"ref": "refs/heads/main", "after": "c" * 40, "repository": {"id": repo_row.github_repo_id}, **kw}
    body = _body(payload)
    return webhooks.handle_delivery(db, delivery_id=did, event="push", body=body, payload=payload)


def test_ledger_and_enqueue_are_atomic_and_redelivery_is_idempotent(db, repo):
    row = _repo_row(db, repo)
    r1 = _deliver(db, "d-1", row)
    assert r1["status"] == "enqueued"
    assert _deliver(db, "d-1", row)["status"] == "duplicate"
    assert len(_jobs(db, repo)) == 1
    d = db.get(WebhookDelivery, "d-1")
    assert d.outcome == "ENQUEUED" and str(d.job_id) == r1["job_id"]


def test_failure_after_ledger_insert_leaves_no_ledger_row(db, repo, monkeypatch):
    row = _repo_row(db, repo)

    def explode(*a, **k):
        raise RuntimeError("enqueue failed")

    monkeypatch.setattr(queue, "enqueue", explode)
    with pytest.raises(RuntimeError):
        _deliver(db, "d-fail", row)
    db.rollback()
    assert db.get(WebhookDelivery, "d-fail") is None, "ledger row must roll back with the failed enqueue"
    monkeypatch.undo()
    assert _deliver(db, "d-fail", row)["status"] == "enqueued", "GitHub's redelivery must be accepted"


def test_untracked_branch_deleted_branch_unknown_repo_and_ping(db, repo):
    row = _repo_row(db, repo)
    assert _deliver(db, "d-a", row, ref="refs/heads/feature")["status"] == "ignored_untracked_branch"
    assert _deliver(db, "d-b", row, deleted=True)["status"] == "ignored_branch_deleted"
    p = {"repository": {"id": 123}, "ref": "refs/heads/main", "after": "d" * 40}
    assert webhooks.handle_delivery(db, delivery_id="d-c", event="push", body=_body(p), payload=p)["status"] == "unknown_repo"
    assert webhooks.handle_delivery(db, delivery_id="d-d", event="ping", body=b"{}", payload={})["status"] == "ping"
    assert _jobs(db, repo) == []
    row.tracked_branch = "release"
    db.commit()
    assert _deliver(db, "d-e", row, ref="refs/heads/release")["status"] == "enqueued"


def test_out_of_order_deliveries_coalesce_to_one_job_that_syncs_the_tip(db, repo):
    row = _repo_row(db, repo)
    _deliver(db, "d-new", row, after="b" * 40)
    _deliver(db, "d-old", row, after="a" * 40)                                  # arrives late
    (job,) = _jobs(db, repo)
    assert job.kind == "INCREMENTAL" and job.status == "QUEUED"                # the payload sha is a hint only


def test_webhook_route_rejects_bad_signature_and_oversize_and_missing_secret(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    body = b"{}"
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    assert c.post("/api/webhooks/github", content=body).status_code == 503
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    h = {"x-github-delivery": "r-1", "x-github-event": "ping"}
    assert c.post("/api/webhooks/github", content=body, headers=h).status_code == 401
    assert c.post("/api/webhooks/github", content=body, headers={**h, "x-hub-signature-256": _sig(body, "bad")}).status_code == 401
    big = b" " * (webhooks.MAX_BODY_BYTES + 1)
    assert c.post("/api/webhooks/github", content=big, headers={**h, "x-hub-signature-256": _sig(big)}).status_code == 413
    ok = c.post("/api/webhooks/github", content=body, headers={**h, "x-hub-signature-256": _sig(body), "x-github-delivery": f"r-{time.time()}"})
    assert ok.status_code == 202 and ok.json()["status"] == "ping"
