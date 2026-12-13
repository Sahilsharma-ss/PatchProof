"""
Repositories, who may see them, and a status summary for the dashboard.

Authorisation lives here (the service layer): a user can read a repository only
if a `user_repositories` row links them to it.
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.authz import freshness
from database.models import IndexJob
from database.models.file import File
from database.models.repository import Repository
from database.models.snapshot import Scan, Snapshot
from database.models.symbol import Symbol
from database.models.user_repository import UserRepository


def upsert_repository(db: Session, gh: dict[str, Any]) -> Repository:
    """
    Insert or refresh a repository from GitHub's repository payload
    (the dict returned by get_user_installation_repositories).
    One row per GitHub repository, shared by every user who can see it.
    """
    values = dict(
        github_repo_id=gh["id"],
        repo_name=gh["name"],
        full_name=gh["full_name"],
        description=gh.get("description"),
        default_branch=gh.get("default_branch"),
        visibility="private" if gh.get("private") else "public",
        clone_url=gh["html_url"],
        installation_id=gh.get("installation_id"),
    )
    update_cols = {k: v for k, v in values.items() if k != "github_repo_id"}
    update_cols["updated_at"] = func.now()
    repo_id = db.execute(
        pg_insert(Repository).values(**values)
        .on_conflict_do_update(constraint="repositories_github_repo_id_key", set_=update_cols)
        .returning(Repository.repo_id)
    ).scalar_one()
    db.flush()
    repo = db.get(Repository, repo_id)
    db.refresh(repo)
    return repo


def link_user(db: Session, user_id: uuid.UUID, repo_id: uuid.UUID, role: str | None = None) -> None:
    """
    Idempotent: grants access (the caller has just verified it with GitHub) and renews the link. `role` is the role that
    verification supports (freshness.role_for); None keeps an existing link's role and creates a new link as MEMBER.
    """
    freshness.grant(db, user_id, repo_id, role=role, source="CLONE")


def user_can_access(db: Session, user_id: uuid.UUID, repo_id: uuid.UUID) -> bool:
    return db.scalar(select(func.count()).select_from(UserRepository).join(Repository, Repository.repo_id == UserRepository.repo_id).where(
        UserRepository.user_id == user_id, UserRepository.repo_id == repo_id, UserRepository.revoked_at.is_(None),
        UserRepository.verified_at > freshness.utcnow() - freshness.max_stale(), Repository.access_state == "ACTIVE")) > 0


def get_by_github_id(db: Session, github_repo_id: int) -> Repository | None:
    return db.scalar(select(Repository).where(Repository.github_repo_id == github_repo_id))


def get_status(db: Session, repo: Repository) -> dict[str, Any]:
    """
    One dictionary the dashboard can poll.

    state:
      NOT_STARTED  no snapshot yet
      PREPARING    snapshot exists, nothing scanned yet (cloning or queued)
      SCANNING     a scan is running or an indexing job is queued (a READY snapshot keeps serving its old data meanwhile)
      READY        scanned; `last_scan.status` says whether some files failed
      FAILED       the first clone or scan failed and nothing was ever published
    """
    snap = db.scalar(select(Snapshot).where(
        Snapshot.repo_id == repo.repo_id, Snapshot.kind == "MAIN"))
    out: dict[str, Any] = {
        "repository": repo.full_name,
        "github_repo_id": repo.github_repo_id,
        "state": "NOT_STARTED",
        "commit_sha": None,
        "ready_at": None,
        "last_fetched_at": repo.last_fetched_at,
        "counts": None,
        "last_scan": None,
    }
    job = db.scalar(select(IndexJob).where(IndexJob.repo_id == repo.repo_id, IndexJob.lane == "MAIN")
                    .order_by(IndexJob.created_at.desc()).limit(1))
    queued = job is not None and job.status in ("QUEUED", "RUNNING")
    if job is not None:
        out["job"] = {"kind": job.kind, "status": job.status, "attempts": job.attempts, "max_attempts": job.max_attempts,
                      "queued_at": job.created_at, "finished_at": job.finished_at,
                      "error": (job.last_error or None) if job.status in ("FAILED", "QUEUED") else None}
    if snap is None:
        if queued:
            out["state"] = "PREPARING"                     # first index waiting for a worker
        elif job is not None and job.status == "FAILED":
            out["state"] = "FAILED"                        # the first index exhausted its retries
        return out

    scan = db.scalar(select(Scan).where(Scan.snapshot_id == snap.snapshot_id)
                     .order_by(Scan.started_at.desc()).limit(1))
    running = (scan is not None and scan.status == "RUNNING") or queued       # queued work: old data keeps serving

    if running:
        state = "SCANNING"
    elif snap.status == "READY":
        state = "READY"
    elif snap.status == "FAILED":
        state = "FAILED"
    else:
        state = "PREPARING"

    out.update(
        state=state,
        commit_sha=snap.commit_sha if snap.status == "READY" else None,
        ready_at=snap.ready_at,
    )
    if scan is not None:
        out["last_scan"] = {
            "status": scan.status,
            "type": scan.scan_type,
            "started_at": scan.started_at,
            "completed_at": scan.completed_at,
            "files_added": scan.files_added,
            "files_updated": scan.files_updated,
            "files_unchanged": scan.files_unchanged,
            "files_deleted": scan.files_deleted,
            "files_failed": scan.files_failed,
            "error": scan.error_message,
        }
    if snap.status == "READY":
        out["counts"] = {
            "files": db.scalar(select(func.count()).select_from(File).where(
                File.repo_id == repo.repo_id, File.snapshot_id == snap.snapshot_id)),
            "symbols": db.scalar(
                select(func.count()).select_from(Symbol)
                .join(File, (File.repo_id == Symbol.repo_id) & (File.file_id == Symbol.file_id))
                .where(File.repo_id == repo.repo_id, File.snapshot_id == snap.snapshot_id)),
        }
    return out
