"""
Review jobs (docs/33): run the review agents on a pull request layer through the durable index-job queue.

    PR_OVERLAY succeeded ──> maybe_enqueue_after_overlay ──> AGENT_REVIEW job (lane REVIEW:<n>) ──> handle_agent_review
                                (best effort, never fails       ▲                                     │ ReviewOrchestrator.run(
                                 the overlay job)                │                                     │   trigger=WEBHOOK,
                             sweep (review worker) ──────────────┘ what the best-effort enqueue missed │   FencedReviewStore,
                                                                                                       │   cancel on lease loss)

Nothing here is specific to the Logic Agent: the agents come from the registry (REVIEW_AGENTS), so Security / Test agents run
through the same job once registered.

Safety rules (docs/33, section 4):
  * a review's authoritative records are written only under the job's unexpired lease (FencedReviewStore);
  * the cancel check stops LLM and tool calls once the lease is lost;
  * unfinished reviews of a lost job are settled FAILED (reaper, or the next handler on the lane); a terminal one is kept;
  * a head gets at most one conclusive automatic review, and at most REVIEW_MAX_ATTEMPTS_PER_HEAD attempts in all.
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from typing import Callable, Mapping, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.agents.core.errors import ConfigurationError
from app.indexing import queue

logger = logging.getLogger("patchproof.review_jobs")

REVIEW_KIND = queue.REVIEW_KIND
AUTO_TRIGGER = "WEBHOOK"
MANUAL_TRIGGER = "MANUAL"
MANUAL_MAX_WAITS = 10                                    # a manual job waits for a layer being rebuilt up to 10 x 30 s
MANUAL_WAIT_SECONDS = 30.0
COUNTED_TRIGGERS = ("WEBHOOK", "MANUAL")                 # reviews that settle a head (CLI / TEST runs are development tools)
TERMINAL = ("COMPLETED", "INCOMPLETE", "BUDGET_EXHAUSTED", "FAILED")
# A review stopped for one of these never reviewed the head: the head is still owed a review.
RETRYABLE_REASONS = ("STALE_SNAPSHOT", "WORKER_LOST", "LEASE_LOST", "PUBLICATION_FAILED")
LEASE_LOST = "LEASE_LOST"


def lane(pr_number: int) -> str:
    return f"REVIEW:{pr_number}"


# ------------------------------------------------------------------------------------------------ settings

def _flag(raw: Optional[str]) -> bool:
    return (raw or "").strip().lower() in ("1", "true", "on", "yes")


def _num(env: Mapping[str, str], name: str, default, kind, lo, hi):
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = kind(raw)
    except ValueError:
        raise ConfigurationError(f"{name} must be a number.")
    if not lo <= value <= hi:
        raise ConfigurationError(f"{name} must be between {lo} and {hi}.")
    return value


@dataclass(frozen=True)
class ReviewSettings:
    auto_review: bool = False
    agents: tuple = ("LOGIC",)
    enqueue_delay_seconds: float = 30.0
    max_attempts_per_head: int = 3
    job_max_attempts: int = 2
    lease_seconds: float = 120.0
    sweep_seconds: float = 300.0
    sweep_grace_seconds: float = 120.0
    free_tier_repos: frozenset = frozenset()          # GitHub repository ids opted in to a free provider tier (public only)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ReviewSettings":
        env = os.environ if env is None else env
        d = cls()
        agents = tuple(a.strip().upper() for a in (env.get("REVIEW_AGENTS") or ",".join(d.agents)).split(",") if a.strip())
        if not agents:
            raise ConfigurationError("REVIEW_AGENTS must name at least one agent.")
        return cls(auto_review=_flag(env.get("AUTO_REVIEW")), agents=agents,
                   enqueue_delay_seconds=_num(env, "REVIEW_ENQUEUE_DELAY_SECONDS", d.enqueue_delay_seconds, float, 0, 3600),
                   max_attempts_per_head=_num(env, "REVIEW_MAX_ATTEMPTS_PER_HEAD", d.max_attempts_per_head, int, 1, 20),
                   job_max_attempts=_num(env, "REVIEW_JOB_MAX_ATTEMPTS", d.job_max_attempts, int, 1, 5),
                   lease_seconds=_num(env, "REVIEW_LEASE_SECONDS", d.lease_seconds, float, 15, 3600),
                   sweep_seconds=_num(env, "REVIEW_SWEEP_SECONDS", d.sweep_seconds, float, 10, 86400),
                   sweep_grace_seconds=_num(env, "REVIEW_SWEEP_GRACE_SECONDS", d.sweep_grace_seconds, float, 0, 86400),
                   free_tier_repos=_repo_ids(env.get("REVIEW_FREE_TIER_REPOS")))


def _repo_ids(raw: Optional[str]) -> frozenset:
    """REVIEW_FREE_TIER_REPOS: comma-separated GitHub repository ids (numbers, never names: names are not unique or stable)."""
    out = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit() or int(part) <= 0:
            raise ConfigurationError("REVIEW_FREE_TIER_REPOS must list GitHub repository ids (positive numbers), comma-separated.")
        out.add(int(part))
    return frozenset(out)


def _sf(session_factory):
    if session_factory is not None:
        return session_factory
    from database.connection import SessionLocal
    return SessionLocal


def available(db: Session) -> bool:
    """Migration 0018 (pr_states, agent_reviews.job_id, the AGENT_REVIEW kind) and the agent tables are present."""
    return bool(db.execute(text("SELECT to_regclass('public.pr_states') IS NOT NULL "
                                "AND to_regclass('public.agent_findings') IS NOT NULL")).scalar())


# ------------------------------------------------------------------------------------------------ policy

def review_decision(db: Session, repo_id, pr_number: int, head_sha: str, *, max_attempts_per_head: int) -> Optional[str]:
    """None when an automatic review of `head_sha` should run; otherwise the reason it should not (docs/33, section 4)."""
    st = db.execute(text("SELECT state, is_draft, head_sha FROM pr_states WHERE repo_id = :r AND pr_number = :n"),
                    {"r": repo_id, "n": pr_number}).first()
    if st is None:
        return "PR_STATE_UNKNOWN"
    if st.state != "OPEN":
        return "PR_CLOSED"
    if st.is_draft:
        return "DRAFT"
    if st.head_sha and st.head_sha != head_sha:
        return "HEAD_MOVED"
    row = db.execute(text("""
        SELECT count(*) FILTER (WHERE status = ANY(:terminal) AND COALESCE(status_reason, '') <> ALL(:retry)) AS conclusive,
               count(*) FILTER (WHERE trigger = :auto) AS automatic
        FROM agent_reviews WHERE repo_id = :r AND pr_number = :n AND head_sha = :h AND trigger = ANY(:triggers)"""),
        {"r": repo_id, "n": pr_number, "h": head_sha, "terminal": list(TERMINAL), "retry": list(RETRYABLE_REASONS),
         "auto": AUTO_TRIGGER, "triggers": list(COUNTED_TRIGGERS)}).one()
    if row.conclusive:
        return "ALREADY_REVIEWED"
    if row.automatic >= max_attempts_per_head:
        return "ATTEMPTS_EXHAUSTED"
    failed = db.execute(text("""SELECT 1 FROM index_jobs WHERE repo_id = :r AND lane = :l AND kind = :k AND target_sha = :h
                                AND status = 'FAILED' LIMIT 1"""),
                        {"r": repo_id, "l": lane(pr_number), "k": REVIEW_KIND, "h": head_sha}).first()
    if failed:
        return "JOB_FAILED"
    return None


def conclusive_review(db: Session, repo_id, pr_number: int, head_sha: str):
    """The latest conclusive WEBHOOK / MANUAL review of this head (section 4 of docs/33), or None."""
    return db.execute(text("""SELECT review_id, status, status_reason, trigger, base_generation, created_at FROM agent_reviews
                              WHERE repo_id = :r AND pr_number = :n AND head_sha = :h AND trigger = ANY(:triggers)
                                AND status = ANY(:terminal) AND COALESCE(status_reason, '') <> ALL(:retry)
                              ORDER BY created_at DESC LIMIT 1"""),
                      {"r": repo_id, "n": pr_number, "h": head_sha, "triggers": list(COUNTED_TRIGGERS),
                       "terminal": list(TERMINAL), "retry": list(RETRYABLE_REASONS)}).first()


def manual_decision(db: Session, repo_id, pr_number: int, head_sha: str, *, rerun: bool) -> Optional[str]:
    """A manual request by an OWNER skips the automatic limits (drafts, attempts per head, a failed automatic job): it is how
    a person recovers. It still refuses a closed PR, a layer behind the PR's head and, without `rerun`, a reviewed head."""
    st = db.execute(text("SELECT state, head_sha FROM pr_states WHERE repo_id = :r AND pr_number = :n"),
                    {"r": repo_id, "n": pr_number}).first()
    if st is None:
        return "PR_STATE_UNKNOWN"
    if st.state != "OPEN":
        return "PR_CLOSED"
    if st.head_sha and st.head_sha != head_sha:
        return "LAYER_OUTDATED"
    if not rerun and conclusive_review(db, repo_id, pr_number, head_sha) is not None:
        return "ALREADY_REVIEWED"
    return None


