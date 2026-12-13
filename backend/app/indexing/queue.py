"""
Durable index job queue on PostgreSQL (docs/23, section 3.1).

* Enqueue coalesces: at most one QUEUED job per (repo, lane, kind); a newer request updates it instead of piling up.
* Claim uses FOR UPDATE SKIP LOCKED, takes a lease, bumps the job's `fence` and never starts a job while another job of
  the same (repo, lane) is RUNNING (also enforced by a partial unique index).
* Fencing: every claim increases `fence`. `verify_lease` locks the job row and checks (fence, unexpired lease); the
  publishing transaction calls it, so a worker whose lease expired (even if nobody reclaimed the job yet) or whose job was
  reclaimed cannot publish. `reap_expired` takes the same row lock, so it cannot interleave with a publication.
* All time comparisons use the database clock (clock_timestamp()), never the worker's.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Iterable

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

KINDS = ("INCREMENTAL", "FULL", "PR_OVERLAY", "RECONCILE_REPO", "RECONCILE_INSTALLATION", "IMPACT", "AGENT_REVIEW")
REVIEW_KIND = "AGENT_REVIEW"                # review agents on a PR layer (docs/33); lane REVIEW:<n>; needs migration 0018
INDEXING_KINDS = tuple(k for k in KINDS if k != REVIEW_KIND)
DEFAULT_LEASE_SECONDS = 60.0
BACKOFF_BASE_SECONDS = 5.0
BACKOFF_CAP_SECONDS = 600.0


@dataclass
class Claim:
    job_id: uuid.UUID
    repo_id: uuid.UUID
    kind: str
    lane: str
    fence: int
    attempts: int
    max_attempts: int
    target_ref: str | None
    target_sha: str | None
    payload: dict
    worker_id: str
    lease_seconds: float = DEFAULT_LEASE_SECONDS
    lost: object = field(default=None, repr=False)      # threading.Event set by the heartbeat when the lease is lost


def enqueue(db: Session, repo_id, kind: str, *, lane: str = "MAIN", target_ref: str | None = None,
            target_sha: str | None = None, payload: dict | None = None, priority: int = 100,
            delay_seconds: float = 0.0, max_attempts: int = 5) -> uuid.UUID:
    """Insert or coalesce a job. Flush-only: the caller owns the transaction (the webhook handler relies on this)."""
    if kind not in KINDS:
        raise ValueError(f"unknown job kind {kind!r}")
    if kind == "FULL":                      # a full index makes a queued incremental one redundant
        db.execute(text("UPDATE index_jobs SET status='SUPERSEDED', finished_at=clock_timestamp() "
                        "WHERE repo_id=:r AND lane=:l AND kind='INCREMENTAL' AND status='QUEUED'"),
                   {"r": repo_id, "l": lane})
    row = db.execute(text("""
        INSERT INTO index_jobs (repo_id, kind, lane, target_ref, target_sha, payload, priority, run_after, max_attempts)
        VALUES (:r, :k, :l, :ref, :sha, CAST(:p AS jsonb), :prio, clock_timestamp() + make_interval(secs => :delay), :ma)
        ON CONFLICT (repo_id, lane, kind) WHERE status = 'QUEUED' DO UPDATE SET
            target_ref = COALESCE(EXCLUDED.target_ref, index_jobs.target_ref),
            target_sha = COALESCE(EXCLUDED.target_sha, index_jobs.target_sha),
            payload    = index_jobs.payload || EXCLUDED.payload,
            priority   = LEAST(index_jobs.priority, EXCLUDED.priority),
            run_after  = LEAST(index_jobs.run_after, EXCLUDED.run_after)
        RETURNING job_id"""),
        {"r": repo_id, "k": kind, "l": lane, "ref": target_ref, "sha": target_sha, "prio": priority,
         "p": __import__("json").dumps(payload or {}), "delay": delay_seconds, "ma": max_attempts}).one()
    return row[0]


def claim(db: Session, worker_id: str, *, lease_seconds: float = DEFAULT_LEASE_SECONDS,
          kinds: Iterable[str] | None = None) -> Claim | None:
    """Claim the next runnable job (commits). None when nothing is runnable."""
    try:
        row = db.execute(text("""
            UPDATE index_jobs j SET status = 'RUNNING', lease_owner = :w,
                   lease_expires_at = clock_timestamp() + make_interval(secs => :lease),
                   fence = j.fence + 1, attempts = j.attempts + 1, started_at = clock_timestamp()
            WHERE j.job_id = (
                SELECT q.job_id FROM index_jobs q
                WHERE q.status = 'QUEUED' AND q.run_after <= clock_timestamp()
                  AND (CAST(:kinds AS text[]) IS NULL OR q.kind = ANY(CAST(:kinds AS text[])))
                  AND NOT EXISTS (SELECT 1 FROM index_jobs r WHERE r.repo_id = q.repo_id AND r.lane = q.lane AND r.status = 'RUNNING')
                ORDER BY q.priority, q.created_at
                FOR UPDATE SKIP LOCKED LIMIT 1)
            RETURNING j.job_id, j.repo_id, j.kind, j.lane, j.fence, j.attempts, j.max_attempts, j.target_ref, j.target_sha, j.payload"""),
            {"w": worker_id, "lease": lease_seconds, "kinds": list(kinds) if kinds else None}).first()
        db.commit()
    except IntegrityError:                  # lost a race for the (repo, lane) running slot
        db.rollback()
        return None
    if row is None:
        return None
    return Claim(*row, worker_id=worker_id, lease_seconds=lease_seconds)


def heartbeat(db: Session, claim_: Claim) -> bool:
    """Extend the lease. False when the job is no longer ours (fence changed, finished, or lease already expired)."""
    ok = db.execute(text("""UPDATE index_jobs SET lease_expires_at = clock_timestamp() + make_interval(secs => :lease)
                            WHERE job_id = :j AND fence = :f AND status = 'RUNNING' AND lease_expires_at > clock_timestamp()"""),
                    {"lease": claim_.lease_seconds, "j": claim_.job_id, "f": claim_.fence}).rowcount == 1
    db.commit()
    return ok


def verify_lease(db: Session, claim_: Claim) -> bool:
    """
    Inside the publishing transaction: lock the job row and check that we still own it with an unexpired lease. The lock
    is held until commit, so the reaper and any other claimant wait for the publication to finish (or fail it).
    """
    row = db.execute(text("""SELECT status = 'RUNNING' AND fence = :f AND lease_owner = :w AND lease_expires_at > clock_timestamp()
                             FROM index_jobs WHERE job_id = :j FOR UPDATE"""),
                     {"j": claim_.job_id, "f": claim_.fence, "w": claim_.worker_id}).first()
    return bool(row and row[0])


def finish(db: Session, claim_: Claim, status: str, error: str | None = None, *, outcome: str | None = None) -> bool:
    """Mark the job finished (commits). Fenced: a stale worker cannot overwrite a newer owner's state. `outcome`, a short code
    the handler returned (a review job's "COMPLETED" or skip reason), is kept in the payload for status pages."""
    if status not in ("SUCCEEDED", "FAILED", "CANCELLED", "SUPERSEDED"):
        raise ValueError(status)
    ok = db.execute(text("""UPDATE index_jobs SET status = :s, finished_at = clock_timestamp(), last_error = :e,
                                   lease_owner = NULL, lease_expires_at = NULL,
                                   payload = CASE WHEN CAST(:o AS text) IS NULL THEN payload
                                                  ELSE payload || jsonb_build_object('outcome', CAST(:o AS text)) END
                            WHERE job_id = :j AND fence = :f AND status = 'RUNNING'"""),
                    {"s": status, "e": (error or None) and error[:4000], "j": claim_.job_id, "f": claim_.fence,
                     "o": outcome[:60] if isinstance(outcome, str) and outcome else None}).rowcount == 1
    db.commit()
    return ok


def retry_or_fail(db: Session, claim_: Claim, error: str, *, backoff_base: float = BACKOFF_BASE_SECONDS) -> str:
    """Return the job to the queue with exponential backoff, or FAILED once attempts are exhausted (commits)."""
    if claim_.attempts >= claim_.max_attempts:
        finish(db, claim_, "FAILED", error)
        return "FAILED"
    delay = min(BACKOFF_CAP_SECONDS, backoff_base * (2 ** (claim_.attempts - 1)))
    ok = db.execute(text("""UPDATE index_jobs SET status = 'QUEUED', lease_owner = NULL, lease_expires_at = NULL, last_error = :e,
                                   run_after = clock_timestamp() + make_interval(secs => :d)
                            WHERE job_id = :j AND fence = :f AND status = 'RUNNING'
                              AND NOT EXISTS (SELECT 1 FROM index_jobs t WHERE t.repo_id = index_jobs.repo_id
                                              AND t.lane = index_jobs.lane AND t.kind = index_jobs.kind AND t.status = 'QUEUED')"""),
                    {"e": error[:4000], "d": delay, "j": claim_.job_id, "f": claim_.fence}).rowcount == 1
    if not ok:                              # a newer job of the same kind is already queued: this one is superseded
        finish(db, claim_, "SUPERSEDED", error)
        return "SUPERSEDED"
    db.commit()
    return "QUEUED"


def reap_expired(db: Session, *, backoff_base: float = BACKOFF_BASE_SECONDS) -> int:
    """Recover jobs whose worker died (lease expired): requeue them, fail them past max_attempts. Commits."""
    n = 0
    rows = db.execute(text("""SELECT job_id FROM index_jobs WHERE status = 'RUNNING' AND lease_expires_at < clock_timestamp()
                              FOR UPDATE SKIP LOCKED""")).all()
    for (job_id,) in rows:
        j = db.execute(text("SELECT repo_id, lane, kind, attempts, max_attempts, started_at FROM index_jobs WHERE job_id = :j"),
                       {"j": job_id}).one()
        if fail_abandoned_scans(db, j.repo_id, j.lane, j.started_at) is None:
            logger.warning("job %s: an abandoned scan is still locked by a live session; reaping it later", job_id)
            continue
        if j.kind == REVIEW_KIND:
            fail_abandoned_reviews(db, job_id, reason="WORKER_LOST", message=ABANDONED_REVIEW_MESSAGE)
        if j.attempts >= j.max_attempts:
            db.execute(text("""UPDATE index_jobs SET status='FAILED', finished_at=clock_timestamp(), lease_owner=NULL,
                               lease_expires_at=NULL, last_error='lease expired and attempts exhausted' WHERE job_id=:j"""),
                       {"j": job_id})
        else:
            delay = min(BACKOFF_CAP_SECONDS, backoff_base * (2 ** (j.attempts - 1)))
            twin = db.execute(text("SELECT 1 FROM index_jobs WHERE repo_id=:r AND lane=:l AND kind=:k AND status='QUEUED'"),
                              {"r": j.repo_id, "l": j.lane, "k": j.kind}).first()
            if twin:
                db.execute(text("""UPDATE index_jobs SET status='SUPERSEDED', finished_at=clock_timestamp(), lease_owner=NULL,
                                   lease_expires_at=NULL, last_error='lease expired; a newer job is queued' WHERE job_id=:j"""),
                           {"j": job_id})
            else:
                db.execute(text("""UPDATE index_jobs SET status='QUEUED', lease_owner=NULL, lease_expires_at=NULL,
                                   last_error='lease expired (worker lost)',
                                   run_after = clock_timestamp() + make_interval(secs => :d) WHERE job_id=:j"""),
                           {"j": job_id, "d": delay})
        n += 1
    db.commit()
    return n


ABANDONED_SCAN_MESSAGE = "abandoned: the worker was lost (job lease expired); the scan was never published"


_LANE_SCANS = """
    SELECT sc.scan_id FROM scans sc
    JOIN snapshots sn ON sn.repo_id = sc.repo_id AND sn.snapshot_id = sc.snapshot_id
    WHERE sc.repo_id = :r AND sc.status = 'RUNNING' AND sc.started_at >= :since
      AND CASE WHEN :lane = 'MAIN' THEN sn.kind IN ('MAIN', 'REBUILD')
               ELSE sn.kind = 'PR' AND :lane = 'PR:' || sn.pr_number END"""


def fail_abandoned_scans(db: Session, repo_id, lane: str, since) -> int | None:
    """Mark FAILED the RUNNING scans a lost worker left on its lane's layers since it claimed the job (does not commit).

    A RUNNING scan holds the one-running-scan-per-snapshot slot, so leaving it would block every later scan of that layer.
    The lost worker cannot publish (its fence is stale), so nothing it wrote is visible. Lane MAIN owns the MAIN and REBUILD
    (shadow) snapshots; lane PR:<n> owns that pull request's overlays. Returns the number failed, or None when one of those
    scans is still locked by a live session (a half-dead worker): the caller must then leave the job for a later reap
    instead of requeueing it past a scan nobody would clean up. The server's idle-in-transaction timeout ends such a session.
    """
    if since is None:
        return 0
    p = {"r": repo_id, "lane": lane, "since": since}
    candidates = {r[0] for r in db.execute(text(_LANE_SCANS), p)}
    if not candidates:
        return 0
    locked = [r[0] for r in db.execute(text(_LANE_SCANS + " FOR UPDATE OF sc SKIP LOCKED"), p)]
    if candidates - set(locked):
        return None
    db.execute(text("""UPDATE scans SET status = 'FAILED', completed_at = clock_timestamp(), error_message = :msg
                       WHERE scan_id = ANY(:ids)"""), {"ids": locked, "msg": ABANDONED_SCAN_MESSAGE})
    return len(locked)


ABANDONED_REVIEW_MESSAGE = "abandoned: the worker was lost (job lease expired) before the review was published"
LIVE_REVIEW_STATUSES = ("PENDING", "RUNNING")


def settle_reviews(db: Session, review_ids, *, reason: str, message: str) -> int:
    """Mark FAILED the given reviews that are still PENDING / RUNNING, with their live runs, and delete their findings (does
    not commit). A review published as terminal is authoritative and never touched. Findings of a review settled here were
    written by a run that never finished its publication, so they are not kept. Runs are updated before reviews, the order the
    usage recorder writes them in, so this cannot deadlock with a half-dead worker still recording usage."""
    ids = list(review_ids)
    if not ids:
        return 0
    p = {"ids": ids, "reason": reason[:40], "msg": message}
    db.execute(text("""UPDATE agent_runs SET status = 'FAILED', status_reason = :reason, error = COALESCE(error, :msg),
                              finished_at = clock_timestamp()
                       WHERE review_id = ANY(:ids) AND status IN ('PENDING', 'RUNNING')
                         AND review_id IN (SELECT review_id FROM agent_reviews WHERE review_id = ANY(:ids)
                                           AND status IN ('PENDING', 'RUNNING'))"""), p)
    done = [r[0] for r in db.execute(text("""UPDATE agent_reviews SET status = 'FAILED', status_reason = :reason, error = :msg,
                                                   finished_at = clock_timestamp()
                                            WHERE review_id = ANY(:ids) AND status IN ('PENDING', 'RUNNING')
                                            RETURNING review_id"""), p)]
    if done:
        db.execute(text("DELETE FROM agent_findings WHERE review_id = ANY(:ids)"), {"ids": done})
    return len(done)


def fail_abandoned_reviews(db: Session, job_id, *, reason: str, message: str) -> int:
    """Settle the unfinished reviews of a review job (does not commit). The caller holds the job row lock (reaper, or the
    job's own fenced transaction), so the job's worker cannot publish concurrently."""
    ids = [r[0] for r in db.execute(text("""SELECT review_id FROM agent_reviews WHERE job_id = :j
                                            AND status IN ('PENDING', 'RUNNING')"""), {"j": job_id})]
    return settle_reviews(db, ids, reason=reason, message=message)


def cancel_queued(db: Session, repo_id, lane: str, kind: str, reason: str) -> int:
    """Cancel the queued job of (repo, lane, kind), if any (flush-only: the caller owns the transaction)."""
    return db.execute(text("""UPDATE index_jobs SET status = 'CANCELLED', finished_at = clock_timestamp(), last_error = :e
                              WHERE repo_id = :r AND lane = :l AND kind = :k AND status = 'QUEUED'"""),
                      {"r": repo_id, "l": lane, "k": kind, "e": reason[:4000]}).rowcount


class LeaseLost(RuntimeError):
    """The worker no longer owns its job (lease expired or job reclaimed); it must stop without publishing."""
