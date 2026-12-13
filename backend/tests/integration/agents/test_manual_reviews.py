"""
Manual review requests and review status (docs/33, Stages 6-7) on a real pull request layer, the real queue and the real API
(local test database): OWNER-only authorization, one job for repeated and concurrent requests and for a request racing the
automatic trigger, GitHub verification of an older pull request (mocked GitHub), the MANUAL job (requester re-checked, user
budget, drafts, rerun, recovery after automatic attempts are exhausted, waiting for a layer rebuild), and findings of unfinished
or abandoned reviews kept out of the results.

The model is scripted (no API calls) and GitHub is replaced by a function (no network).
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from app.agents.orchestration import jobs, manual
from app.indexing import queue
from tests.integration.agents.test_logic_agent_db import FRACTION_PR, scripted_investigation
from tests.integration.agents.test_review_jobs import (CLEAN, MODEL, ON, boom, claim_next, finish, provider, reviews, scalar,
                                                       set_state)
from tests.integration.retrieval.helpers import add_user, delete_users, link
from tests.integration.retrieval.test_pr_retrieval import P, set_main_generation

REVIEW = queue.REVIEW_KIND


@pytest.fixture()
def mw(prw, engine, monkeypatch):
    """prw plus carol, a MEMBER of the repository; review settings and GitHub replaced for the API process."""
    from sqlalchemy.orm import Session
    carol = add_user(prw.db, "carol")
    link(prw.db, carol, prw.repo, "MEMBER")
    prw.db.commit()
    prw.carol = carol
    monkeypatch.setenv("AUTO_REVIEW", "true")
    monkeypatch.setenv("REVIEW_ENQUEUE_DELAY_SECONDS", "0")
    prw.github = {}

    def fake_fetch(installation_id, github_repo_id, number):
        from app.services.github_pulls import PullRequestNotFound
        prw.github.setdefault("calls", []).append((github_repo_id, number))
        if number not in prw.github:
            raise PullRequestNotFound()
        return prw.github[number]
    monkeypatch.setattr(manual, "_default_fetcher", fake_fetch)

    def login(user_id):
        from fastapi.testclient import TestClient
        from app.main import app
        from app.services import session_store
        from database.connection import SessionLocal
        from database.models.user import User
        with SessionLocal() as s:
            token = session_store.create_session(s, s.get(User, user_id))
            s.commit()
        c = TestClient(app)
        c.cookies.set("patchproof_session", token)
        return c
    prw.c_carol = login(carol)
    yield prw
    cleanup = Session(engine)
    delete_users(cleanup, [carol])
    cleanup.close()


def lane_jobs(w, n, statuses=("QUEUED", "RUNNING")):
    with w.sf() as s:
        return s.execute(text("""SELECT job_id, status, payload, target_sha, run_after <= clock_timestamp() AS due FROM index_jobs
                                 WHERE repo_id = :r AND lane = :l AND kind = :k AND status = ANY(:s) ORDER BY created_at"""),
                         {"r": w.repo_id, "l": jobs.lane(n), "k": REVIEW, "s": list(statuses)}).all()


def post(w, client, n=1, **body):
    return client.post(P(w, "reviews", n), json=body or None)


def run_job(w, c, script=CLEAN, settings=ON):
    """As the worker does: run the handler, then finish the job keeping the handler's outcome code."""
    p = provider(script)
    out = None
    try:
        out = jobs.handle_agent_review(c, provider_factory=lambda: p, session_factory=w.sf, settings=settings)
        return out
    finally:
        with w.sf() as s:
            queue.finish(s, c, "SUCCEEDED", outcome=out)


def gh_pr(w, n, head, *, state="open", draft=False, base_ref="main", repo_id=None):
    return {"number": n, "state": state, "draft": draft, "updated_at": "2026-12-13T10:00:00Z",
            "head": {"sha": head}, "base": {"ref": base_ref, "repo": {"id": repo_id or w.gid}}}