def lock_lane(db: Session, repo_id, pr_number: int) -> None:
    """Serialize every enqueue decision for one pull request's review lane (automatic, sweep, manual) until commit, so a click
    and an automatic trigger arriving together cannot both decide to queue, and a manual request is never overwritten."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"patchproof:review:{repo_id}:{pr_number}"})


def active_jobs(db: Session, repo_id, pr_number: int) -> list:
    """The queued and running review jobs of a pull request (at most one of each), running first."""
    return db.execute(text("""SELECT job_id, status, payload, target_sha, attempts, max_attempts, created_at, started_at, run_after
                              FROM index_jobs WHERE repo_id = :r AND lane = :l AND kind = :k AND status IN ('QUEUED', 'RUNNING')
                              ORDER BY status = 'RUNNING' DESC, created_at"""),
                      {"r": repo_id, "l": lane(pr_number), "k": REVIEW_KIND}).all()


def enqueue_manual(db: Session, repo_id, pr_number: int, head_sha: str, *, user_id, rerun: bool, settings: ReviewSettings,
                   delay_seconds: float = 0.0, waits: int = 0):
    """Queue a MANUAL review, or turn the queued automatic one into it (requester, rerun, starts now). The caller holds the
    lane lock (`lock_lane`) and commits. Coalescing merges payloads, so the manual keys win over an automatic job's."""
    return queue.enqueue(db, repo_id, REVIEW_KIND, lane=lane(pr_number), target_ref=f"refs/pull/{pr_number}/head",
                         target_sha=head_sha, payload={"pr_number": pr_number, "trigger": MANUAL_TRIGGER, "source": "manual",
                                                       "requested_by": str(user_id), "rerun": bool(rerun), "waits": waits},
                         delay_seconds=delay_seconds, max_attempts=settings.job_max_attempts)


