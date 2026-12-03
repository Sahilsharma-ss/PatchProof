"""
Step 1 pipeline: get a repository from GitHub into the Repository Knowledge Base.

    clone / update workspace  ->  MAIN snapshot  ->  parse  ->  store  ->  READY

`ingest_repository` is a plain blocking function meant to run in a background
task or worker. It never raises: every outcome is recorded in the database so
the dashboard can poll /status.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from sqlalchemy import func

from app.services import git_workspace
from app.services.parse_stage import (
    ScanAlreadyRunning,
    ensure_main_snapshot,
    record_failed_scan,
    run_parse_stage,
)
from database.connection import SessionLocal
from database.models.repository import Repository

logger = logging.getLogger(__name__)

_PLACEHOLDER_SHA = "0" * 40

# Repositories being ingested by THIS process. It only avoids duplicate work;
# the database (one RUNNING scan per snapshot) is what makes concurrency safe.
_inflight: set = set()
_inflight_lock = threading.Lock()


def try_begin(repo_id) -> bool:
    """True if the caller may start ingesting this repository now."""
    with _inflight_lock:
        if repo_id in _inflight:
            return False
        _inflight.add(repo_id)
        return True


def _end(repo_id) -> None:
    with _inflight_lock:
        _inflight.discard(repo_id)


def prepare_snapshot(repo_id, branch: str | None = None):
    """Create the MAIN snapshot if missing; a FAILED one goes back to BUILDING for a retry."""
    with SessionLocal() as db:
        snap = ensure_main_snapshot(db, repo_id, _PLACEHOLDER_SHA, branch)
        if snap.status == "FAILED":
            snap.status = "BUILDING"
        db.commit()
        return snap.snapshot_id


def ingest_repository(repo_id, *, token: str | None = None, workspace: Path | None = None,
                      begun: bool = False) -> None:
    """
    Clone or update the repository's workspace, then scan it into MAIN.

    `begun=True` means the caller already claimed the repository with try_begin
    (the route does, so it can answer "already running" immediately).
    """
    if not begun and not try_begin(repo_id):
        logger.info("Ingest already running for repo %s; skipping", repo_id)
        return
    try:
        _ingest(repo_id, token, workspace)
    except Exception:
        logger.exception("Ingest crashed for repo %s", repo_id)
    finally:
        _end(repo_id)


def _ingest(repo_id, token: str | None, workspace: Path | None) -> None:
    with SessionLocal() as db:
        repo = db.get(Repository, repo_id)
        if repo is None:
            logger.error("Repository %s not found", repo_id)
            return
        clone_url, full_name, default_branch = repo.clone_url, repo.full_name, repo.default_branch

    snapshot_id = prepare_snapshot(repo_id, default_branch)

    # 1. Workspace
    try:
        dest = workspace or git_workspace.repo_path(full_name)
        sha, branch = git_workspace.sync_repository(
            clone_url, dest, token=token, branch=default_branch)
    except (git_workspace.GitSyncError, ValueError) as exc:
        logger.warning("Workspace sync failed for %s: %s", full_name, exc)
        with SessionLocal() as db:
            record_failed_scan(db, repo_id=repo_id, snapshot_id=snapshot_id,
                               message=f"clone/update failed: {exc}")
        return

    try:
        git_workspace.pin_commit(dest, sha)         # keep the indexed commit readable after upstream rewrites
    except git_workspace.GitSyncError as exc:
        logger.warning("Could not pin %s in %s: %s", sha[:8], full_name, exc)

    with SessionLocal() as db:
        repo = db.get(Repository, repo_id)
        repo.last_fetched_at = func.now()
        db.commit()

    # 2. Parse and store
    with SessionLocal() as db:
        try:
            run_parse_stage(db, repo_id=repo_id, snapshot_id=snapshot_id,
                            workspace_path=dest, commit_sha=sha, branch_name=branch)
        except ScanAlreadyRunning:
            logger.info("Scan already running for %s; leaving it to finish", full_name)
        except Exception:
            # run_parse_stage already recorded the failure on the scan/snapshot.
            logger.exception("Scan failed for %s", full_name)