def tracked(w):
    return scalar(w, "SELECT COALESCE(tracked_branch, default_branch) FROM repositories WHERE repo_id = :r", r=w.repo_id)


# ---------------------------------------------------------------------------------------------------- authorization

def test_only_an_owner_can_request_a_review(mw):
    set_state(mw, 1, mw.head1)
    assert mw.c_anon.post(P(mw, "reviews")).status_code == 401
    assert post(mw, mw.c_bob).status_code == 404                     # not linked: the same 404 as an unknown repository
    r = post(mw, mw.c_carol)
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"
    assert lane_jobs(mw, 1) == []

    r = post(mw, mw.c_alice)
    assert r.status_code == 202, r.text
    [j] = lane_jobs(mw, 1)
    assert r.json()["job_id"] == str(j.job_id) and j.due
    assert j.payload["trigger"] == "MANUAL" and j.payload["requested_by"] == str(mw.alice) and j.payload["rerun"] is False

    st = mw.c_carol.get(P(mw, "review-status")).json()               # members see the status, without the button
    assert st["available"] and st["can_trigger"] is False and st["active_job"]["trigger"] == "MANUAL"
    assert mw.c_alice.get(P(mw, "review-status")).json()["can_trigger"] is True
    assert mw.c_bob.get(P(mw, "review-status")).status_code == 404


# ---------------------------------------------------------------------------------------------------- one job

def test_repeated_and_concurrent_requests_and_the_automatic_trigger_give_one_job(mw):
    set_state(mw, 1, mw.head1)
    ids = {post(mw, mw.c_alice).json()["job_id"] for _ in range(3)}
    assert len(ids) == 1 and len(lane_jobs(mw, 1)) == 1

    with mw.sf() as s:                                               # the automatic trigger arrives: the manual job stays
        jobs.enqueue_review(s, mw.repo_id, 1, mw.head1, settings=ON, source="overlay")
        s.commit()
    [j] = lane_jobs(mw, 1)
    assert j.payload["trigger"] == "MANUAL" and j.payload["requested_by"] == str(mw.alice)

    queue_ids = set()
    barrier = threading.Barrier(6)

    def request(i):
        barrier.wait()
        with mw.sf() as s:
            from app.retrieval import authorize_repository
            if i % 2:
                return str(manual.request_review(s, authorize_repository(s, mw.alice, mw.gid), 1, settings=ON)["job_id"])
            jobs.enqueue_review(s, mw.repo_id, 1, mw.head1, settings=ON, source="overlay")
            s.commit()
    with ThreadPoolExecutor(6) as ex:
        queue_ids |= {x for x in ex.map(request, range(6)) if x}
    assert queue_ids == ids and len(lane_jobs(mw, 1)) == 1
    assert lane_jobs(mw, 1)[0].payload["trigger"] == "MANUAL"


def test_a_request_takes_over_a_queued_automatic_job_and_a_running_job_is_returned(mw):
    set_state(mw, 1, mw.head1)
    slow = jobs.ReviewSettings(auto_review=True, enqueue_delay_seconds=3600)
    with mw.sf() as s:
        auto_id = jobs.enqueue_review(s, mw.repo_id, 1, mw.head1, settings=slow, source="overlay")
        s.commit()
    assert not lane_jobs(mw, 1)[0].due
    r = post(mw, mw.c_alice).json()
    [j] = lane_jobs(mw, 1)
    assert r["job_id"] == str(auto_id) and r["deduplicated"] and j.payload["trigger"] == "MANUAL" and j.due

    c = claim_next(mw)
    again = post(mw, mw.c_alice, rerun=True).json()                   # a click while it runs: that job, nothing new queued
    assert again == {**again, "job_id": str(c.job_id), "status": "RUNNING", "deduplicated": True}
    assert [x.status for x in lane_jobs(mw, 1)] == ["RUNNING"]
    st = mw.c_alice.get(P(mw, "review-status")).json()
    assert st["active_job"]["status"] == "RUNNING" and st["active_job"]["trigger"] == "MANUAL"
    assert run_job(mw, c) == "COMPLETED"
    [rv] = reviews(mw, 1)
    assert (rv.trigger, rv.status) == ("MANUAL", "COMPLETED")