def enqueue_review(db: Session, repo_id, pr_number: int, head_sha: str, *, settings: ReviewSettings, source: str):
    """Queue (or coalesce into) the automatic review job of pull request `pr_number`. Flush-only: the caller commits.
    A queued MANUAL request is left as it is (it reviews the current layer anyway, and its requester and rerun flag stay)."""
    lock_lane(db, repo_id, pr_number)
    for j in active_jobs(db, repo_id, pr_number):
        if j.status == "QUEUED" and (j.payload or {}).get("trigger") == MANUAL_TRIGGER:
            return j.job_id
    return queue.enqueue(db, repo_id, REVIEW_KIND, lane=lane(pr_number), target_ref=f"refs/pull/{pr_number}/head",
                         target_sha=head_sha, payload={"pr_number": pr_number, "trigger": AUTO_TRIGGER, "source": source},
                         delay_seconds=settings.enqueue_delay_seconds, max_attempts=settings.job_max_attempts)


def maybe_enqueue_after_overlay(repo_id, pr_number: int, head_sha: str, *, session_factory=None,
                                settings: ReviewSettings | None = None) -> str:
    """
    Called by the PR_OVERLAY handler once the layer is READY. Never raises: a failure here must not fail (and re-run) a
    successful overlay build. A review missed here is enqueued later by `sweep`. Returns what happened, for logs and tests.
    """
    try:
        settings = settings or ReviewSettings.from_env()
        if not settings.auto_review:
            return "DISABLED"
        with _sf(session_factory)() as db:
            try:
                if not available(db):
                    logger.warning("AUTO_REVIEW is on but migration 0018 is not applied: no review job for PR #%s", pr_number)
                    return "UNAVAILABLE"
                why = review_decision(db, repo_id, pr_number, head_sha, max_attempts_per_head=settings.max_attempts_per_head)
                if why:
                    db.rollback()
                    logger.info("PR #%s at %s: no automatic review (%s)", pr_number, head_sha[:8], why)
                    return why
                enqueue_review(db, repo_id, pr_number, head_sha, settings=settings, source="overlay")
                db.commit()
                return "ENQUEUED"
            except Exception:
                db.rollback()
                raise
    except Exception:                                          # noqa: BLE001 - the sweep recovers it
        logger.exception("could not enqueue the review of PR #%s (repository %s); the review sweep will retry", pr_number, repo_id)
        return "ENQUEUE_FAILED"


