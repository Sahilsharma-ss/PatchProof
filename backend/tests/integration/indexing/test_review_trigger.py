"""
docs/33: the PR_OVERLAY handler queues a review once the layer is READY (when AUTO_REVIEW is on), never fails the overlay
because of it, and cancels queued reviews when the pull request closes; webhooks record pull request state (draft, open/closed,
head) for the review policy, in the delivery's transaction, without letting an older delivery overwrite a newer state.
"""
import contextlib
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.indexing import engine as eng
from app.indexing import queue, webhooks
from database.models import Repository

from .harness import commit_all
from .test_s6_handlers import claim_pr, wired  # noqa: F401  (fixture)
from .test_s6_overlay import clone_tree, indexed, make_tree, pr_snapshot, repo, sf, write  # noqa: F401  (fixtures)

_RUN = uuid.uuid4().hex[:8]
HEAD = "d" * 40


@pytest.fixture(autouse=True)
def _clean_ledger(engine):
    yield
    with Session(engine) as s:
        s.execute(text("DELETE FROM webhook_deliveries WHERE delivery_id LIKE :p"), {"p": f"{_RUN}-%"})
        s.commit()


def set_state(db, repo, n, head=HEAD, *, draft=False, state="OPEN"):
    db.execute(text("""INSERT INTO pr_states (repo_id, pr_number, state, is_draft, head_sha) VALUES (:r, :n, :s, :d, :h)
                       ON CONFLICT (repo_id, pr_number) DO UPDATE SET state = EXCLUDED.state, is_draft = EXCLUDED.is_draft,
                                                                     head_sha = EXCLUDED.head_sha"""),
               {"r": repo, "n": n, "s": state, "d": draft, "h": head})
    db.commit()


def review_jobs(db, repo, n=5, status=None):
    db.rollback()
    return db.execute(text("""SELECT status, target_sha, last_error FROM index_jobs WHERE repo_id = :r AND lane = :l AND kind = :k
                              AND (CAST(:s AS text) IS NULL OR status = :s) ORDER BY created_at"""),
                      {"r": repo, "l": f"REVIEW:{n}", "k": queue.REVIEW_KIND, "s": status}).all()


@pytest.fixture()
def pr_tree(indexed, tmp_path, monkeypatch):
    pr = clone_tree(indexed, tmp_path / "pr")
    write(pr, {"new.py": "def n():\n    return 1\n"})
    commit_all(pr)
    monkeypatch.setattr(eng, "_sync_pr", lambda claim, number: contextlib.nullcontext((pr, HEAD)))
    monkeypatch.setenv("REVIEW_ENQUEUE_DELAY_SECONDS", "0")
    return pr


def test_a_ready_layer_queues_its_review_when_enabled(db, repo, pr_tree, wired, monkeypatch):
    monkeypatch.setenv("AUTO_REVIEW", "1")
    set_state(db, repo, 5)
    eng.handle_pr_overlay(claim_pr(db, repo, 5))
    assert pr_snapshot(db, repo, 5) is not None
    [j] = review_jobs(db, repo)
    assert (j.status, j.target_sha) == ("QUEUED", HEAD)


def test_no_review_when_disabled_or_draft(db, repo, pr_tree, wired, monkeypatch):
    monkeypatch.delenv("AUTO_REVIEW", raising=False)
    set_state(db, repo, 5)
    eng.handle_pr_overlay(claim_pr(db, repo, 5))
    assert review_jobs(db, repo) == []
    monkeypatch.setenv("AUTO_REVIEW", "1")
    set_state(db, repo, 5, draft=True)
    eng.handle_pr_overlay(claim_pr(db, repo, 5))
    assert pr_snapshot(db, repo, 5) is not None and review_jobs(db, repo) == []


