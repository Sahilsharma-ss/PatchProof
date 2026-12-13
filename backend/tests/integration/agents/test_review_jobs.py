"""
Review jobs (docs/33) on a real pull request layer and the real queue (local test database): the AGENT_REVIEW handler running the
Logic Agent through the orchestrator, the review policy, lease fencing of every authoritative write, cancellation of spend, the
reaper's settlement of abandoned reviews, the worker's handling of review failures, the post-overlay enqueue and the sweep.

The model is scripted (ScriptedProvider priced as the configured default model, so the default limits apply): no API calls.
"""
from __future__ import annotations

import functools

import pytest
from sqlalchemy import text

from app.agents.core.contracts import RunStatus
from app.agents.core.errors import ConfigurationError
from app.agents.llm.fake import ScriptedProvider, scripted_turn
from app.agents.orchestration import jobs
from app.agents.usage.store import FencedReviewStore
from app.indexing import queue
from app.indexing.worker import run_once
from tests.integration.agents.test_logic_agent_db import FRACTION_PR, scripted_investigation
from tests.integration.retrieval.test_pr_retrieval import set_main_generation

ON = jobs.ReviewSettings(auto_review=True, enqueue_delay_seconds=0, sweep_grace_seconds=0)
REVIEW = queue.REVIEW_KIND
MODEL = "claude-opus-5-5"                       # has a price, so the default cost limits are enforced as in production


# ---------------------------------------------------------------------------------------------------- helpers

def set_state(w, n, head, *, state="OPEN", draft=False):
    with w.sf() as s:
        s.execute(text("""INSERT INTO pr_states (repo_id, pr_number, state, is_draft, head_sha) VALUES (:r, :n, :s, :d, :h)
                          ON CONFLICT (repo_id, pr_number) DO UPDATE SET state = EXCLUDED.state, is_draft = EXCLUDED.is_draft,
                                                                        head_sha = EXCLUDED.head_sha"""),
                  {"r": w.repo_id, "n": n, "s": state, "d": draft, "h": head})
        s.commit()


def claim_review(w, n, head, lease=60):
    with w.sf() as s:
        jobs.enqueue_review(s, w.repo_id, n, head, settings=ON, source="test")
        s.commit()
        return claim_next(w, lease)


def claim_next(w, lease=60):
    with w.sf() as s:
        c = queue.claim(s, "test-worker", lease_seconds=lease, kinds=[REVIEW])
    assert c is not None and c.repo_id == w.repo_id, c
    return c


def finish(w, c, status="SUCCEEDED"):
    with w.sf() as s:
        queue.finish(s, c, status)


def expire(w, c):
    with w.sf() as s:
        s.execute(text("UPDATE index_jobs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE job_id = :j"),
                  {"j": c.job_id})
        s.commit()


def provider(script):
    return ScriptedProvider(script, model=MODEL, max_tokens=500)


def run(w, c, script=None, *, prov=None, settings=ON):
    p = prov or provider(script)
    return jobs.handle_agent_review(c, provider_factory=lambda: p, session_factory=w.sf, settings=settings)


def boom():
    raise AssertionError("the provider must not be created when the review is skipped")


CLEAN = [scripted_turn(tool_calls=[("submit_review", {"summary": "No logic problems found.", "findings": []})], model=MODEL)]


def reviews(w, n):
    with w.sf() as s:
        return s.execute(text("""SELECT review_id, status, status_reason, trigger, head_sha, job_id, job_fence, llm_calls
                                 FROM agent_reviews WHERE repo_id = :r AND pr_number = :n ORDER BY created_at"""),
                         {"r": w.repo_id, "n": n}).all()


def scalar(w, sql, **p):
    with w.sf() as s:
        return s.execute(text(sql), p).scalar()


def job(w, job_id):
    with w.sf() as s:
        return s.execute(text("SELECT status, attempts, fence, last_error FROM index_jobs WHERE job_id = :j"), {"j": job_id}).one()


# ---------------------------------------------------------------------------------------------------- schema