_SWEEP = """
    SELECT p.repo_id, p.pr_number, p.head_sha FROM snapshots p
    JOIN snapshots m ON m.snapshot_id = p.base_snapshot_id AND m.kind = 'MAIN'
    JOIN repositories r ON r.repo_id = p.repo_id AND r.access_state = 'ACTIVE'
    JOIN pr_states s ON s.repo_id = p.repo_id AND s.pr_number = p.pr_number
    WHERE p.kind = 'PR' AND p.status = 'READY' AND p.base_generation = m.index_generation AND p.head_sha IS NOT NULL
      AND s.state = 'OPEN' AND NOT s.is_draft AND (s.head_sha IS NULL OR s.head_sha = p.head_sha)
      AND p.ready_at <= clock_timestamp() - make_interval(secs => :grace)
      AND NOT EXISTS (SELECT 1 FROM index_jobs j WHERE j.repo_id = p.repo_id AND j.lane = 'REVIEW:' || p.pr_number
                      AND j.kind = :k AND j.status IN ('QUEUED', 'RUNNING'))
    ORDER BY p.ready_at
    LIMIT :lim"""


def sweep(*, session_factory=None, settings: ReviewSettings | None = None, limit: int = 50) -> int:
    """Enqueue the reviews that current, reviewable layers are still owed (a failed post-overlay enqueue, a crash between the
    overlay's publication and the enqueue, a retryable stop). Returns the number of jobs enqueued."""
    settings = settings or ReviewSettings.from_env()
    if not settings.auto_review:
        return 0
    n = 0
    with _sf(session_factory)() as db:
        try:
            if not available(db):
                return 0
            rows = db.execute(text(_SWEEP), {"grace": settings.sweep_grace_seconds, "k": REVIEW_KIND, "lim": limit}).all()
            for r in rows:
                if review_decision(db, r.repo_id, r.pr_number, r.head_sha,
                                   max_attempts_per_head=settings.max_attempts_per_head) is None:
                    enqueue_review(db, r.repo_id, r.pr_number, r.head_sha, settings=settings, source="sweep")
                    n += 1
            db.commit()
        except Exception:
            db.rollback()
            raise
    if n:
        logger.info("review sweep enqueued %d review job(s)", n)
    return n


# ------------------------------------------------------------------------------------------------ the job

def _fenced(sf, claim: queue.Claim, fn):
    """Run fn(db) in a transaction that first proves the job still holds its lease (commits). Raises LeaseLost otherwise."""
    with sf() as db:
        try:
            if not queue.verify_lease(db, claim):
                claim.lost.set()
                raise queue.LeaseLost("the review job's lease is no longer held")
            out = fn(db)
            db.commit()
            return out
        except Exception:
            db.rollback()
            raise


def _settle_orphans(db: Session, claim: queue.Claim, pr_number: int) -> int:
    """Unfinished reviews of this pull request left by an earlier attempt of this job or by a job that is no longer running.
    Safe: we hold the lane (one running job per lane), so nobody else is running a review of this PR."""
    ids = [r[0] for r in db.execute(text("""
        SELECT a.review_id FROM agent_reviews a
        WHERE a.repo_id = :r AND a.pr_number = :n AND a.status IN ('PENDING', 'RUNNING') AND a.job_id IS NOT NULL
          AND (a.job_id = :j OR NOT EXISTS (SELECT 1 FROM index_jobs x WHERE x.job_id = a.job_id AND x.status = 'RUNNING'))"""),
        {"r": claim.repo_id, "n": pr_number, "j": claim.job_id})]
    return queue.settle_reviews(db, ids, reason="WORKER_LOST", message=queue.ABANDONED_REVIEW_MESSAGE)


def _pr_number(claim: queue.Claim) -> int:
    n = (claim.payload or {}).get("pr_number")
    if not isinstance(n, int) or isinstance(n, bool) or n <= 0:
        raise ValueError("AGENT_REVIEW job without a positive integer pr_number")
    return n


def _requester(payload: dict):
    import uuid
    try:
        return uuid.UUID(str(payload.get("requested_by")))
    except (TypeError, ValueError):
        raise ValueError("MANUAL review job without a valid requested_by user id")


