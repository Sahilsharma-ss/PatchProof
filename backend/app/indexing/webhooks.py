"""
GitHub webhook intake (docs/23, section 3.2): signature check, then ONE transaction that records the delivery in the
ledger and enqueues the job. If anything fails the whole transaction rolls back, so no delivery is ever recorded without
its job, and GitHub's redelivery is accepted again. A repeated delivery id is acknowledged without a second job.

The payload is only a hint: a push enqueues "sync the tracked branch"; the job indexes whatever the tip is when it runs,
so a late or reordered delivery can never move the index backwards.
"""
from __future__ import annotations

import hashlib
import hmac

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.indexing import queue
from database.models import Repository

MAX_BODY_BYTES = 5 * 1024 * 1024
ZERO_SHA = "0" * 40


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode())


def handle_delivery(db: Session, *, delivery_id: str, event: str, body: bytes, payload: dict) -> dict:
    """Ledger + enqueue, atomically. Commits on success; the caller must roll back on exception."""
    repo_info = payload.get("repository") or {}
    github_repo_id = repo_info.get("id") if isinstance(repo_info.get("id"), int) else None
    installation = payload.get("installation") or {}
    inserted = db.execute(text("""
        INSERT INTO webhook_deliveries (delivery_id, event, action, github_repo_id, installation_id, payload_digest)
        VALUES (:d, :e, :a, :g, :i, :h) ON CONFLICT (delivery_id) DO NOTHING RETURNING delivery_id"""),
        {"d": delivery_id, "e": event[:40], "a": str(payload.get("action") or "")[:40] or None, "g": github_repo_id,
         "i": installation.get("id") if isinstance(installation.get("id"), int) else None,
         "h": hashlib.sha256(body).hexdigest()}).first()
    if inserted is None:
        db.rollback()
        return {"status": "duplicate"}

    outcome, job_id = "RECORDED", None
    if event == "ping":
        outcome = "PING"
    elif event == "push":
        repo = (db.scalar(select(Repository).where(Repository.github_repo_id == github_repo_id))
                if github_repo_id is not None else None)
        ref = payload.get("ref") or ""
        if repo is None:
            outcome = "UNKNOWN_REPO"
        elif payload.get("deleted") or payload.get("after") == ZERO_SHA:
            outcome = "IGNORED_BRANCH_DELETED"
        else:
            tracked = repo.tracked_branch or repo.default_branch
            if tracked is None or ref != f"refs/heads/{tracked}":
                outcome = "IGNORED_UNTRACKED_BRANCH"
            else:
                after = payload.get("after")
                job_id = queue.enqueue(db, repo.repo_id, "INCREMENTAL", target_ref=ref,
                                       target_sha=after if isinstance(after, str) and len(after) == 40 else None,
                                       payload={"delivery_id": delivery_id})
                outcome = "ENQUEUED"
    db.execute(text("UPDATE webhook_deliveries SET outcome = :o, job_id = :j WHERE delivery_id = :d"),
               {"o": outcome, "j": job_id, "d": delivery_id})
    db.commit()
    return {"status": outcome.lower(), "job_id": str(job_id) if job_id else None}