# ---------------------------------------------------------------------------------------------------- older pull requests

def test_an_older_pull_request_is_verified_on_github_before_it_is_queued(mw):
    assert scalar(mw, "SELECT count(*) FROM pr_states WHERE repo_id = :r AND pr_number = 1", r=mw.repo_id) == 0
    r = post(mw, mw.c_alice)                                          # GitHub does not know it
    assert r.status_code == 404 and r.json()["code"] == "PR_NOT_FOUND" and lane_jobs(mw, 1) == []

    mw.github[1] = gh_pr(mw, 1, mw.head1, repo_id=mw.gid + 999)       # an answer about another repository is not trusted
    r = post(mw, mw.c_alice)
    assert r.status_code == 503 and r.json()["code"] == "GITHUB_UNAVAILABLE"
    assert scalar(mw, "SELECT count(*) FROM pr_states WHERE repo_id = :r AND pr_number = 1", r=mw.repo_id) == 0

    mw.github[1] = gh_pr(mw, 1, mw.head1, base_ref=tracked(mw))
    r = post(mw, mw.c_alice)
    assert r.status_code == 202 and r.json()["verified_on_github"] is True and r.json()["waiting_for_layer"] is False
    with mw.sf() as s:
        st = s.execute(text("SELECT state, is_draft, head_sha, last_action FROM pr_states WHERE repo_id = :r AND pr_number = 1"),
                       {"r": mw.repo_id}).one()
    assert tuple(st) == ("OPEN", False, mw.head1, "manual_verify")
    calls = len(mw.github["calls"])
    post(mw, mw.c_alice)                                              # the state is known now: GitHub is not asked again
    assert len(mw.github["calls"]) == calls and len(lane_jobs(mw, 1)) == 1


def test_a_closed_or_moved_pull_request_from_github(mw):
    mw.github[1] = gh_pr(mw, 1, mw.head1, state="closed", base_ref=tracked(mw))
    r = post(mw, mw.c_alice)
    assert r.status_code == 409 and r.json()["code"] == "PR_CLOSED" and lane_jobs(mw, 1) == []

    with mw.sf() as s:
        s.execute(text("DELETE FROM pr_states WHERE repo_id = :r"), {"r": mw.repo_id})
        s.commit()
    moved = "b" * 40                                                  # GitHub's head is newer than the layer: a build is queued
    mw.github[1] = gh_pr(mw, 1, moved, base_ref=tracked(mw))
    r = post(mw, mw.c_alice).json()
    assert r["waiting_for_layer"] and r["layer_build_queued"]
    assert scalar(mw, "SELECT count(*) FROM index_jobs WHERE repo_id = :r AND lane = 'PR:1' AND kind = 'PR_OVERLAY' "
                      "AND status = 'QUEUED' AND target_sha = :h", r=mw.repo_id, h=moved) == 1
    [j] = lane_jobs(mw, 1)
    assert j.target_sha == moved and not j.due


# ---------------------------------------------------------------------------------------------------- the MANUAL job