def _requester_access(db: Session, claim: queue.Claim, user_id):
    """The requester must STILL be an OWNER with an unrevoked link when the job runs (the request was checked when it was made;
    access can be revoked while it waits). The review then reads through the requester's own access."""
    from app.retrieval import NotFound, authorize_repository
    gid = db.execute(text("SELECT github_repo_id FROM repositories WHERE repo_id = :r"), {"r": claim.repo_id}).scalar()
    if gid is None:
        return None
    try:
        access = authorize_repository(db, user_id, gid)
    except NotFound:
        return None
    return access if access.role == "OWNER" else None


def _wait_for_layer(sf, claim: queue.Claim, number: int, user_id, payload: dict, settings: ReviewSettings) -> str:
    """A manual request found the layer being rebuilt: queue it again in MANUAL_WAIT_SECONDS, at most MANUAL_MAX_WAITS times."""
    waits = int(payload.get("waits") or 0)
    if waits >= MANUAL_MAX_WAITS:
        logger.info("review job %s: PR #%s layer still not current after %d waits; giving up", claim.job_id, number, waits)
        return "LAYER_NOT_CURRENT"

    def requeue(db):
        lock_lane(db, claim.repo_id, number)
        enqueue_manual(db, claim.repo_id, number, claim.target_sha, user_id=user_id, rerun=bool(payload.get("rerun")),
                       settings=settings, delay_seconds=MANUAL_WAIT_SECONDS, waits=waits + 1)
    _fenced(sf, claim, requeue)
    return "WAITING_FOR_LAYER"


# ------------------------------------------------------------------------------------------------ free provider tier

FREE_TIER_REFUSED = "FREE_TIER_REFUSED"


def free_tier_configured(env: Mapping[str, str] | None = None) -> bool:
    """The configured provider is a tier whose terms let the vendor use prompts (today: Gemini with GEMINI_BILLING=free)."""
    env = os.environ if env is None else env
    provider = (env.get("LLM_PROVIDER") or "claude").strip().lower()
    return provider == "gemini" and (env.get("GEMINI_BILLING") or "paid").strip().lower() == "free"


def _github_fetcher(installation_id, github_repo_id: int, number: int) -> dict:
    from app.services.github_pulls import fetch_pull_request
    return fetch_pull_request(installation_id, github_repo_id, number)


def free_tier_refusal(db: Session, repo_id, number: int, settings: ReviewSettings, *, fetch=None) -> Optional[str]:
    """
    None when this pull request may be reviewed on a free provider tier; otherwise why not. All of these must hold, and
    anything unknown refuses (fail closed):
      * the repository's GitHub id is listed in REVIEW_FREE_TIER_REPOS (explicit opt-in, per repository);
      * the stored visibility is exactly 'public';
      * GitHub, asked now with a token scoped to this repository, says the pull request's base repository is this one and is
        not private (so a repository made private since the last check is refused).
    Ends the caller's transaction before the network call.
    """
    repo = db.execute(text("SELECT github_repo_id, installation_id, visibility FROM repositories WHERE repo_id = :r"),
                      {"r": repo_id}).first()
    db.rollback()
    if repo is None:
        return "repository not found"
    if repo.github_repo_id not in settings.free_tier_repos:
        return "repository not opted in (REVIEW_FREE_TIER_REPOS)"
    if repo.visibility != "public":
        return f"repository visibility is {repo.visibility or 'unknown'}"
    if repo.installation_id is None:
        return "no installation to confirm the visibility with"
    try:
        pr = (fetch or _github_fetcher)(repo.installation_id, repo.github_repo_id, number)
    except Exception as exc:                                    # noqa: BLE001 - could not tell: refuse
        return f"could not confirm the visibility with GitHub ({type(exc).__name__})"
    base_repo = ((pr or {}).get("base") or {}).get("repo") or {}
    if base_repo.get("id") != repo.github_repo_id:
        return "GitHub's answer is about another repository"
    if base_repo.get("private") is not False:
        return "GitHub reports the repository as private (or did not say)"
    return None