def test_migration_0018_is_applied_locally(prw):
    with prw.sf() as s:
        assert jobs.available(s)
        assert s.execute(text("SELECT count(*) FROM information_schema.columns WHERE table_name = 'agent_reviews' "
                              "AND column_name IN ('job_id', 'job_fence')")).scalar() == 2
        assert "AGENT_REVIEW" in s.execute(text("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                                                "WHERE conname = 'index_jobs_kind_check'")).scalar()


# ---------------------------------------------------------------------------------------------------- the handler

def test_job_runs_the_logic_agent_and_publishes_under_its_lease(prw):
    head2 = prw.make_pr(2, files=FRACTION_PR, deleted=[])
    set_state(prw, 2, head2)
    c = claim_review(prw, 2, head2)
    assert run(prw, c, scripted_investigation({})) == "COMPLETED"
    finish(prw, c)

    [r] = reviews(prw, 2)
    assert (r.status, r.trigger, r.head_sha, r.job_id, r.job_fence, r.llm_calls) == ("COMPLETED", "WEBHOOK", head2, c.job_id, c.fence, 3)
    assert scalar(prw, "SELECT count(*) FROM agent_findings WHERE review_id = :r AND status = 'SUSPECTED'", r=r.review_id) == 1
    assert scalar(prw, "SELECT status FROM agent_runs WHERE review_id = :r", r=r.review_id) == "COMPLETED"

    c2 = claim_review(prw, 2, head2)                       # the same head again (e.g. a base-only rebuild): not reviewed
    assert jobs.handle_agent_review(c2, provider_factory=boom, session_factory=prw.sf, settings=ON) == "ALREADY_REVIEWED"
    finish(prw, c2)
    assert len(reviews(prw, 2)) == 1


def test_policy_skips_create_no_review_and_no_provider(prw):
    def outcome(n=1, head=None):
        c = claim_review(prw, n, head or prw.head1)
        try:
            return jobs.handle_agent_review(c, provider_factory=boom, session_factory=prw.sf, settings=ON)
        finally:
            finish(prw, c)

    assert outcome() == "PR_STATE_UNKNOWN"
    set_state(prw, 1, prw.head1, draft=True)
    assert outcome() == "DRAFT"
    set_state(prw, 1, prw.head1, state="CLOSED")
    assert outcome() == "PR_CLOSED"
    set_state(prw, 1, "e" * 40)                            # the webhook reported a newer head than the layer's
    assert outcome() == "HEAD_MOVED"
    assert outcome(n=9) == "NO_LAYER"
    set_state(prw, 1, prw.head1)
    set_main_generation(prw, +1)                           # MAIN moved: the layer is stale until rebuilt
    try:
        assert outcome() == "LAYER_NOT_CURRENT"
    finally:
        set_main_generation(prw, -1)
    assert reviews(prw, 1) == [] and reviews(prw, 9) == []


def test_a_worker_that_lost_its_lease_cannot_publish_and_the_next_one_can(prw):
    head2 = prw.make_pr(2, files=FRACTION_PR, deleted=[])
    set_state(prw, 2, head2)
    a = claim_review(prw, 2, head2)
    script = scripted_investigation({})
    last = script[-1]

    def expire_then_submit(req):                          # the lease expires; the heartbeat has not noticed yet
        expire(prw, a)
        return last(req)
    script[-1] = expire_then_submit

    with pytest.raises(queue.LeaseLost):
        run(prw, a, script)
    [ra] = reviews(prw, 2)
    assert ra.status == "RUNNING"                          # its COMPLETED status was refused
    assert ra.llm_calls == 3                               # ... but the money spent is recorded
    assert scalar(prw, "SELECT count(*) FROM agent_findings WHERE review_id = :r", r=ra.review_id) == 0
    assert scalar(prw, "SELECT status FROM agent_runs WHERE review_id = :r", r=ra.review_id) == "RUNNING"

    with prw.sf() as s:
        assert queue.reap_expired(s, backoff_base=0) >= 1
    [ra] = reviews(prw, 2)
    assert (ra.status, ra.status_reason) == ("FAILED", "WORKER_LOST")
    assert job(prw, a.job_id).status == "QUEUED"           # one more attempt (REVIEW_JOB_MAX_ATTEMPTS = 2)
    with pytest.raises(queue.LeaseLost):                   # a late write from the lost worker is refused
        FencedReviewStore(prw.sf, a).finish_review(ra.review_id, RunStatus.COMPLETED)

    b = claim_next(prw)
    assert (b.job_id, b.fence) == (a.job_id, a.fence + 1)
    assert run(prw, b, scripted_investigation({})) == "COMPLETED"   # WORKER_LOST is retryable: the head is still owed a review
    ra, rb = reviews(prw, 2)
    assert (ra.status, rb.status, rb.job_fence) == ("FAILED", "COMPLETED", b.fence)
    assert scalar(prw, "SELECT count(*) FROM agent_findings WHERE review_id = :r", r=rb.review_id) == 1
    with pytest.raises(queue.LeaseLost):                   # the old fence cannot overwrite the new worker's result
        FencedReviewStore(prw.sf, a).finish_review(rb.review_id, RunStatus.FAILED, reason="LATE")
    finish(prw, b)
    assert reviews(prw, 2)[1].status == "COMPLETED"


def test_a_lost_lease_stops_further_llm_and_tool_calls(prw):
    set_state(prw, 1, prw.head1)
    c = claim_review(prw, 1, prw.head1)

    def turn1(req):
        expire(prw, c)
        c.lost.set()                                       # what the heartbeat does once it cannot extend the lease
        return scripted_turn(tool_calls=[("list_changed_symbols", {"offset": 0})], model=MODEL)

    p = provider([turn1] + CLEAN)
    with pytest.raises(queue.LeaseLost):
        run(prw, c, prov=p)
    assert len(p.requests) == 1                            # no second model call, and the tool call never ran
    [r] = reviews(prw, 1)
    assert scalar(prw, "SELECT count(*) FROM agent_tool_calls WHERE review_id = :r AND outcome = 'OK'", r=r.review_id) == 0


def test_the_reaper_keeps_a_review_published_before_the_lease_expired(prw):
    set_state(prw, 1, prw.head1)
    c = claim_review(prw, 1, prw.head1)
    assert run(prw, c, CLEAN) == "COMPLETED"
    expire(prw, c)                                         # the worker died after publishing, before finishing the job
    with prw.sf() as s:
        queue.reap_expired(s, backoff_base=0)
    [r] = reviews(prw, 1)
    assert r.status == "COMPLETED"
    c2 = claim_next(prw)
    assert jobs.handle_agent_review(c2, provider_factory=boom, session_factory=prw.sf, settings=ON) == "ALREADY_REVIEWED"
    finish(prw, c2)


def test_a_handler_error_settles_its_review_before_the_retry(prw, monkeypatch):
    from app.agents.orchestration import review as orch
    set_state(prw, 1, prw.head1)
    c = claim_review(prw, 1, prw.head1)
    monkeypatch.setattr(orch, "build_initial_context", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bug")))
    with pytest.raises(RuntimeError):
        run(prw, c, CLEAN)
    [r] = reviews(prw, 1)
    assert (r.status, r.status_reason) == ("FAILED", "INTERNAL_ERROR")
    finish(prw, c, "FAILED")


# ---------------------------------------------------------------------------------------------------- free provider tier (docs/33 §6c)

INSTALL = 77001


@pytest.fixture()
def free_tier(prw, monkeypatch):
    """The provider is Gemini's free tier; the repository is public with an installation; nothing is opted in yet."""
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_BILLING", "free")
    with prw.sf() as s:
        s.execute(text("UPDATE repositories SET visibility = 'public', installation_id = :i WHERE repo_id = :r"),
                  {"i": INSTALL, "r": prw.repo_id})
        s.commit()
    set_state(prw, 1, prw.head1)
    return prw


def github_says(w, *, private=False, repo_id=None, calls=None):
    def fetch(installation_id, github_repo_id, number):
        if calls is not None:
            calls.append((installation_id, github_repo_id, number))
        base = {"id": w.gid if repo_id is None else repo_id}
        if private is not None:
            base["private"] = private
        return {"number": number, "state": "open", "base": {"repo": base}}
    return fetch


def github_down(*a):
    from app.services.github_pulls import GitHubUnavailable
    raise GitHubUnavailable("timeout")


def opted(w, **kw):
    return jobs.ReviewSettings(**{**ON.__dict__, "free_tier_repos": frozenset({w.gid}), **kw})


def free_outcome(w, settings, fetch):
    from app.agents.llm import factory
    c = claim_review(w, 1, w.head1)
    real = factory.create_provider
    factory.create_provider = lambda *a, **kw: boom()        # the configured (free-tier) provider must never be built
    try:
        return jobs.handle_agent_review(c, session_factory=w.sf, settings=settings, github_fetch=fetch)
    finally:
        factory.create_provider = real
        finish(w, c)


def set_visibility(w, value):
    with w.sf() as s:
        s.execute(text("UPDATE repositories SET visibility = :v WHERE repo_id = :r"), {"v": value, "r": w.repo_id})
        s.commit()


def test_free_tier_is_refused_unless_the_repository_is_opted_in_and_public_on_github(free_tier):
    w = free_tier
    assert free_outcome(w, ON, github_says(w)) == jobs.FREE_TIER_REFUSED                         # not opted in
    assert free_outcome(w, opted(w, free_tier_repos=frozenset({w.gid + 1})), github_says(w)) == jobs.FREE_TIER_REFUSED
    assert free_outcome(w, opted(w), github_says(w, private=True)) == jobs.FREE_TIER_REFUSED      # private on GitHub now
    assert free_outcome(w, opted(w), github_says(w, private=None)) == jobs.FREE_TIER_REFUSED      # GitHub did not say
    assert free_outcome(w, opted(w), github_says(w, repo_id=w.gid + 1)) == jobs.FREE_TIER_REFUSED  # about another repository
    assert free_outcome(w, opted(w), github_down) == jobs.FREE_TIER_REFUSED                       # could not confirm
    for stored in ("private", None):                                                              # stored visibility not public
        set_visibility(w, stored)
        assert free_outcome(w, opted(w), github_says(w)) == jobs.FREE_TIER_REFUSED
    assert reviews(w, 1) == []                                                                    # nothing reached a provider


def test_an_opted_in_public_repository_runs_on_the_free_tier(free_tier, monkeypatch):
    from app.agents.llm import factory
    w = free_tier
    made, calls = [], []
    monkeypatch.setattr(factory, "create_provider", lambda *a, **kw: made.append(kw) or provider(CLEAN))
    c = claim_review(w, 1, w.head1)
    assert jobs.handle_agent_review(c, session_factory=w.sf, settings=opted(w), github_fetch=github_says(w, calls=calls)) == "COMPLETED"
    finish(w, c)
    assert made == [{"allow_free_tier": True}]
    assert calls == [(INSTALL, w.gid, 1)]                     # confirmed with GitHub for this repository and pull request
    assert [r.status for r in reviews(w, 1)] == ["COMPLETED"]


def test_a_paid_provider_never_consults_the_free_tier_gate(prw, monkeypatch):
    from app.agents.llm import factory
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_BILLING", "paid")
    made = []
    monkeypatch.setattr(factory, "create_provider", lambda *a, **kw: made.append(kw) or provider(CLEAN))
    set_state(prw, 1, prw.head1)
    c = claim_review(prw, 1, prw.head1)
    assert jobs.handle_agent_review(c, session_factory=prw.sf, settings=ON, github_fetch=github_down) == "COMPLETED"
    finish(prw, c)
    assert made == [{"allow_free_tier": False}]


def test_free_tier_settings_are_repository_ids_only():
    assert jobs.ReviewSettings.from_env({}).free_tier_repos == frozenset()
    assert jobs.ReviewSettings.from_env({"REVIEW_FREE_TIER_REPOS": " 12, 34 ,"}).free_tier_repos == frozenset({12, 34})
    for bad in ("owner/citymatch", "-5", "0", "1.5"):
        with pytest.raises(ConfigurationError):
            jobs.ReviewSettings.from_env({"REVIEW_FREE_TIER_REPOS": bad})
    assert jobs.free_tier_configured({"LLM_PROVIDER": "gemini", "GEMINI_BILLING": "free"})
    assert not jobs.free_tier_configured({"LLM_PROVIDER": "gemini"})
    assert not jobs.free_tier_configured({"LLM_PROVIDER": "claude", "GEMINI_BILLING": "free"})


def test_the_gemini_provider_still_refuses_the_free_tier_without_the_gate(monkeypatch):
    from app.agents.llm.factory import create_provider
    from app.agents.llm.config import LLMSettings
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GEMINI_BILLING", "free")
    monkeypatch.setenv("GEMINI_FREE_TIER_DATA_USE_OK", "yes")
    settings = LLMSettings(provider="gemini", model="gemini-3.5-flash-lite", effort="low")
    with pytest.raises(ConfigurationError):
        create_provider(settings)
    assert create_provider(settings, allow_free_tier=True).model == "gemini-3.5-flash-lite"


# ---------------------------------------------------------------------------------------------------- the worker

def test_a_configuration_error_fails_the_job_once_without_degrading_the_index(prw):
    set_state(prw, 1, prw.head1)
    with prw.sf() as s:
        jobs.enqueue_review(s, prw.repo_id, 1, prw.head1, settings=ON, source="test")
        s.commit()
    health = scalar(prw, "SELECT index_health FROM repositories WHERE repo_id = :r", r=prw.repo_id)

    def no_provider():
        raise ConfigurationError("GEMINI_BILLING=free is refused here")
    handler = functools.partial(jobs.handle_agent_review, provider_factory=no_provider, session_factory=prw.sf, settings=ON)
    assert run_once("test-worker", {REVIEW: handler}, kinds=[REVIEW], session_factory=prw.sf) == "FAILED"
    with prw.sf() as s:
        st = s.execute(text("SELECT status, attempts FROM index_jobs WHERE repo_id = :r AND kind = :k"),
                       {"r": prw.repo_id, "k": REVIEW}).one()
        assert (st.status, st.attempts) == ("FAILED", 1)  # not retried
        assert jobs.review_decision(s, prw.repo_id, 1, prw.head1, max_attempts_per_head=3) == "JOB_FAILED"
    assert scalar(prw, "SELECT index_health FROM repositories WHERE repo_id = :r", r=prw.repo_id) == health
    assert reviews(prw, 1) == []


def test_review_and_indexing_workers_claim_separate_kinds(prw):
    with prw.sf() as s:
        queue.enqueue(s, prw.repo_id, "INCREMENTAL")
        jobs.enqueue_review(s, prw.repo_id, 1, prw.head1, settings=ON, source="test")
        s.commit()
    seen = []
    handlers = {k: (lambda c: seen.append(c.kind)) for k in queue.KINDS}
    assert run_once("review-worker", handlers, kinds=[REVIEW], session_factory=prw.sf) == "SUCCEEDED"
    assert run_once("review-worker", handlers, kinds=[REVIEW], session_factory=prw.sf) is None
    assert run_once("index-worker", handlers, kinds=queue.INDEXING_KINDS, session_factory=prw.sf) == "SUCCEEDED"
    assert seen == [REVIEW, "INCREMENTAL"]


# ---------------------------------------------------------------------------------------------------- enqueue and sweep

def lane_jobs(w, n, status="QUEUED"):
    with w.sf() as s:
        return s.execute(text("SELECT job_id, target_sha, max_attempts, payload FROM index_jobs WHERE repo_id = :r AND lane = :l "
                              "AND kind = :k AND status = :s"), {"r": w.repo_id, "l": jobs.lane(n), "k": REVIEW, "s": status}).all()


def test_post_overlay_enqueue_follows_the_policy(prw):
    off = jobs.ReviewSettings()
    enq = functools.partial(jobs.maybe_enqueue_after_overlay, prw.repo_id, 1, prw.head1, session_factory=prw.sf)
    assert enq(settings=off) == "DISABLED"
    assert enq(settings=ON) == "PR_STATE_UNKNOWN"
    set_state(prw, 1, prw.head1, draft=True)
    assert enq(settings=ON) == "DRAFT"
    assert lane_jobs(prw, 1) == []
    set_state(prw, 1, prw.head1)
    assert enq(settings=ON) == "ENQUEUED"
    assert enq(settings=ON) == "ENQUEUED"                  # coalesces: still one queued job
    [j] = lane_jobs(prw, 1)
    assert (j.target_sha, j.max_attempts, j.payload["trigger"]) == (prw.head1, 2, "WEBHOOK")

    c = claim_next(prw)
    assert run(prw, c, CLEAN) == "COMPLETED"
    finish(prw, c)
    assert enq(settings=ON) == "ALREADY_REVIEWED"          # a base-only rebuild at the same head enqueues nothing


def test_a_failed_enqueue_never_fails_the_overlay_and_the_sweep_recovers_it(prw, monkeypatch):
    set_state(prw, 1, prw.head1)
    real = jobs.enqueue_review
    monkeypatch.setattr(jobs, "enqueue_review", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database blip")))
    assert jobs.maybe_enqueue_after_overlay(prw.repo_id, 1, prw.head1, session_factory=prw.sf, settings=ON) == "ENQUEUE_FAILED"
    assert lane_jobs(prw, 1) == []
    monkeypatch.setattr(jobs, "enqueue_review", real)

    assert jobs.sweep(session_factory=prw.sf, settings=jobs.ReviewSettings()) == 0      # AUTO_REVIEW off: the sweep is idle
    late = jobs.ReviewSettings(auto_review=True, enqueue_delay_seconds=0, sweep_grace_seconds=3600)
    jobs.sweep(session_factory=prw.sf, settings=late)
    assert lane_jobs(prw, 1) == []                          # inside the grace period the normal path gets its chance
    jobs.sweep(session_factory=prw.sf, settings=ON)
    assert len(lane_jobs(prw, 1)) == 1
    jobs.sweep(session_factory=prw.sf, settings=ON)
    assert len(lane_jobs(prw, 1)) == 1                      # a queued job is not enqueued twice

    c = claim_next(prw)
    assert run(prw, c, CLEAN) == "COMPLETED"
    finish(prw, c)
    jobs.sweep(session_factory=prw.sf, settings=ON)
    assert lane_jobs(prw, 1) == []                          # reviewed: nothing more is owed


def test_the_sweep_skips_drafts_and_closed_pull_requests(prw):
    set_state(prw, 1, prw.head1, draft=True)
    jobs.sweep(session_factory=prw.sf, settings=ON)
    set_state(prw, 1, prw.head1, state="CLOSED")
    jobs.sweep(session_factory=prw.sf, settings=ON)
    assert lane_jobs(prw, 1) == []
