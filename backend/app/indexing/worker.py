"""
The background worker process (docs/23: API and worker are separate processes).

    python -m app.indexing.worker                        # indexing: every kind except AGENT_REVIEW
    python -m app.indexing.worker --kinds AGENT_REVIEW   # reviews (docs/33): the LLM provider is configured here only

`run_once` claims one job, keeps its lease alive from a heartbeat thread, runs the handler for its kind and records the
outcome. Handlers publish through a transaction that calls `queue.verify_lease`, so a worker that loses its lease cannot
publish even if it keeps running. A handler may raise `LeaseLost` to stop quietly.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import threading
import time
import uuid
from datetime import timedelta
from typing import Callable

from sqlalchemy import select, update

from app.indexing import queue
from app.indexing.queue import Claim, LeaseLost
from app.public_errors import new_ref, public_error
from app.services.parser.availability import ExtractorUnavailable
from database.models import Repository

logger = logging.getLogger("patchproof.worker")
Handler = Callable[[Claim], None]


def default_handlers() -> dict[str, Handler]:
    from app.indexing import engine
    from app.agents.orchestration import jobs
    return {"INCREMENTAL": engine.handle_incremental, "FULL": engine.handle_full,
            "RECONCILE_REPO": engine.handle_reconcile, "PR_OVERLAY": engine.handle_pr_overlay,
            "RECONCILE_INSTALLATION": engine.handle_reconcile_installation, queue.REVIEW_KIND: jobs.handle_agent_review}


def _heartbeat_loop(claim: Claim, stop: threading.Event, session_factory) -> None:
    interval = max(0.05, claim.lease_seconds / 3)
    while not stop.wait(interval):
        try:
            with session_factory() as db:
                if not queue.heartbeat(db, claim):
                    claim.lost.set()
                    return
        except Exception:                                    # noqa: BLE001 - a DB blip must not kill the handler
            logger.exception("heartbeat failed for job %s", claim.job_id)


def _fatal(claim: Claim, exc: BaseException) -> bool:
    """An environment fault that retrying cannot repair: a missing extractor; for a review, a configuration error (no provider,
    no price for the model, the Gemini free tier refused, migration 0018 missing)."""
    if isinstance(exc, ExtractorUnavailable):
        return True
    if claim.kind == queue.REVIEW_KIND:
        from app.agents.core.errors import ConfigurationError
        return isinstance(exc, ConfigurationError)
    return False


def run_once(worker_id: str, handlers: dict[str, Handler] | None = None, *, lease_seconds: float = queue.DEFAULT_LEASE_SECONDS,
             session_factory=None, backoff_base: float = queue.BACKOFF_BASE_SECONDS, kinds=None) -> str | None:
    """Process at most one job (of `kinds`, all kinds when None). Returns the job's resulting state or None when the queue had
    nothing runnable. A review job never changes the repository's index health: indexing is unaffected by a failed review."""
    if session_factory is None:
        from database.connection import SessionLocal as session_factory
    handlers = handlers if handlers is not None else default_handlers()
    with session_factory() as db:
        queue.reap_expired(db, backoff_base=backoff_base)
        claim = queue.claim(db, worker_id, lease_seconds=lease_seconds, kinds=kinds)
    if claim is None:
        return None
    if claim.kind != "RECONCILE_INSTALLATION":
        with session_factory() as db:                          # S7: no valid access (installation gone, repository removed) -> no indexing
            state = db.scalar(select(Repository.access_state).where(Repository.repo_id == claim.repo_id))
            if state == "REVOKED":
                queue.finish(db, claim, "CANCELLED", "repository access revoked")
                return "CANCELLED"
    claim.lost = threading.Event()
    stop = threading.Event()
    beat = threading.Thread(target=_heartbeat_loop, args=(claim, stop, session_factory), daemon=True)
    beat.start()
    returned = None
    try:
        handler = handlers.get(claim.kind)
        if handler is None:
            raise RuntimeError(f"no handler for job kind {claim.kind}")
        returned = handler(claim)
        outcome, error = "SUCCEEDED", None
    except LeaseLost:
        outcome, error = "LOST", None
    except Exception as exc:                                  # noqa: BLE001 - recorded, retried with backoff unless fatal
        if _fatal(claim, exc):                                # an environment fault: retrying cannot help until it is repaired
            logger.error("job %s (%s) refused: %s", claim.job_id, claim.kind, exc)
            outcome, error = "FATAL", f"{type(exc).__name__}: {exc}"     # our own message (what to install / configure), no SQL
        else:
            outcome, error = "RETRY", None
        if outcome == "RETRY":
            ref = new_ref()
            logger.exception("job %s (%s) failed (log ref %s)", claim.job_id, claim.kind, ref)
            error = public_error(exc, ref)
    finally:
        stop.set()
        beat.join(timeout=5)
    with session_factory() as db:
        if outcome == "SUCCEEDED":
            queue.finish(db, claim, "SUCCEEDED", outcome=returned if claim.kind == queue.REVIEW_KIND else None)
            return "SUCCEEDED"
        degrades = claim.kind != queue.REVIEW_KIND             # a failed review says nothing about the index
        if outcome == "FATAL":
            queue.finish(db, claim, "FAILED", error)
            if degrades:
                db.execute(update(Repository).where(Repository.repo_id == claim.repo_id).values(index_health="DEGRADED"))
                db.commit()
            return "FAILED"
        if outcome == "RETRY":
            state = queue.retry_or_fail(db, claim, error, backoff_base=backoff_base)
            if state == "FAILED" and degrades:                # retries exhausted: surface it, keep serving the last good MAIN
                db.execute(update(Repository).where(Repository.repo_id == claim.repo_id).values(index_health="DEGRADED"))
                db.commit()
            return state
    return "LOST"