def test_a_failing_enqueue_does_not_fail_the_overlay(db, repo, pr_tree, wired, monkeypatch):
    from app.agents.orchestration import jobs
    monkeypatch.setenv("AUTO_REVIEW", "1")
    set_state(db, repo, 5)
    monkeypatch.setattr(jobs, "enqueue_review", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database blip")))
    eng.handle_pr_overlay(claim_pr(db, repo, 5))                  # does not raise: the overlay job succeeds
    assert pr_snapshot(db, repo, 5) is not None
    assert review_jobs(db, repo) == []                            # the review sweep picks it up (test_review_jobs)


def test_closing_cancels_the_queued_review(db, repo, pr_tree, wired, monkeypatch):
    monkeypatch.setenv("AUTO_REVIEW", "1")
    set_state(db, repo, 5)
    eng.handle_pr_overlay(claim_pr(db, repo, 5))
    eng.handle_pr_overlay(claim_pr(db, repo, 5, "closed"))
    assert pr_snapshot(db, repo, 5) is None
    [j] = review_jobs(db, repo)
    assert j.status == "CANCELLED" and "closed" in j.last_error


# ---------------------------------------------------------------------------------------------------- webhooks: pr_states

def deliver(db, repo, did, action, *, number=5, draft=False, updated_at=None, head="c" * 40, state="open"):
    row = db.get(Repository, repo)
    row.default_branch = "main"
    db.commit()
    pr = {"number": number, "base": {"ref": "main"}, "head": {"sha": head}, "draft": draft, "state": state}
    if updated_at:
        pr["updated_at"] = updated_at
    payload = {"action": action, "number": number, "repository": {"id": row.github_repo_id}, "pull_request": pr}
    return webhooks.handle_delivery(db, delivery_id=f"{_RUN}-{did}", event="pull_request", body=json.dumps(payload).encode(),
                                    payload=payload)


def pr_state(db, repo, n=5):
    db.rollback()
    return db.execute(text("SELECT state, is_draft, head_sha, last_action FROM pr_states WHERE repo_id = :r AND pr_number = :n"),
                      {"r": repo, "n": n}).one()


def queue_review(db, repo, n=5):
    queue.enqueue(db, repo, queue.REVIEW_KIND, lane=f"REVIEW:{n}", payload={"pr_number": n})
    db.commit()


def test_webhooks_record_draft_state_and_ignore_older_deliveries(db, repo):
    assert deliver(db, repo, "s1", "opened", draft=True, updated_at="2026-12-13T10:00:00Z")["status"] == "enqueued_pr"
    assert pr_state(db, repo) == ("OPEN", True, "c" * 40, "opened")
    deliver(db, repo, "s2", "ready_for_review", updated_at="2026-12-13T10:05:00Z", head="e" * 40)
    assert pr_state(db, repo) == ("OPEN", False, "e" * 40, "ready_for_review")
    # a late delivery of an earlier conversion must not turn the ready PR back into a draft
    assert deliver(db, repo, "s3", "converted_to_draft", draft=True, updated_at="2026-12-13T10:01:00Z")["status"] == "pr_state_recorded"
    assert pr_state(db, repo)[1] is False
    queue_review(db, repo)
    deliver(db, repo, "s4", "converted_to_draft", draft=True, updated_at="2026-12-13T10:09:00Z")
    assert pr_state(db, repo)[1] is True
    assert [j.status for j in review_jobs(db, repo)] == ["CANCELLED"]
    assert deliver(db, repo, "s5", "opened", updated_at="not a date")["status"] == "enqueued_pr"    # a bad timestamp is ignored


def test_closing_records_the_state_and_cancels_a_queued_review(db, repo):
    deliver(db, repo, "c1", "opened")
    queue_review(db, repo)
    assert deliver(db, repo, "c2", "closed", state="closed")["status"] == "enqueued_pr_close"
    assert pr_state(db, repo)[0] == "CLOSED"
    assert [j.status for j in review_jobs(db, repo)] == ["CANCELLED"]
    deliver(db, repo, "c3", "reopened")
    assert pr_state(db, repo)[0] == "OPEN"