def test_manual_job_reviews_once_then_rerun_reviews_again(mw):
    set_state(mw, 1, mw.head1)
    post(mw, mw.c_alice)
    assert run_job(mw, claim_next(mw)) == "COMPLETED"
    [rv] = reviews(mw, 1)
    assert (rv.trigger, rv.head_sha) == ("MANUAL", mw.head1)
    assert scalar(mw, "SELECT triggered_by_user_id FROM agent_reviews WHERE review_id = :r", r=rv.review_id) == mw.alice

    r = post(mw, mw.c_alice)
    assert r.status_code == 409 and r.json() == {**r.json(), "code": "ALREADY_REVIEWED", "review_id": str(rv.review_id)}
    st = mw.c_alice.get(P(mw, "review-status")).json()
    assert st["reviewed"] and st["active_job"] is None and st["last_job"]["outcome"] == "COMPLETED"
    assert st["latest_review_for_head"]["review_id"] == str(rv.review_id) and st["latest_review_for_head"]["same_base"]
    assert st["current"] == {**st["current"], "head_sha": mw.head1, "layer_current": True, "behind_pr_head": False}

    assert post(mw, mw.c_alice, rerun=True).status_code == 202
    assert run_job(mw, claim_next(mw)) == "COMPLETED"
    assert [x.trigger for x in reviews(mw, 1)] == ["MANUAL", "MANUAL"]


def test_manual_recovery_after_automatic_attempts_are_exhausted_and_for_a_draft(mw):
    one = jobs.ReviewSettings(auto_review=True, enqueue_delay_seconds=0, max_attempts_per_head=1)
    set_state(mw, 1, mw.head1, draft=True)
    assert post(mw, mw.c_alice).status_code == 202                    # drafts are not reviewed automatically, but may be asked for
    assert run_job(mw, claim_next(mw)) == "COMPLETED"
    with mw.sf() as s:                                                # turn that review into an automatic attempt that never concluded
        s.execute(text("UPDATE agent_reviews SET trigger = 'WEBHOOK', status = 'INCOMPLETE', status_reason = 'STALE_SNAPSHOT' "
                       "WHERE repo_id = :r AND pr_number = 1"), {"r": mw.repo_id})
        s.commit()
    set_state(mw, 1, mw.head1)
    with mw.sf() as s:
        assert jobs.review_decision(s, mw.repo_id, 1, mw.head1, max_attempts_per_head=1) == "ATTEMPTS_EXHAUSTED"
        jobs.enqueue_review(s, mw.repo_id, 1, mw.head1, settings=one, source="sweep")
        s.commit()
    c = claim_next(mw)
    assert jobs.handle_agent_review(c, provider_factory=boom, session_factory=mw.sf, settings=one) == "ATTEMPTS_EXHAUSTED"
    finish(mw, c)

    r = post(mw, mw.c_alice)                                          # not a conclusive review: no rerun flag needed
    assert r.status_code == 202, r.text
    assert run_job(mw, claim_next(mw), settings=one) == "COMPLETED"
    assert [x.trigger for x in reviews(mw, 1)] == ["WEBHOOK", "MANUAL"]


def test_the_requester_is_checked_again_when_the_job_runs(mw):
    set_state(mw, 1, mw.head1)
    post(mw, mw.c_alice)
    with mw.sf() as s:
        s.execute(text("UPDATE user_repositories SET role = 'MEMBER' WHERE user_id = :u AND repo_id = :r"),
                  {"u": mw.alice, "r": mw.repo_id})
        s.commit()
    c = claim_next(mw)
    assert jobs.handle_agent_review(c, provider_factory=boom, session_factory=mw.sf, settings=ON) == "REQUESTER_NOT_AUTHORIZED"
    finish(mw, c)
    assert reviews(mw, 1) == []


def test_manual_job_waits_for_a_layer_being_rebuilt(mw):
    set_state(mw, 1, mw.head1)
    post(mw, mw.c_alice)
    set_main_generation(mw, 1)                                        # MAIN moved on: the layer is being rebuilt
    try:
        c = claim_next(mw)
        assert jobs.handle_agent_review(c, provider_factory=boom, session_factory=mw.sf, settings=ON) == "WAITING_FOR_LAYER"
        finish(mw, c)
        [j] = lane_jobs(mw, 1)
        assert j.status == "QUEUED" and not j.due and j.payload["trigger"] == "MANUAL" and j.payload["waits"] == 1
        st = mw.c_alice.get(P(mw, "review-status")).json()
        assert st["active_job"]["waiting_for_layer"] and st["current"]["layer_current"] is False
    finally:
        set_main_generation(mw, -1)


