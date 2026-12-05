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
    elif event == "pull_request":
        outcome, job_id = _pull_request(db, payload, github_repo_id, delivery_id)
    elif event in ("installation", "installation_repositories", "repository"):
        outcome = _access_event(db, event, payload, github_repo_id, installation.get("id"))
    db.execute(text("UPDATE webhook_deliveries SET outcome = :o, job_id = :j WHERE delivery_id = :d"),
               {"o": outcome, "j": job_id, "d": delivery_id})
    db.commit()
    return {"status": outcome.lower(), "job_id": str(job_id) if job_id else None}


def _access_event(db: Session, event: str, payload: dict, github_repo_id, installation_id) -> str:
    """Authorization accelerators (docs/23 section 10): revoke or mark links for re-verification. GitHub stays the source of truth."""
    from app.authz import freshness
    action = str(payload.get("action") or "")
    if event == "installation" and isinstance(installation_id, int):
        result = freshness.on_installation_event(db, installation_id, action)
    elif event == "installation_repositories" and isinstance(installation_id, int):
        removed = [r["id"] for r in (payload.get("repositories_removed") or []) if isinstance(r, dict) and isinstance(r.get("id"), int)]
        result = "REVOKED" if action == "removed" and freshness.on_repositories_removed(db, installation_id, removed) else "IGNORED"
    elif event == "repository" and isinstance(github_repo_id, int):
        result = freshness.on_repository_event(db, github_repo_id, action)
    else:
        return "IGNORED_MALFORMED"
    return "ACCESS_REVOKED" if result.startswith(("REVOKED", "UNSUSPENDED")) and not result.endswith(":0") else (
        "ACCESS_MARKED" if result.startswith("MARKED") else "ACCESS_NOOP")


PR_BUILD_ACTIONS = {"opened", "reopened", "synchronize", "ready_for_review"}


def _pull_request(db: Session, payload: dict, github_repo_id, delivery_id: str):
    """Pull request events maintain the PR layer, only for pull requests whose base is the tracked branch."""
    repo = (db.scalar(select(Repository).where(Repository.github_repo_id == github_repo_id))
            if github_repo_id is not None else None)
    if repo is None:
        return "UNKNOWN_REPO", None
    action = payload.get("action")
    pr = payload.get("pull_request") or {}
    number = payload.get("number") if isinstance(payload.get("number"), int) else pr.get("number")
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        return "IGNORED_MALFORMED", None
    tracked = repo.tracked_branch or repo.default_branch
    base_ref = (pr.get("base") or {}).get("ref")
    if action == "closed":                                  # delete whatever layer exists, whatever the base was
        job = queue.enqueue(db, repo.repo_id, "PR_OVERLAY", lane=f"PR:{number}", payload={"pr_number": number, "action": "closed",
                                                                                          "delivery_id": delivery_id})
        return "ENQUEUED_PR_CLOSE", job
    if action not in PR_BUILD_ACTIONS and action != "edited":
        return "IGNORED_PR_ACTION", None
    if tracked is None or base_ref != tracked:
        return "IGNORED_UNTRACKED_BASE", None
    if action == "edited" and not (payload.get("changes") or {}).get("base"):
        return "IGNORED_PR_ACTION", None                    # title/body edits change no file; a base change does
    head = (pr.get("head") or {}).get("sha")
    job = queue.enqueue(db, repo.repo_id, "PR_OVERLAY", lane=f"PR:{number}",
                        target_ref=f"refs/pull/{number}/head", target_sha=head if isinstance(head, str) and len(head) == 40 else None,
                        payload={"pr_number": number, "action": "sync", "delivery_id": delivery_id})
    return "ENQUEUED_PR", job
