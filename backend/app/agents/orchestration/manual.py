"""
Manual review requests and the review status of one pull request (Stages 6-7 of docs/33_Review_Job_Integration.md).

A request is recorded, never run in the web process: it queues (or joins) the pull request's AGENT_REVIEW job on lane
REVIEW:<n>, the same job the automatic trigger uses, so the queue's one-QUEUED / one-RUNNING rule and the lane lock
(`jobs.lock_lane`) make repeated clicks and a click racing an automatic trigger end in one job. The worker runs it with the
requester's access and budget (trigger MANUAL), after checking again that the requester is still an OWNER.

Refusals carry a stable `code` (ReviewRequestRefused); the route turns them into {detail, code} errors.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.agents.orchestration import jobs
from app.indexing import queue

logger = logging.getLogger(__name__)

# The manual job waits for a layer being (re)built rather than failing at once; the first wait is short.
FIRST_WAIT_SECONDS = 5.0


@dataclass
class ReviewRequestRefused(Exception):
    code: str
    detail: str
    status: int = 409
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"detail": self.detail, "code": self.code, **self.extra}


Fetcher = Callable[[Optional[int], int, int], dict]


def _default_fetcher(installation_id, github_repo_id: int, number: int) -> dict:
    from app.services.github_pulls import fetch_pull_request
    return fetch_pull_request(installation_id, github_repo_id, number)


# ------------------------------------------------------------------------------------------------ request

def _repo(db: Session, repo_id):
    return db.execute(text("""SELECT repo_id, github_repo_id, installation_id, COALESCE(tracked_branch, default_branch) AS tracked
                              FROM repositories WHERE repo_id = :r"""), {"r": repo_id}).one()


def _verify_on_github(db: Session, access, number: int, fetch: Fetcher) -> None:
    """Record the PR's state from GitHub when no webhook has (an older PR). Commits. Checks that the answer is about THIS
    repository's pull request `number` (so a forged or confused response cannot attach another repository's PR)."""
    from app.services.github_pulls import GitHubUnavailable, PullRequestNotFound
    from app.indexing.webhooks import _record_pr_state
    repo = _repo(db, access.repo_id)
    db.rollback()                                            # no transaction is held across the network call
    try:
        pr = fetch(repo.installation_id, repo.github_repo_id, number)
    except PullRequestNotFound:
        raise ReviewRequestRefused("PR_NOT_FOUND", "GitHub has no such pull request in this repository.", 404)
    except GitHubUnavailable:
        raise ReviewRequestRefused("GITHUB_UNAVAILABLE", "Could not verify the pull request on GitHub; try again shortly.", 503)
    base_repo = ((pr.get("base") or {}).get("repo") or {}).get("id")
    if pr.get("number") != number or base_repo != repo.github_repo_id:
        logger.warning("manual review: GitHub answer for PR #%s does not match repository %s", number, repo.github_repo_id)
        raise ReviewRequestRefused("GITHUB_UNAVAILABLE", "GitHub's answer did not match this pull request.", 503)
    _record_pr_state(db, access.repo_id, number, "manual_verify", pr)
    db.commit()


def request_review(db: Session, access, number: int, *, rerun: bool = False, settings: jobs.ReviewSettings | None = None,
                   fetch: Fetcher | None = None) -> dict:
    """Queue a MANUAL review for an OWNER, or return the review job already queued / running. Commits."""
    if access.role != "OWNER":
        raise ReviewRequestRefused("FORBIDDEN", "Only an owner of the repository can start a review.", 403)
    if not isinstance(number, int) or number <= 0:
        raise ReviewRequestRefused("INVALID_ARGUMENT", "pull request number must be a positive integer.", 422)
    if settings is None:
        from app.agents.core.errors import ConfigurationError
        try:
            settings = jobs.ReviewSettings.from_env()
        except ConfigurationError as e:
            raise ReviewRequestRefused("REVIEWS_MISCONFIGURED", f"Review settings are misconfigured: {e.message}", 503)
    if not jobs.available(db):
        raise ReviewRequestRefused("REVIEWS_UNAVAILABLE", "Reviews are not available on this server (migration 0018).", 503)

    known = db.execute(text("SELECT 1 FROM pr_states WHERE repo_id = :r AND pr_number = :n"),
                       {"r": access.repo_id, "n": number}).first()
    verified = False
    if known is None:
        _verify_on_github(db, access, number, fetch or _default_fetcher)
        verified = True

    jobs.lock_lane(db, access.repo_id, number)               # until commit: one decision per PR at a time
    active = jobs.active_jobs(db, access.repo_id, number)
    running = next((j for j in active if j.status == "RUNNING"), None)
    queued = next((j for j in active if j.status == "QUEUED"), None)
    if running is not None and queued is None:
        db.rollback()
        return {"job_id": str(running.job_id), "status": "RUNNING", "deduplicated": True, "verified_on_github": verified}

    repo = _repo(db, access.repo_id)
    st = db.execute(text("SELECT state, is_draft, head_sha, base_ref FROM pr_states WHERE repo_id = :r AND pr_number = :n"),
                    {"r": access.repo_id, "n": number}).one()
    if st.state != "OPEN":
        db.rollback()
        raise ReviewRequestRefused("PR_CLOSED", "The pull request is closed.")
    if st.base_ref and repo.tracked and st.base_ref != repo.tracked:
        db.rollback()
        raise ReviewRequestRefused("UNTRACKED_BASE", f"The pull request targets {st.base_ref}, not the tracked branch {repo.tracked}.")

    layer = db.execute(text("SELECT snapshot_id, head_sha FROM snapshots WHERE repo_id = :r AND kind = 'PR' AND pr_number = :n"),
                       {"r": access.repo_id, "n": number}).first()
    from app.indexing import overlay
    current = layer is not None and overlay.is_current(db, layer.snapshot_id) and (not st.head_sha or st.head_sha == layer.head_sha)
    if current and not rerun and queued is None and running is None:
        done = jobs.conclusive_review(db, access.repo_id, number, layer.head_sha)
        if done is not None:
            db.rollback()
            raise ReviewRequestRefused("ALREADY_REVIEWED", "This commit already has a finished review. Use Run again to review it again.",
                                       extra={"review_id": str(done.review_id)})
    building = False
    if layer is None or (st.head_sha and st.head_sha != layer.head_sha):
        # No layer, or the layer is behind the PR's head: make sure a build is queued (webhooks normally do; an older PR or a
        # failed build may have none). Coalesces with a queued build.
        building = True
        queue.enqueue(db, access.repo_id, "PR_OVERLAY", lane=f"PR:{number}", target_ref=f"refs/pull/{number}/head",
                      target_sha=st.head_sha, payload={"pr_number": number, "action": "sync", "source": "manual_review"})
    target = st.head_sha or (layer.head_sha if layer is not None else None)
    prior = (queued.payload or {}) if queued is not None else {}
    job_id = jobs.enqueue_manual(db, access.repo_id, number, target, user_id=access.user_id,
                                 rerun=bool(rerun or prior.get("rerun")), settings=settings,
                                 delay_seconds=0.0 if current else FIRST_WAIT_SECONDS)
    db.commit()
    return {"job_id": str(job_id), "status": "QUEUED", "deduplicated": queued is not None, "verified_on_github": verified,
            "waiting_for_layer": not current, "layer_build_queued": building}


# ------------------------------------------------------------------------------------------------ status

def _iso(v):
    return v.isoformat() if v is not None else None


def _job_out(j) -> Optional[dict]:
    if j is None:
        return None
    p = j.payload or {}
    return {"job_id": str(j.job_id), "status": j.status, "trigger": p.get("trigger") or jobs.AUTO_TRIGGER,
            "rerun": bool(p.get("rerun")), "target_sha": j.target_sha, "attempts": j.attempts, "max_attempts": j.max_attempts,
            "queued_at": _iso(j.created_at), "started_at": _iso(j.started_at), "run_after": _iso(getattr(j, "run_after", None)),
            "finished_at": _iso(getattr(j, "finished_at", None)), "outcome": p.get("outcome"),
            "waiting_for_layer": p.get("outcome") is None and int(p.get("waits") or 0) > 0,
            "error": (getattr(j, "last_error", None) or None) and j.last_error[:300]}


def review_status(db: Session, access, number: int, *, settings: jobs.ReviewSettings | None = None) -> dict:
    """What the PR page needs to show the Run Review button and to know when to refresh: never refuses (read-only)."""
    out = {"pr_number": number, "available": False, "can_trigger": access.role == "OWNER", "auto_review": False}
    if not jobs.available(db):
        return out
    try:
        settings = settings or jobs.ReviewSettings.from_env()
    except Exception:                                        # noqa: BLE001 - misconfiguration is reported by the worker
        settings = None
    out.update(available=True, auto_review=bool(settings and settings.auto_review))

    st = db.execute(text("SELECT state, is_draft, head_sha, base_ref, updated_at FROM pr_states WHERE repo_id = :r AND pr_number = :n"),
                    {"r": access.repo_id, "n": number}).first()
    out["pr_state"] = None if st is None else {"state": st.state, "is_draft": st.is_draft, "head_sha": st.head_sha,
                                               "base_ref": st.base_ref, "updated_at": _iso(st.updated_at)}
    layer = db.execute(text("""SELECT snapshot_id, head_sha, base_generation FROM snapshots
                               WHERE repo_id = :r AND kind = 'PR' AND pr_number = :n"""),
                       {"r": access.repo_id, "n": number}).first()
    from app.indexing import overlay
    is_current = layer is not None and overlay.is_current(db, layer.snapshot_id)
    out["current"] = None if layer is None else {"head_sha": layer.head_sha, "base_generation": layer.base_generation,
                                                 "layer_current": is_current,
                                                 "behind_pr_head": bool(st and st.head_sha and st.head_sha != layer.head_sha)}

    active = jobs.active_jobs(db, access.repo_id, number)
    out["active_job"] = _job_out(next((j for j in active if j.status == "RUNNING"), None) or (active[0] if active else None))
    last = db.execute(text("""SELECT job_id, status, payload, target_sha, attempts, max_attempts, created_at, started_at, finished_at,
                                     last_error FROM index_jobs
                              WHERE repo_id = :r AND lane = :l AND kind = :k AND status NOT IN ('QUEUED', 'RUNNING')
                              ORDER BY COALESCE(finished_at, created_at) DESC LIMIT 1"""),
                      {"r": access.repo_id, "l": jobs.lane(number), "k": queue.REVIEW_KIND}).first()
    out["last_job"] = _job_out(last)

    review = None
    if layer is not None:
        review = db.execute(text("""SELECT review_id, status, status_reason, trigger, base_generation, created_at, finished_at
                                    FROM agent_reviews WHERE repo_id = :r AND pr_number = :n AND head_sha = :h
                                    ORDER BY created_at DESC LIMIT 1"""),
                            {"r": access.repo_id, "n": number, "h": layer.head_sha}).first()
    out["latest_review_for_head"] = None if review is None else {
        "review_id": str(review.review_id), "status": review.status, "status_reason": review.status_reason,
        "trigger": review.trigger, "base_generation": review.base_generation,
        "same_base": review.base_generation == layer.base_generation, "created_at": _iso(review.created_at),
        "finished_at": _iso(review.finished_at)}
    conclusive = jobs.conclusive_review(db, access.repo_id, number, layer.head_sha) if layer is not None else None
    out["reviewed"] = conclusive is not None
    out["automatic"] = None
    if layer is not None and settings is not None:
        out["automatic"] = jobs.review_decision(db, access.repo_id, number, layer.head_sha,
                                                max_attempts_per_head=settings.max_attempts_per_head)
    return out