def handle_agent_review(claim: queue.Claim, *, provider_factory: Callable[[], object] | None = None, session_factory=None,
                        settings: ReviewSettings | None = None, github_fetch=None) -> str:
    """Run the configured agents on the pull request's CURRENT layer, if the policy says it is owed a review."""
    from app.agents.llm.factory import create_provider
    from app.agents.orchestration.registry import create_agents
    from app.agents.orchestration.review import ReviewOrchestrator
    from app.agents.usage.store import FencedReviewStore
    from app.indexing import overlay
    from app.retrieval import system_access

    sf = _sf(session_factory)
    settings = settings or ReviewSettings.from_env()
    number = _pr_number(claim)
    payload = claim.payload or {}
    manual = payload.get("trigger") == MANUAL_TRIGGER
    user_id = _requester(payload) if manual else None
    trigger = MANUAL_TRIGGER if manual else AUTO_TRIGGER
    if claim.lost is None:                                     # set by the worker; direct callers (tests) get one here
        claim.lost = threading.Event()

    with sf() as db:
        if not available(db):
            raise ConfigurationError("Review jobs need migration 0018 (pr_states, agent_reviews.job_id).")
    _fenced(sf, claim, lambda db: _settle_orphans(db, claim, number))

    with sf() as db:
        layer = db.execute(text("SELECT snapshot_id, head_sha FROM snapshots WHERE repo_id = :r AND kind = 'PR' AND pr_number = :n"),
                           {"r": claim.repo_id, "n": number}).first()
        if layer is None:
            logger.info("review job %s: PR #%s has no layer (closed?); nothing to review", claim.job_id, number)
            return "NO_LAYER"
        if not overlay.is_current(db, layer.snapshot_id):
            if manual:                                         # a person asked: wait for the rebuild instead of dropping it
                return _wait_for_layer(sf, claim, number, user_id, payload, settings)
            logger.info("review job %s: PR #%s layer is being rebuilt; its rebuild enqueues the review", claim.job_id, number)
            return "LAYER_NOT_CURRENT"
        head = layer.head_sha
        if manual:
            why = manual_decision(db, claim.repo_id, number, head, rerun=bool(payload.get("rerun")))
            if why == "LAYER_OUTDATED":                        # the PR moved on; its layer rebuild is on the way
                return _wait_for_layer(sf, claim, number, user_id, payload, settings)
        else:
            why = review_decision(db, claim.repo_id, number, head, max_attempts_per_head=settings.max_attempts_per_head)
        if why:
            logger.info("review job %s: PR #%s at %s skipped (%s)", claim.job_id, number, (head or "")[:8], why)
            return why
        if manual:
            access = _requester_access(db, claim, user_id)
            if access is None:
                logger.warning("review job %s: the requester is no longer an owner of the repository; not run", claim.job_id)
                return "REQUESTER_NOT_AUTHORIZED"
        else:
            access = system_access(db, claim.repo_id, reason=f"review job {claim.job_id} for PR #{number}")
        db.rollback()

    free_tier = provider_factory is None and free_tier_configured()    # guards the provider built from the environment
    if free_tier:                                              # checked per job: visibility can change between jobs
        with sf() as db:
            refusal = free_tier_refusal(db, claim.repo_id, number, settings, fetch=github_fetch)
        if refusal:
            logger.warning("review job %s: PR #%s not sent to the free provider tier: %s", claim.job_id, number, refusal)
            return FREE_TIER_REFUSED
    # ConfigurationError (e.g. a free tier without the checks above): fatal for the job (worker)
    provider = provider_factory() if provider_factory else create_provider(allow_free_tier=free_tier)
    agents = create_agents(settings.agents)
    store = FencedReviewStore(sf, claim, expected_head=head)
    orchestrator = ReviewOrchestrator(provider=provider, store=store, session_factory=sf,
                                      cancel=lambda: LEASE_LOST if claim.lost.is_set() else None)
    try:
        result = orchestrator.run(access, number, agents, trigger=trigger, user_id=user_id)   # user limits apply to MANUAL
    except queue.LeaseLost:
        raise
    except Exception:
        try:                                                   # do not leave a RUNNING review behind for the retry
            _fenced(sf, claim, lambda db: queue.fail_abandoned_reviews(
                db, claim.job_id, reason="INTERNAL_ERROR", message="the review job failed; see the worker log"))
        except Exception:                                      # noqa: BLE001 - lease lost: the reaper settles it
            logger.exception("review job %s: could not settle its review after a failure", claim.job_id)
        raise

    def confirm(db):
        status = db.execute(text("SELECT status FROM agent_reviews WHERE review_id = :r"), {"r": result.review_id}).scalar()
        if status in queue.LIVE_REVIEW_STATUSES:            # a publication write failed quietly: not authoritative
            queue.fail_abandoned_reviews(db, claim.job_id, reason="PUBLICATION_FAILED",
                                         message="the review's final status could not be published")
            return "PUBLICATION_FAILED"
        return status
    outcome = _fenced(sf, claim, confirm)                    # LeaseLost here: the reaper settles the review
    logger.info("review job %s: PR #%s at %s -> %s%s", claim.job_id, number, head[:8], outcome,
                f" / {result.reason}" if result.reason else "")
    return outcome