def parse_kinds(raw: str | None) -> tuple[str, ...]:
    """`--kinds` / WORKER_KINDS: comma-separated job kinds. Empty: every kind except AGENT_REVIEW (the indexing worker)."""
    if not raw or not raw.strip():
        return queue.INDEXING_KINDS
    kinds = tuple(dict.fromkeys(k.strip().upper() for k in raw.split(",") if k.strip()))
    unknown = [k for k in kinds if k not in queue.KINDS]
    if unknown or not kinds:
        raise SystemExit(f"unknown job kind(s) {unknown}; known: {', '.join(queue.KINDS)}")
    return kinds


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PatchProof background worker (index jobs; review jobs with --kinds AGENT_REVIEW)")
    ap.add_argument("--kinds", default=os.getenv("WORKER_KINDS"), help="comma-separated job kinds (default: all but AGENT_REVIEW)")
    args = ap.parse_args(argv)
    kinds = parse_kinds(args.kinds)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    indexing = any(k != queue.REVIEW_KIND for k in kinds)
    reviews = queue.REVIEW_KIND in kinds
    if indexing:
        from app import dependency_check
        dependency_check.enforce()                             # a worker with unloadable extractors must not index
    review_settings = None
    if reviews:
        from app.agents.orchestration import jobs
        review_settings = jobs.ReviewSettings.from_env()        # bad review settings stop the worker at start, not per job
    lease = review_settings.lease_seconds if reviews else queue.DEFAULT_LEASE_SECONDS
    worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    poll = float(os.getenv("WORKER_POLL_SECONDS", "2"))
    logger.info("worker %s started (kinds: %s)", worker_id, ", ".join(kinds))
    reconcile_every = float(os.getenv("AUTH_RECONCILE_SECONDS", "3600"))
    next_reconcile = next_sweep = 0.0
    while not stopping.is_set():
        try:
            if "RECONCILE_INSTALLATION" in kinds and time.monotonic() >= next_reconcile:
                next_reconcile = time.monotonic() + reconcile_every   # S7: hourly installation reconciliation, same queue
                from app.authz import freshness
                from database.connection import SessionLocal
                with SessionLocal() as db:
                    freshness.schedule_reconciliation(db, every=timedelta(seconds=reconcile_every))
            if reviews and time.monotonic() >= next_sweep:      # docs/33: reviews the post-overlay enqueue missed
                next_sweep = time.monotonic() + review_settings.sweep_seconds
                try:
                    jobs.sweep(settings=review_settings)
                except Exception:                                # noqa: BLE001
                    logger.exception("review sweep failed")
            if run_once(worker_id, lease_seconds=lease, kinds=kinds) is None:
                stopping.wait(poll)
        except Exception:                                      # noqa: BLE001
            logger.exception("worker loop error")
            stopping.wait(poll)
    logger.info("worker %s stopped", worker_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