def test_manual_reviews_spend_the_requesters_budget(mw, monkeypatch):
    monkeypatch.setenv("PATCHPROOF_LIMIT_USER_LLM_CALLS", "1")
    set_state(mw, 1, mw.head1)
    post(mw, mw.c_alice)
    assert run_job(mw, claim_next(mw)) == "COMPLETED"                 # one call: within alice's limit
    post(mw, mw.c_alice, rerun=True)
    assert run_job(mw, claim_next(mw)) == "BUDGET_EXHAUSTED"          # alice has no calls left today
    with mw.sf() as s:                                                # an automatic review is not charged to her
        jobs.enqueue_review(s, mw.repo_id, 1, mw.head1, settings=ON, source="overlay")
        s.commit()
    c = claim_next(mw)
    assert run_job(mw, c) in ("ALREADY_REVIEWED", "COMPLETED")
    statuses = [(x.trigger, x.status) for x in reviews(mw, 1)]
    assert statuses[:2] == [("MANUAL", "COMPLETED"), ("MANUAL", "BUDGET_EXHAUSTED")]


# ---------------------------------------------------------------------------------------------------- findings are results only when final

def test_findings_of_unfinished_or_abandoned_reviews_are_not_results(mw):
    head2 = mw.make_pr(2, files=FRACTION_PR, deleted=[])
    set_state(mw, 2, head2)
    post(mw, mw.c_alice, n=2)
    assert run_job(mw, claim_next(mw), scripted_investigation({})) == "COMPLETED"
    [rv] = reviews(mw, 2)
    base = f"/api/repositories/{mw.gid}"

    def visible():
        f = mw.c_alice.get(f"{base}/findings", params={"pr_number": 2}).json()
        d = mw.c_alice.get(f"{base}/reviews/{rv.review_id}").json()
        listed = mw.c_alice.get(f"{base}/reviews", params={"pr_number": 2}).json()["items"][0]
        return f["total"], f["counts"]["SUSPECTED"], d["findings_final"], len(d["runs"][0]["findings"]), listed["runs"][0]["findings"]
    assert visible() == (1, 1, True, 1, 1)

    def set_review(status, reason=None):
        with mw.sf() as s:
            s.execute(text("UPDATE agent_reviews SET status = :s, status_reason = :x WHERE review_id = :r"),
                      {"s": status, "x": reason, "r": rv.review_id})
            s.commit()
    set_review("RUNNING")                                             # recorded run by run while the review is still running
    assert visible() == (0, 0, False, 0, None)
    detail = mw.c_alice.get(f"{base}/reviews/{rv.review_id}").json()
    assert "validated_findings" not in (detail["runs"][0]["result"] or {})
    set_review("INCOMPLETE", "LEASE_LOST")                            # abandoned
    assert visible() == (0, 0, False, 0, None)
    set_review("COMPLETED")
    assert visible() == (1, 1, True, 1, 1)
    me = mw.c_alice.get("/api/usage/me").json()
    assert me["findings"]["SUSPECTED"] >= 1


def test_the_worker_keeps_a_review_jobs_outcome_for_the_status(mw):
    from app.indexing.worker import run_once
    set_state(mw, 1, mw.head1)
    post(mw, mw.c_alice)
    p = provider(CLEAN)
    handler = lambda c: jobs.handle_agent_review(c, provider_factory=lambda: p, session_factory=mw.sf, settings=ON)  # noqa: E731
    assert run_once("review-worker", {REVIEW: handler}, kinds=[REVIEW], session_factory=mw.sf) == "SUCCEEDED"
    last = mw.c_alice.get(P(mw, "review-status")).json()["last_job"]
    assert (last["status"], last["outcome"], last["trigger"]) == ("SUCCEEDED", "COMPLETED", "MANUAL")
